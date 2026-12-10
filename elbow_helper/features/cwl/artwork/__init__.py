"""Shared fonts, emoji, and shadows for CWL images."""

import asyncio
from collections.abc import Collection
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
import unicodedata

import arabic_reshaper
from bidi.algorithm import get_display
import emoji
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter, ImageFont


_TWEMOJI = "https://cdn.jsdelivr.net/gh/jdecked/twemoji@latest/assets/72x72"
_LANCZOS = Image.Resampling.LANCZOS
_FONTS = {
    "magic": ("SCmagic.ttf", 1),
    "small": ("SCmagic.ttf", 0.78),
    "latin": ("NotoSans-Bold.ttf", 0.92),
    "arabic": ("NotoSansArabic-Bold.ttf", 1.12),
}


def rgba(path: Path | BytesIO) -> Image.Image:
    with Image.open(path) as image:
        return image.convert("RGBA")


def _is_variation_selector(char: str) -> bool:
    return "\ufe00" <= char <= "\ufe0f"


def emoji_code(symbol: str) -> str:
    # Twemoji keeps variation selectors in joined sequences.
    joined = "\u200d" in symbol
    return "-".join(f"{ord(char):x}" for char in symbol
                    if not _is_variation_selector(char) or (joined and char == "\ufe0f"))


def emoji_matches(text: str, glyphs: Collection[frozenset[int]] = ()) -> list[dict]:
    """Keep bare text-default symbols in the font when a glyph is available."""
    matches = []
    for match in emoji.emoji_list(text):
        symbol = match["emoji"]
        metadata = emoji.EMOJI_DATA[symbol]
        following = text[match["match_end"]:match["match_end"] + 1]
        if (not metadata.get("variant") or metadata["status"] == emoji.STATUS["fully_qualified"]
                or _is_variation_selector(following) or any(map(_is_variation_selector, symbol))
                or any(not any(ord(char) in coverage for coverage in glyphs) for char in symbol)):
            matches.append(match)
    return matches


@lru_cache(maxsize=32)
def _glyphs(path):
    with TTFont(path) as font:
        return frozenset(code for code, glyph in (font.getBestCmap() or {}).items()
                         if glyph not in (".notdef", ".null", "NULL"))


def _font_glyphs(fonts: Path):
    base_files = {filename for filename, _ in _FONTS.values()}
    extra_fonts = sorted(path.name for path in fonts.iterdir()
                         if path.is_file() and path.suffix.casefold() in (".ttf", ".otf")
                         and path.name not in base_files)
    return {kind: _glyphs(fonts / _FONTS.get(kind, (kind, 1))[0])
            for kind in ("magic", "latin", "arabic", *extra_fonts)}


