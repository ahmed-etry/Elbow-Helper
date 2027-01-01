"""Decode uploaded media entirely in memory. Call decode_media in a worker thread."""

import io
import math
import threading
import wave
from dataclasses import dataclass
from itertools import batched

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont


MAX_MEDIA_BYTES = 100 * 1024 * 1024
_MAX_JPEGS = 18 * 1024 * 1024
_MAX_PIXELS = 4096 * 2304
_RATE = 16_000
_JOBS = threading.BoundedSemaphore(2)
_COVERS = (av.stream.Disposition.attached_pic | av.stream.Disposition.timed_thumbnails
           | av.stream.Disposition.still_image)
_FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,ogg,wav,mp3,flac,aac,avi,aiff,asf,amr"
_CODEC_LIMITS = {"max_pixels": str(_MAX_PIXELS), "max_samples": "1048576", "threads": "2"}


@dataclass(frozen=True, slots=True)
class VideoSheet:
    jpeg: bytes
    timestamps: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class AudioChunk:
    wav: bytes
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class DecodedMedia:
    duration: float | None
    sheets: tuple[VideoSheet, ...]
    audio: tuple[AudioChunk, ...]
    has_audio: bool
    has_video: bool
    truncated: bool


@dataclass
class _Window:
    origin: float
    start: float
    end: float
    truncated: bool
    pcm: np.ndarray | None
    written: int = 0
    observed_end: float = 0

    def write_audio(self, frames):
        for frame in frames:
            at = round((frame.time - self.origin - self.start) * _RATE)
            left, right = max(0, at), min(len(self.pcm), at + frame.samples)
            if right > left:
                self.pcm[left:right] = frame.to_ndarray()[0, left - at:right - at]
                self.written = max(self.written, right)


def _deny_open(url, flags, options):
    raise ValueError("Nested media references are disabled")


def decode_media(
    data: bytes, *, start: float = 0, end: float = 180, fps: int = 6,
    audio: bool = True, gif: bool = False,
) -> DecodedMedia:
    """Read [start, end) in seconds from the start of playback, up to 180s and 1080 samples.

    All timestamps are on the original timeline. Duration is for the full input, if known.
    Truncated means the input continues past end, even when full duration isn't available.
    Sheets read left to right then down. Higher sampling rates use larger panels. GIF mode
    returns just one MP4 preview. Silent tracks have no WAVs, even when has_audio is true.
    Invalid, unsupported and over-budget inputs raise ValueError.
    """
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_MEDIA_BYTES:
        raise ValueError("Invalid media size")
    if not (0 <= start < end <= 2**31 and end <= start + 180 and isinstance(fps, int)
            and 1 <= fps <= 24 and end <= start + 1080 / fps):
        raise ValueError("Invalid playback window or sampling rate")
    options = {
        **_CODEC_LIMITS, "format_whitelist": "mov" if gif else _FORMATS,
        "protocol_whitelist": "", "enable_drefs": "0", "use_absolute_path": "0",
        "max_streams": "16", "probesize": "2097152", "analyzeduration": "2000000",
    }
    try:
        with _JOBS, av.open(io.BytesIO(data), mode="r", options=options,
                            io_open=_deny_open, timeout=5) as media:
            video = next((s for s in media.streams.video if not s.disposition & _COVERS), None)
            sound = media.streams.best("audio")
            streams = [s for s in (video, sound if audio and not gif else None) if s is not None]
            if not streams:
                raise ValueError("No matching media streams")
            for stream in streams:
                if stream.cctx is None:
                    raise ValueError("Unsupported media codec")
                stream.cctx.options = _CODEC_LIMITS.copy()
            if video:
                _check_dimensions(video.cctx)
            if sound in streams and sound.cctx.channels > 8:
                raise ValueError("Too many audio channels")
            duration = media.duration / av.time_base if media.duration else None
            origin = (media.start_time or 0) / av.time_base
            if start:
                media.seek(int((origin + start) * av.time_base))
            pcm = np.zeros(round((end - start) * _RATE), dtype="<i2") if sound in streams else None
            window = _Window(origin, start, end, duration is not None and duration > end, pcm)
            frames = _frames(media, streams, window)
            span = max(0, min(end, duration or end) - start)
            samples = _samples(frames, start, fps, span, gif)
            sheets = tuple(_sheets(samples, video, fps, span, gif))
            chunks = tuple(_chunks(pcm[:window.written], start)) if window.written else ()
            # Screen recordings and streamed WebM often omit the container duration.
            if duration is None and not window.truncated and window.observed_end:
                duration = round(window.observed_end, 6)
            return DecodedMedia(duration, sheets, chunks, sound is not None, video is not None,
                                window.truncated)
    except (av.FFmpegError, OSError, EOFError, OverflowError) as error:
        raise ValueError("Could not decode media") from error


