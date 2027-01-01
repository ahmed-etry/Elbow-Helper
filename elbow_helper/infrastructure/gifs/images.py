"""Bounded previews for incoming animations and the bot's GIF library."""

import io
from bisect import bisect_right

from PIL import Image, ImageOps, ImageSequence


def is_animated(data: bytes) -> bool:
    with Image.open(io.BytesIO(data), formats=("GIF", "JPEG", "PNG", "WEBP")) as image:
        return getattr(image, "is_animated", False)


def animation_sheet(data: bytes) -> bytes | None:
    """Only sample actual animations. The caller keeps still images at their original resolution."""
    with Image.open(io.BytesIO(data), formats=("GIF", "PNG", "WEBP")) as image:
        if not image.is_animated:
            return None
        return _preview(image)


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
        return _preview(image)


def _preview(image: Image.Image) -> bytes:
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