class Lettering:
    def __init__(self, image: Image.Image, art: Path, emoji_images: dict[str, bytes]):
        self.image = image
        self.fonts = art / "fonts"
        self.glyphs = _font_glyphs(self.fonts)
        self.extra_fonts = self.glyphs.keys() - _FONTS.keys()
        self.font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
        self.emoji_images = {code: rgba(BytesIO(data)) for code, data in emoji_images.items()}

    def font(self, kind: str, size: int) -> ImageFont.FreeTypeFont:
        key = (kind, size)
        if key in self.font_cache:
            return self.font_cache[key]
        filename, scale = _FONTS.get(kind, (kind, 1))
        # Arabic is shaped and reordered here so Pillow must draw the resulting glyphs in order.
        layout = ImageFont.Layout.BASIC if kind == "arabic" else None
        font = ImageFont.truetype(self.fonts / filename, max(1, int(size * scale)), layout_engine=layout)
        self.font_cache[key] = font
        return font

    def runs(self, text: str) -> list[tuple[str, str]]:
        symbols = {}
        # Keep each emoji together through shaping and bidi reordering, with neutral bidi behavior.
        markers = (chr(code) for code in range(0x25A0, 0x2600)
                   if chr(code) not in text and unicodedata.bidirectional(chr(code)) == "ON")
        for match in reversed(emoji_matches(text, self.glyphs.values())):
            code = emoji_code(match["emoji"])
            if code in self.emoji_images:
                marker = next(markers)
                symbols[marker] = code
                text = text[:match["match_start"]] + marker + text[match["match_end"]:]
        if any(unicodedata.bidirectional(char) in ("AL", "R") for char in text):
            text = get_display(arabic_reshaper.reshape(text))

        runs: list[tuple[str, str]] = []
        for char in text:
            if _is_variation_selector(char):
                continue
            if char in symbols:
                runs.append(("emoji", symbols[char]))
                continue
            if char == "\u200d":
                if runs and runs[-1][0] != "emoji":
                    kind, run = runs[-1]
                    runs[-1] = (kind, run + char)
                continue
            previous = runs[-1][0] if runs else None
            if unicodedata.category(char).startswith("M") and ord(char) in self.glyphs.get(previous, ()):
                kind = previous
            else:
                kind = next((font for font, glyphs in self.glyphs.items() if ord(char) in glyphs), None)
            if kind is None:
                name = unicodedata.name(char, "")
                small = name.removeprefix("LATIN LETTER SMALL CAPITAL ")
                if len(small) == 1 and ord(small) in self.glyphs["magic"]:
                    kind, char = "small", small
                else:
                    char = "\ufffd"
                    kind = "latin"
            if runs and runs[-1][0] == kind:
                runs[-1] = (kind, runs[-1][1] + char)
            else:
                runs.append((kind, char))
        return runs

    def advances(self, runs, size, spacing):
        return [int(size * 1.05) if kind == "emoji" else self.font(kind, size).getlength(run) + spacing
                for kind, run in runs]

    def paint(self, image, xy, runs, advances, size, fill, stroke, stroke_fill, *, anchor):
        draw = ImageDraw.Draw(image)
        x, y = xy
        account_line = anchor == "la"
        baseline = y + self.font("magic", size).getmetrics()[0] if account_line else y
        center = baseline - size // 2 if account_line else y
        for (kind, run), advance in zip(runs, advances):
            if kind == "emoji":
                symbol = self.emoji_images[run]
                symbol = symbol.crop(symbol.getbbox() or (0, 0, 1, 1))
                extent = max(symbol.size) if account_line else symbol.width
                width = max(1, int(size * .95 * symbol.width / extent))
                height = max(1, int(size * .95 * symbol.height / extent))
                symbol = symbol.resize((width, height), _LANCZOS)
                left = x + (advance - width) / 2 if account_line else x
                position = (int(left), center - symbol.height // 2)
                alpha = symbol.getchannel("A")
                if image.mode == "RGBA":
                    image.alpha_composite(symbol, position)
                elif image.mode == "L":
                    image.paste(alpha, position)
                else:
                    image.paste(symbol, position, alpha)
            else:
                font = self.font(kind, size)
                run_y, run_anchor = y, anchor
                if account_line and kind != "magic":
                    run_y, run_anchor = baseline, "ls"
                    if kind in self.extra_fonts:
                        _, top, _, bottom = font.getbbox(run, anchor="ls")
                        run_y = center - (top + bottom) // 2
                draw.text((x, run_y), run, font=font, fill=fill, anchor=run_anchor,
                          stroke_width=stroke, stroke_fill=stroke_fill)
            x += advance

    def draw(self, xy: tuple[int, int], text: str, size: int, color: tuple[int, int, int],
             *, anchor: str = "l", stroke: int | None = None) -> int:
        stroke = stroke if stroke is not None else max(2, size // 11)
        runs = self.runs(text)
        widths = [int(advance) for advance in self.advances(runs, size, stroke)]
        width, height = sum(widths) + stroke * 2, int(size * 1.6)
        layer = Image.new("RGBA", (width + 40, height + 40))
        self.paint(layer, (20, 20 + height // 2), runs, widths, size, color, stroke, (0, 0, 0), anchor="lm")

        shadow = Image.new("RGBA", layer.size)
        shadow.putalpha(layer.getchannel("A").point(lambda value: int(value * 0.75))
                        .filter(ImageFilter.GaussianBlur(max(3, size // 10))))
        combined = Image.new("RGBA", layer.size)
        offset = max(3, size // 12)
        combined.alpha_composite(shadow, (offset // 2, offset))
        combined.alpha_composite(layer)
        left = {"l": xy[0] - 20, "m": xy[0] - layer.width // 2, "r": xy[0] - layer.width + 20}[anchor]
        self.image.alpha_composite(combined, (left, xy[1] - layer.height // 2))
        return width


def write_cache(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(data)
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


class ArtAssets:
    def __init__(self, art, cache, fetch):
        self.art = art
        self.cache = cache
        self.fetch = fetch
        self._lock = asyncio.Lock()

    async def _read(self, path, url):
        async with self._lock:
            try:
                return await asyncio.to_thread(path.read_bytes)
            except FileNotFoundError:
                data = await self.fetch(url)
                await asyncio.to_thread(write_cache, path, data)
                return data

    async def emoji_for(self, names):
        glyphs = await asyncio.to_thread(_font_glyphs, self.art / "fonts")
        codes = tuple(dict.fromkeys(emoji_code(match["emoji"]) for name in names
                                    for match in emoji_matches(name, glyphs.values())))
        images = await asyncio.gather(*(self._read(self.cache / "twemoji" / f"{code}.png",
                                                  f"{_TWEMOJI}/{code}.png") for code in codes))
        return dict(zip(codes, images))