def _check_dimensions(source):
    if (not 0 < source.width <= 4096 or not 0 < source.height <= 4096
            or source.width * source.height > _MAX_PIXELS):
        raise ValueError("Video dimensions exceed the decoding limit")


def _frames(media, streams, window):
    """Demux once. Fill the bounded audio timeline while yielding video in presentation order."""
    pending = {s.index for s in streams}
    resampler = av.AudioResampler(format="s16", layout="mono", rate=_RATE, threads=1)
    video_count = 0
    audio_seconds = 0
    for index, packet in enumerate(media.demux(streams)):
        if index >= 65_536:
            raise ValueError("Too many packets")
        if packet.stream.index not in pending:
            continue
        for frame in packet.decode():
            if frame.pts is None:
                frame.pts = frame.best_effort_timestamp
            if frame.time is None:
                raise ValueError("Frame lacks a presentation timestamp")
            # Subtracting a nonzero origin can move an exact boundary a fraction of a tick.
            seconds = round(frame.time - window.origin, 9)
            if seconds >= window.end:
                window.truncated = True
                pending.remove(packet.stream.index)
                break
            frame_end = seconds + frame.duration * float(frame.time_base)
            window.observed_end = max(window.observed_end, frame_end)
            if frame_end > window.end + 1e-6:
                window.truncated = True
            if isinstance(frame, av.VideoFrame):
                video_count += 1
                if video_count > 24_000:
                    raise ValueError("Too many video frames")
                _check_dimensions(frame)
                if seconds >= window.start:
                    yield seconds, frame
            else:
                if len(frame.layout.channels) > 8 or not 8000 <= frame.sample_rate <= 192000:
                    raise ValueError("Unsupported audio layout or sample rate")
                audio_seconds += frame.samples / frame.sample_rate
                if audio_seconds > 210:
                    raise ValueError("Too many audio samples")
                window.write_audio(resampler.resample(frame))
        if not pending:
            break
    if audio_seconds:
        window.write_audio(resampler.resample(None))


def _samples(frames, start, fps, span, gif):
    """Sample by playback time. Empty intervals never duplicate slow frames."""
    bucket = -1
    first = last = None
    emitted = 0
    for seconds, frame in frames:
        if last is not None and seconds <= last[0]:
            continue
        t = seconds - start
        if gif:
            # Use the frame on screen at each fifth of playback, reserving the last slot for the ending.
            if last is not None and emitted < 5 and t > emitted * span / 5 + 1e-6:
                yield last
                emitted += 1
        else:
            current = min(1079, int(t * fps + 1e-7))
            if current > bucket:
                if first is not None:
                    yield first
                    emitted += 1
                first = (seconds, frame)
                bucket = current
        last = (seconds, frame)
    if last is not None:
        # Preserve both ends even when the entire clip fits in a single sample interval.
        if first is not None and not emitted and first[0] != last[0]:
            yield first
        yield last


def _panel(frame, pixel_aspect, edge):
    width, height = frame.width * pixel_aspect, frame.height
    scale = min(1, edge / max(width, height))
    image = frame.to_image(width=max(1, round(width * scale)), height=max(1, round(height * scale)),
                           threads=1)
    return image.rotate(frame.rotation, expand=True) if frame.rotation else image


