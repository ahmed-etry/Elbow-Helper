"""Small labelled contact sheets for GIF choices and sampled animation frames."""

import io
from bisect import bisect_right

from PIL import Image, ImageDraw, ImageOps, ImageSequence


def contact_sheet(frames, *, labels=None):
    if not frames:
        raise ValueError("No frames")
    columns = min(3, len(frames))
    sheet = Image.new("RGB", (columns * 240, ((len(frames) + columns - 1) // columns) * 200),
                      "white")
    draw = ImageDraw.Draw(sheet)
    for index, frame in enumerate(frames):
        cell = frame.copy()
        cell.thumbnail((240, 180))
        left, top = index % columns * 240, index // columns * 200
        sheet.paste(cell.convert("RGB"), (left, top + 20))
        draw.text((left + 5, top + 3), labels[index] if labels else str(index + 1), fill="black")
    output = io.BytesIO()
    sheet.save(output, format="PNG")
    return output.getvalue()


def animation_sheet(data):
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("Image is too large")
        count = min(4, image.n_frames)
        if image.n_frames <= 512:
            durations = []
            for index in range(image.n_frames):
                image.seek(index)
                durations.append(max(1, image.info.get("duration", 100)))
            total = sum(durations)
            indices = []
            for sample in range(count):
                target, elapsed = total * sample / count, 0
                for index, duration in enumerate(durations):
                    elapsed += duration
                    if elapsed > target:
                        indices.append(index)
                        break
        else:
            indices = [image.n_frames * index // count for index in range(count)]
        frames = []
        for index in indices:
            image.seek(index)
            frame = image.copy()
            frame.thumbnail((240, 180))
            frames.append(frame)
        return contact_sheet(frames, labels=[f"Frame {index + 1}" for index in range(count)])


def _preview_indices(image):
    """Space samples by playback time while always showing the setup and ending."""
    ends = []
    elapsed = pixels = 0
    for frame in ImageSequence.Iterator(image):
        area = frame.width * frame.height
        pixels += area
        if area > 16_000_000 or pixels > 256_000_000 or len(ends) >= 512:
            raise ValueError("GIF exceeds preview limits")
        frame.load()
        elapsed += max(1, frame.info.get("duration") or 100)
        ends.append(elapsed)
    if len(ends) <= 6:
        return range(len(ends))
    indices = [0]
    for step in range(1, 5):
        index = bisect_right(ends, elapsed * step / 5)
        # A long pause can span multiple samples. Keep each frame distinct.
        indices.append(min(max(index, indices[-1] + 1), len(ends) - 6 + step))
    return [*indices, len(ends) - 1]


def library_preview(data: bytes) -> bytes:
    """JPEG for visual GIF selection. Read animated panels left to right, then down."""
    with Image.open(io.BytesIO(data), formats=("GIF", "JPEG", "PNG", "WEBP")) as image:
        indices = _preview_indices(image)
        if len(indices) == 1:
            ImageOps.exif_transpose(image, in_place=True)
        size = 640 if len(indices) == 1 else 320
        frames = []
        for index in indices:
            image.seek(index)
            frame = image.convert("RGBA")
            frame.thumbnail((size, size), Image.Resampling.LANCZOS)
            frames.append(frame)

    width, height = frames[0].size
    columns = min(len(frames), 2 if len(frames) == 4 or width > height else 3)
    rows = (len(frames) + columns - 1) // columns
    # A mid-grey matte keeps both white and black text visible on transparent clips.
    sheet = Image.new("RGB", ((width + 4) * columns - 4, (height + 4) * rows - 4), "#777777")
    for i, frame in enumerate(frames):
        sheet.paste(frame, ((i % columns) * (width + 4), (i // columns) * (height + 4)), frame)
    output = io.BytesIO()
    sheet.save(output, format="JPEG", quality=86)
    return output.getvalue()
