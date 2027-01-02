"""Draw league and account names onto the pre-rendered CWL helpers board."""

import asyncio
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from ..artwork import ArtAssets, Lettering


LANCZOS = Image.Resampling.LANCZOS
BOARD_ORDER = ('BEH', 'BE4', 'BES', 'BE1', 'BEM', 'BEP', 'BEC', 'BEW', 'BEE')


def _shadow_mask(image, bounds, radius):
    left, top, right, bottom = bounds
    pad = radius * 4
    left, top = max(0, left - pad), max(0, top - pad)
    right, bottom = min(image.width, right + pad), min(image.height, bottom + pad)
    return Image.new('L', (right - left, bottom - top)), left, top


def _shade(image, mask, left, top, radius):
    alpha = mask.filter(ImageFilter.GaussianBlur(radius)).point(lambda v: v * 7 // 10)
    image.paste((12, 5, 4), (left, top, left + mask.width, top + mask.height), alpha)


def _clan_name_shadows(image, clans, column_width):
    # The static board already has the Kanit lettering. Mask its gold faces on
    # the three top plates to reproduce the outline shadow without the render font.
    for clan in clans[:3]:
        left, top = round(100 * clan['nx']) - 4, round(100 * clan['ny']) - 65
        right = round(100 * clan['bx']) + column_width - 65
        green = np.asarray(image.crop((left, top, right, top + 73)).getchannel('G'), float)
        letter = Image.fromarray(((green - 105) * 5).clip(0, 255).astype('uint8')).filter(ImageFilter.MaxFilter(3))
        shadow, x, y = _shadow_mask(image, (left, top, right + 6, top + 82), 6)
        front = Image.new('L', shadow.size)
        front.paste(letter, (left - x, top - y))
        shadow.paste(letter, (left + 6 - x, top + 9 - y))
        opacity = np.asarray(shadow.filter(ImageFilter.GaussianBlur(6)), float) / 255
        opacity *= (1 - np.asarray(front, float) / 255) * .55
        region = image.crop((x, y, x + shadow.width, y + shadow.height))
        pixels = np.asarray(region, float) * (1 - opacity[..., None])
        image.paste(Image.fromarray(pixels.astype('uint8')), (x, y))


def _draw_league(image, board, font, clan, league):
    label = league.replace(' League', '')
    x, y = int(clan['nx'] * 100), int((clan['ny'] + .2) * 100)
    icon_x = x
    icon_path = board / 'leagues' / f"War{label.replace(' ', '')}.png"
    icon = None
    if icon_path.is_file():
        with Image.open(icon_path) as source:
            icon = source.convert('RGBA').resize((int(source.width * 40 / source.height), 40), LANCZOS)
        x += icon.width + 10
    l, t, r, b = font.getbbox(label, stroke_width=3)
    shadow, left, top = _shadow_mask(
        image, (min(icon_x + 3, x + 3 + l), min(y + 5, y + 9 + t), x + 3 + r, max(y + 45, y + 9 + b)), 4,
    )
    if icon is not None:
        shadow.paste(icon.getchannel('A'), (icon_x + 3 - left, y + 5 - top))
    ImageDraw.Draw(shadow).text((x + 3 - left, y + 9 - top), label,
                               font=font, fill=255, stroke_width=3, stroke_fill=255)
    _shade(image, shadow, left, top, 4)
    if icon is not None:
        image.paste(icon, (x - icon.width - 10, y), icon)
    ImageDraw.Draw(image).text((x, y + 4), label, font=font, fill=(232, 205, 160),
                               stroke_width=3, stroke_fill=(24, 10, 6))


def _draw_accounts(image, lettering, clan, names, column_width):
    if not names:
        return
    x = int(clan['bx'] * 100) + 6
    y = int((clan['by'] + clan['bs'] + .34) * 100)
    pitch = min(80, max(1, 320 // len(names)))
    size = max(1, min(46, int(pitch * .70)))
    width = column_width - 65
    runs = [lettering.runs(name) for name in names]
    advances = [lettering.advances(line, size, 0) for line in runs]
    while max(map(sum, advances)) + 12 > width and size > 1:
        size -= 1
        advances = [lettering.advances(line, size, 0) for line in runs]
    last_y = y + (len(names) - 1) * pitch
    shadow, left, top = _shadow_mask(image, (x, y, x + width, last_y + 2 * size + 8), 5)
    for index, (line, advance) in enumerate(zip(runs, advances)):
        lettering.paint(shadow, (x + 4 - left, y + index * pitch + 7 - top),
                        line, advance, size, 255, 4, 255, anchor='la')
    _shade(image, shadow, left, top, 5)
    for index, (line, advance) in enumerate(zip(runs, advances)):
        lettering.paint(image, (x, y + index * pitch), line, advance, size,
                        (255, 250, 240), 4, (24, 10, 6), anchor='la')


@lru_cache(maxsize=1)
def _static_board(art):
    board = art / 'helper-board'
    layout = json.loads((board / 'board_layout.json').read_text(encoding='utf-8'))
    with Image.open(board / 'board-static.png') as source:
        image = source.convert('RGB').resize((2560, round(layout['H'] * 100)), LANCZOS)
    for top in range(0, image.height, 128):
        tile = image.crop((0, top, image.width, min(top + 128, image.height)))
        pixels = ((np.asarray(tile, float) / 255) ** .92) * 1.10
        luminance = (pixels @ [.3, .59, .11])[..., None]
        graded = luminance + (pixels - luminance) * 1.3
        image.paste(Image.fromarray((graded.clip(0, 1) * 255).astype('uint8')), (0, top))
    clans = layout['clans']
    column_width = round((layout['W'] - 2 * layout['frame']) * 100 / 3)
    _clan_name_shadows(image, clans, column_width)
    # Titles are baked into the background. Move just the lettering and
    # let the normal renderer draw badges, leagues and names in their slots.
    original = image.copy()
    by_code = {clan['code']: clan for clan in clans}
    for slot, code in zip(clans, BOARD_ORDER, strict=True):
        if slot['code'] == code:
            continue
        source = by_code[code]
        width = column_width - round((source['nx'] - source['bx']) * 100) - 48
        x, y = round(source['nx'] * 100) - 20, round(source['ny'] * 100) - 76
        title = original.crop((x, y, x + width, y + 106))
        target = round(slot['nx'] * 100) - 20, round(slot['ny'] * 100) - 76
        old = original.crop((*target, target[0] + width, target[1] + title.height))
        gold = np.maximum(np.asarray(title.getchannel('G')), np.asarray(old.getchannel('G')))
        mask = Image.fromarray((gold > 65).astype('uint8') * 255)
        mask = mask.filter(ImageFilter.MaxFilter(17)).filter(ImageFilter.GaussianBlur(4))
        image.paste(title, target, mask)
    return image, [dict(slot, code=code) for slot, code in zip(clans, BOARD_ORDER)], column_width


def draw_helpers_board(art, leagues, badges, picks, emoji_images=None):
    base, clans, column_width = _static_board(art)
    image = base.copy()
    board = art / 'helper-board'
    lettering = Lettering(image, art, emoji_images or {})
    league_font = lettering.font('magic', 30)
    for clan in clans:
        code = clan['code']
        if code in badges:
            size = int(clan['bs'] * 100)
            with Image.open(BytesIO(badges[code])) as source:
                badge = source.convert('RGBA').resize((size, size), LANCZOS)
            x, y = int(clan['bx'] * 100), int(clan['by'] * 100)
            shadow, left, top = _shadow_mask(image, (x + 5, y + 8, x + 5 + size, y + 8 + size), 7)
            shadow.paste(badge.getchannel('A'), (x + 5 - left, y + 8 - top))
            _shade(image, shadow, left, top, 7)
            image.paste(badge, (x, y), badge)
        if league := leagues.get(code):
            _draw_league(image, board, league_font, clan, league)
        _draw_accounts(image, lettering, clan, picks.get(code, ()), column_width)
    output = BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


def board_key(appearances, picks):
    return sha256(repr((2, BOARD_ORDER, sorted(appearances.items()), sorted(picks.items()))).encode()).hexdigest()


class HelperBoard:
    def __init__(self, data_root, fetch):
        self.art = data_root / 'appearance' / 'cwl'
        self.fetch = fetch
        self.assets = ArtAssets(self.art, data_root / 'cache' / 'cwl', fetch)
        self.badges = {}
        self.rendered = None

    async def banner(self):
        return await asyncio.to_thread((self.art / 'helper-board' / 'banner.png').read_bytes)

    async def render(self, key, appearances, picks):
        if self.rendered is not None and self.rendered[0] == key:
            return self.rendered[1]
        leagues = {code: league for code, (league, _) in appearances.items()}
        urls = {code: url for code, (_, url) in appearances.items() if url}
        new_urls = sorted(set(urls.values()) - self.badges.keys())
        loaded = await asyncio.gather(*(self.fetch(url) for url in new_urls))
        self.badges.update(zip(new_urls, loaded))
        self.badges = {url: self.badges[url] for url in set(urls.values())}
        badges = {code: self.badges[url] for code, url in urls.items()}
        names = tuple(name for accounts in picks.values() for name in accounts)
        emoji_images = await self.assets.emoji_for(names)
        png = await asyncio.to_thread(draw_helpers_board, self.art, leagues, badges, picks, emoji_images)
        self.rendered = key, png
        return png
