"""Draw and cache the CWL ranking artwork."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, PngImagePlugin

from ..artwork import ArtAssets, Lettering, rgba, write_cache
from .report import Ranking, season_date


_HEADER_HEIGHT = 406
_ROW_BOUNDS = ((595, 687), (700, 794), (807, 899), (912, 1005),
               (1019, 1110), (1124, 1216), (1230, 1323), (1336, 1429))
_LANCZOS = Image.Resampling.LANCZOS


@lru_cache(maxsize=1)
def _base(art: Path) -> Image.Image:
    template = rgba(art / "ranking-template.png").crop((0, 49, 2000, 1493))
    width = int(template.height * 1.75)
    split = 1022

    def widen(part: Image.Image) -> Image.Image:
        padded = Image.new("RGBA", (width, part.height))
        extra = width - part.width
        padded.alpha_composite(part.crop((0, 0, split, part.height)))
        padded.alpha_composite(part.crop((split, 0, split + 1, part.height)).resize((extra, part.height)),
                               (split, 0))
        padded.alpha_composite(part.crop((split, 0, part.width, part.height)), (split + extra, 0))
        return padded

    header = template.crop((0, 0, 2000, _HEADER_HEIGHT))
    heroes = rgba(art / "ranking-heroes.webp").resize((976, _HEADER_HEIGHT), _LANCZOS)
    feather = Image.new("L", heroes.size, 255)
    mask = ImageDraw.Draw(feather)
    for x in range(40):
        mask.line((x, 0, x, _HEADER_HEIGHT), fill=int(255 * x / 40))
    header.paste(heroes, (1024, 0), feather)

    # Cover the template's baked header text with a clean patch of sky.
    for source, target in (((700, 0, 1280, 135), (0, 0)), ((700, 0, 900, 135), (560, 0))):
        patch = template.crop(source)
        mask = Image.new("L", patch.size)
        ImageDraw.Draw(mask).rectangle((-50, -50, patch.width - 14, patch.height - 14), fill=255)
        header.paste(patch, target, mask.filter(ImageFilter.GaussianBlur(7)))

    lower = template.crop((0, _HEADER_HEIGHT, 2000, template.height))
    table = Image.new("RGBA", (1790, lower.height))
    table.alpha_composite(lower.crop((0, 0, 1745, lower.height)))
    table.alpha_composite(lower.crop((1955, 0, 2000, lower.height)), (1745, 0))
    for top, bottom in _ROW_BOUNDS:
        row_top, row_bottom = top - _HEADER_HEIGHT, bottom - _HEADER_HEIGHT
        patch = table.crop((900, row_top, 1200, row_bottom))
        table.alpha_composite(patch, (1300, row_top))
        table.alpha_composite(patch, (1445, row_top))
    label_strip = table.crop((700, 124, 900, 172))
    for x in range(20, 1765, 200):
        table.alpha_composite(label_strip.crop((0, 0, min(200, 1765 - x), 48)), (x, 124))

    image = Image.new("RGBA", (width, template.height))
    image.alpha_composite(widen(header))
    image.alpha_composite(widen(table), (0, _HEADER_HEIGHT))
    return image


def _max_filter(mask: Image.Image, size: int) -> Image.Image:
    # A square maximum is the horizontal maximum followed by the vertical maximum.
    pixels = np.asarray(mask)
    radius = size // 2
    horizontal = np.pad(pixels, ((0, 0), (radius, radius)), mode="edge")
    across = horizontal[:, :mask.width].copy()
    for offset in range(1, size):
        np.maximum(across, horizontal[:, offset:offset + mask.width], out=across)
    vertical = np.pad(across, ((radius, radius), (0, 0)), mode="edge")
    result = vertical[:mask.height].copy()
    for offset in range(1, size):
        np.maximum(result, vertical[offset:offset + mask.height], out=result)
    return Image.fromarray(result)


def _draw_trophy(image: Image.Image, trophy: Image.Image) -> None:
    center = 1300
    trophy = trophy.resize((int(trophy.width * 1.75), int(trophy.height * 1.75)), _LANCZOS)
    left, top = center - trophy.width // 2, 2
    alpha = trophy.getchannel("A")
    width, height = 1100, _HEADER_HEIGHT
    glow_left, glow_y = center - width // 2, top + 150

    def channel(mask: Image.Image, color: tuple[int, int, int]) -> Image.Image:
        return Image.merge("RGB", [mask.point(lambda value: value * tint // 255) for tint in color])

    y, x = np.ogrid[:height, :width]
    x = x - width // 2
    y = y - glow_y

    def radial_mask(radius, power, strength, squash):
        distance = np.hypot(x, y * squash) / radius
        opacity = 255 * strength * np.maximum(0, 1 - distance) ** power
        return Image.fromarray(opacity.astype(np.uint8))

    def radial(radius: int, color: tuple[int, int, int], power: float,
               strength: float, squash: float) -> Image.Image:
        return channel(radial_mask(radius, power, strength, squash), color)

    glow = ImageChops.add(radial(560, (255, 165, 60), 2.0, 0.7, 1.2),
                          radial(360, (255, 238, 200), 1.5, 1.0, 1.05))
    glint = Image.new("L", (width, height))
    for angle, length, thickness in ((0, 520, 7), (90, 260, 6), (45, 190, 4), (135, 190, 4)):
        streak = Image.new("L", (length * 2, thickness * 6))
        ImageDraw.Draw(streak).ellipse((0, thickness * 2, length * 2, thickness * 4), fill=255)
        streak = streak.filter(ImageFilter.GaussianBlur(thickness * 0.8)).rotate(
            angle, expand=True, resample=Image.Resampling.BICUBIC)
        left_glint, top_glint = width // 2 - streak.width // 2, glow_y - streak.height // 2
        patch = glint.crop((left_glint, top_glint, left_glint + streak.width, top_glint + streak.height))
        glint.paste(ImageChops.lighter(patch, streak), (left_glint, top_glint))
    fade = radial_mask(540, 1.5, 1.0, 1.0)
    glint = ImageChops.multiply(glint, fade).point(lambda value: int(value * 0.8))
    glow = ImageChops.add(glow, Image.merge("RGB", (glint, glint, glint.point(lambda value: int(value * 0.88)))))

    spill = Image.new("L", (width, height))
    spill.paste(alpha, (left - glow_left, top))
    spill = _max_filter(spill, 15).filter(ImageFilter.GaussianBlur(26))
    spill = spill.point(lambda value: int(value * 0.75))
    glow = ImageChops.add(glow, Image.merge("RGB", (
        spill, spill.point(lambda value: int(value * 0.95)), spill.point(lambda value: int(value * 0.8)),
    )))
    region = image.crop((glow_left, 0, glow_left + width, height)).convert("RGB")
    image.paste(ImageChops.screen(region, glow).convert("RGBA"), (glow_left, 0))

    # Warm light spills onto the band underneath the trophy.
    pool = Image.new("L", (760, 120))
    ImageDraw.Draw(pool).ellipse((110, 38, 650, 86), fill=110)
    pool = pool.filter(ImageFilter.GaussianBlur(28))
    light = Image.merge("RGB", (pool, pool.point(lambda value: int(value * 0.75)),
                                pool.point(lambda value: int(value * 0.4))))
    x, y = center - 380, _HEADER_HEIGHT - 40
    region = image.crop((x, y, x + 760, y + 120)).convert("RGB")
    image.paste(ImageChops.screen(region, light).convert("RGBA"), (x, y))

    shadow = Image.new("L", (trophy.width + 120, trophy.height + 120))
    shadow.paste(alpha, (60, 60))
    shade = Image.new("RGBA", shadow.size, (25, 10, 4, 0))
    shade.putalpha(shadow.filter(ImageFilter.GaussianBlur(20)).point(lambda value: int(value * 0.5)))
    image.alpha_composite(shade, (left - 60 + 12, top - 60 + 22))
    image.alpha_composite(trophy, (left, top))


def _triangle(up: bool, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    scale, size = 4, 52
    side = size * scale
    triangle = Image.new("RGBA", (side, side))
    if up:
        vertices = ((side / 2, 10 * scale), (side - 3 * scale, side - 10 * scale), (3 * scale, side - 10 * scale))
    else:
        vertices = ((3 * scale, 10 * scale), (side - 3 * scale, 10 * scale), (side / 2, side - 10 * scale))
    ImageDraw.Draw(triangle).polygon(vertices, fill=(15, 10, 8))
    inner = [(x + (side / 2 - x) * 0.14, y + (side / 2 - y) * 0.14) for x, y in vertices]
    gradient = Image.new("RGBA", (side, side))
    draw = ImageDraw.Draw(gradient)
    for y in range(side):
        color = tuple(int(a + (b - a) * (y / side)) for a, b in zip(top, bottom))
        draw.line((0, y, side, y), fill=(*color, 255))
    mask = Image.new("L", (side, side))
    ImageDraw.Draw(mask).polygon(inner, fill=255)
    triangle.paste(gradient, (0, 0), mask)
    glare = Image.new("L", (side, side))
    offset = (4 if up else 8) * scale
    highlight = [(x + (side / 2 - x) * 0.45, y + (side / 2 - y) * 0.45 - offset) for x, y in vertices]
    ImageDraw.Draw(glare).polygon(highlight, fill=110)
    glare = Image.composite(glare, Image.new("L", glare.size), mask).filter(ImageFilter.GaussianBlur(scale * 2))
    triangle.paste(Image.new("RGBA", glare.size, "white"), (0, 0), glare)
    return triangle.resize((size, size), _LANCZOS)


def _neutral_marker() -> Image.Image:
    marker = Image.new("RGBA", (52, 18))
    draw = ImageDraw.Draw(marker)
    draw.rounded_rectangle((0, 0, 51, 17), radius=5, fill=(20, 16, 14))
    draw.rounded_rectangle((3, 3, 48, 14), radius=4, fill=(205, 205, 205))
    draw.line((6, 5, 45, 5), fill=(250, 250, 250), width=2)
    return marker


def _draw_badge(image: Image.Image, data: bytes, center_y: int) -> None:
    badge = rgba(BytesIO(data)).resize((84, 84), _LANCZOS)
    shade = Image.new("RGBA", badge.size)
    shade.putalpha(badge.getchannel("A").point(lambda value: int(value * 0.8)))
    shadow = Image.new("RGBA", (badge.width + 40, badge.height + 40))
    shadow.alpha_composite(shade, (20, 20))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(5)), (195, center_y - 56))
    image.alpha_composite(badge, (212, center_y - 42))


def _draw_pill(image: Image.Image, x: int, top: int, bottom: int) -> None:
    pill = Image.new("RGBA", (200, bottom - top - 30))
    draw = ImageDraw.Draw(pill)
    draw.rounded_rectangle((0, 0, 199, pill.height - 1), radius=14, fill=(18, 13, 12))
    draw.rounded_rectangle((4, pill.height - 8, 195, pill.height - 4), radius=3, fill=(45, 36, 34))
    shadow = Image.new("RGBA", (pill.width + 30, pill.height + 30))
    ImageDraw.Draw(shadow).rounded_rectangle((15, 19, pill.width + 15, pill.height + 19),
                                            radius=14, fill=(0, 0, 0, 120))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(5)), (x - 115, top))
    image.alpha_composite(pill, (x - 100, top + 15))


def draw_ranking(art: Path, ranking: Ranking, badges: dict[str, bytes], emoji_images: dict[str, bytes]) -> Image.Image:
    image = _base(art).copy()
    lettering = Lettering(image, art, emoji_images)
    white = (255, 255, 255)
    month = season_date(ranking.season)
    lettering.draw((34, 52), f"Clan War League {month:%B %Y}", 42, (255, 222, 60))
    lettering.draw((34, 112), f"Round: {ranking.round_number}/{ranking.round_count}", 40, white)
    width = lettering.draw((34, 326), f"Medals Projected: {ranking.medals}", 40, (166, 236, 64))
    medal = rgba(art / "cwl-medal.png")
    medal = medal.resize((84, int(84 * medal.height / medal.width)), _LANCZOS)
    image.alpha_composite(medal, (34 + width + 10, 326 - medal.height // 2))
    _draw_trophy(image, rgba(art / "leagues" / f"{ranking.league.trophy}.png"))

    lettering.draw((1300, _HEADER_HEIGHT + 92), ranking.league.name, 62, white, anchor="m")
    stars_x, destruction_x = image.width - 720, image.width - 260
    for label, x, anchor in (("Position", 44, "l"), ("Clan", 352, "l"),
                             ("Stars", stars_x, "m"), ("Destruction %", destruction_x, "m")):
        lettering.draw((x, _HEADER_HEIGHT + 150), label, 28, (255, 198, 64), anchor=anchor, stroke=2)
    up = _triangle(True, (170, 255, 130), (40, 160, 40))
    down = _triangle(False, (255, 110, 90), (160, 10, 10))
    neutral = _neutral_marker()
    star = rgba(art / "war-star.png").resize((46, 48), _LANCZOS)

    for rank, (standing, (top, bottom)) in enumerate(zip(ranking.standings, _ROW_BOUNDS), 1):
        center = (top + bottom) // 2
        if standing.tag == ranking.clan_tag:
            highlight = Image.new("RGBA", image.size)
            ImageDraw.Draw(highlight).rounded_rectangle((8, top + 2, image.width - 8, bottom - 2),
                                                       radius=16, fill=(80, 140, 255, 110))
            image.alpha_composite(highlight)
        direction = ranking.league.direction(rank)
        marker, offset, color = {1: (up, 30, (120, 235, 80)), -1: (down, 22, (255, 70, 55)),
                                 0: (neutral, 9, white)}[direction]
        image.alpha_composite(marker, (42, center - offset))
        lettering.draw((112, center), f"{rank}.", 40, color)
        if standing.badge:
            _draw_badge(image, badges[standing.badge], center)
        lettering.draw((348, center), standing.name, 40, white)
        for x in (stars_x, destruction_x):
            _draw_pill(image, x, top, bottom)
        lettering.draw((stars_x + 20, center), str(standing.stars), 32, white, anchor="r", stroke=3)
        image.alpha_composite(star, (stars_x + 28, center - 25))
        lettering.draw((destruction_x + 70, center), str(round(standing.destruction)), 32, white, anchor="r", stroke=3)
    return image.convert("RGB")


def _cache_key(ranking: Ranking) -> str:
    content = (2, ranking.season, ranking.clan_tag, ranking.league, ranking.round_number,
               ranking.round_count, ranking.medals,
               [(row.tag, row.name, row.badge, row.stars, round(row.destruction)) for row in ranking.standings])
    return sha256(repr(content).encode("utf-8")).hexdigest()


def _matches(path: Path, key: str) -> bool:
    try:
        with Image.open(path) as image:
            return image.info.get("ranking") == key
    except OSError:
        return False


def _render_cache(path: Path, art: Path, ranking: Ranking, key: str,
                  badges: dict[str, bytes], emoji_images: dict[str, bytes]) -> None:
    info = PngImagePlugin.PngInfo()
    info.add_text("ranking", key)
    output = BytesIO()
    draw_ranking(art, ranking, badges, emoji_images).save(output, format="PNG", pnginfo=info)
    write_cache(path, output.getvalue())


class RankingArt:
    def __init__(self, data_root: Path, fetch: Callable[[str], Awaitable[bytes]]):
        self.art = data_root / "appearance" / "cwl"
        self.cache = data_root / "cache" / "cwl"
        self.fetch = fetch
        self.assets = ArtAssets(self.art, self.cache, fetch)

    async def prepare(self, ranking: Ranking) -> tuple[Path, str]:
        path = self.cache / "rankings" / ranking.clan_tag.removeprefix("#") / ranking.season / "ranking.png"
        key = _cache_key(ranking)
        if not await asyncio.to_thread(_matches, path, key):
            urls = tuple(dict.fromkeys(row.badge for row in ranking.standings if row.badge))
            badge_bytes, symbols = await asyncio.gather(
                asyncio.gather(*(self.fetch(url) for url in urls)),
                self.assets.emoji_for(row.name for row in ranking.standings),
            )
            badges = dict(zip(urls, badge_bytes))
            await asyncio.to_thread(_render_cache, path, self.art, ranking, key, badges, symbols)
        return path, key