def _sheet(batch, font):
    width = max(150, *(p.width for _, p in batch))
    height = max(p.height for _, p in batch)
    columns = min(len(batch), 2 if width > height or len(batch) == 4 else 3)
    rows = math.ceil(len(batch) / columns)
    sheet = Image.new("RGB", ((width + 4) * columns, (height + 26) * rows), "#171717")
    draw = ImageDraw.Draw(sheet)
    for i, (seconds, panel) in enumerate(batch):
        x, y = (i % columns) * (width + 4), (i // columns) * (height + 26)
        sheet.paste(panel, (x + (width - panel.width) // 2, y + (height - panel.height) // 2))
        draw.text((x + 4, y + height + 2), f"{seconds:.3f}s", fill="white", font=font)
    return sheet


def _sheets(samples, video, fps, span, gif):
    edge = 720 if fps > 6 else 480
    aspect = float(video.sample_aspect_ratio or 1) if video else 1
    remaining = _MAX_JPEGS
    count = 1 if gif else math.ceil(span * fps / 6)
    font = ImageFont.load_default(size=17)
    panels = ((t, _panel(frame, aspect, edge)) for t, frame in samples)
    for index, batch in enumerate(batched(panels, 6)):
        budget = remaining // max(1, count - index)
        sheet = _sheet(batch, font)
        for quality in (82, 60, 40):
            output = io.BytesIO()
            sheet.save(output, format="JPEG", quality=quality)
            if output.tell() <= budget:
                break
        else:
            # Shrink exceptionally noisy panels, keeping their timestamps full-size.
            scale = 0.9 * math.sqrt(budget / output.tell())
            for _, panel in batch:
                panel.thumbnail((max(1, int(panel.width * scale)), max(1, int(panel.height * scale))))
            output = io.BytesIO()
            _sheet(batch, font).save(output, format="JPEG", quality=40)
        if output.tell() > remaining:
            raise ValueError("Video exceeds the image byte limit")
        remaining -= output.tell()
        yield VideoSheet(output.getvalue(), tuple(t for t, _ in batch))


def _chunks(pcm, start):
    """Keep 240ms around audible content and split at quiet points near 30 seconds."""
    blocks_per_second = 50
    block = _RATE // blocks_per_second
    blocks = np.pad(pcm, (0, -len(pcm) % block)).reshape(-1, block)
    power = np.mean(np.square(blocks, dtype=np.float32), axis=1)
    active = np.flatnonzero(power > 8**2)
    if not active.size:
        return
    energy = np.convolve(power, np.ones(9), mode="same")
    # Separate long silences before splitting continuous speech. Limit the number of
    # extra uploads when a recording contains many short sounds.
    gaps = np.diff(active)
    pauses = np.flatnonzero(gaps >= 2 * blocks_per_second)
    cuts = sorted(pauses, key=lambda i: gaps[i], reverse=True)[:5]
    for region in np.split(active, sorted(i + 1 for i in cuts)):
        cursor = max(0, int(region[0]) - 12)
        stop = min(len(power), int(region[-1]) + 13)
        while cursor < stop:
            cut = stop
            if stop - cursor > 30 * blocks_per_second:
                # Prefer later pauses between 24s and 30s. Leave at least 5s for the final chunk.
                earliest = cursor + 24 * blocks_per_second
                latest = min(cursor + 30 * blocks_per_second, stop - 5 * blocks_per_second)
                cut = latest - int(np.argmin(energy[earliest:latest + 1][::-1]))
            audible = np.flatnonzero(power[cursor:cut] > 8**2)
            if audible.size:
                left = max(cursor, cursor + int(audible[0]) - 12) * block
                right = min(len(pcm), min(cut, cursor + int(audible[-1]) + 13) * block)
                output = io.BytesIO()
                with wave.open(output, "wb") as wav:
                    wav.setparams((1, 2, _RATE, 0, "NONE", ""))
                    wav.writeframes(pcm[left:right].tobytes())
                yield AudioChunk(output.getvalue(), start + left / _RATE, start + right / _RATE)
            cursor = cut
