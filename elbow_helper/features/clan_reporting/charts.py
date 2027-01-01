"""Monthly clan war charts, using the same game lettering as the CWL boards."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import discord
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from elbow_helper.features.cwl.artwork import Lettering, rgba

from .config import WAR_CHART_FILENAME


_SIZE = (1600, 830)
_GOLD = (255, 222, 60)
_WHITE = (255, 255, 255)
_SOFT = (222, 205, 194)


def _badge(image: Image.Image, data: bytes | None) -> int:
    """Place the clan badge and return the left edge of the title."""
    left = 56
    if not data:
        return left
    try:
        icon = rgba(BytesIO(data))
    except OSError:
        return left
    bounds = icon.getbbox()
    if not bounds:
        return left
    icon = ImageOps.contain(icon.crop(bounds), (172, 172), Image.Resampling.LANCZOS)
    top = 112 - icon.height // 2
    shadow = Image.new("RGBA", (icon.width + 40, icon.height + 40))
    shadow.paste((0, 0, 0, 150), (20, 20, icon.width + 20, icon.height + 20), icon.getchannel("A"))
    image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(6)), (left - 17, top - 13))
    image.alpha_composite(icon, (left, top))
    return left + icon.width + 32


def _ring(image: Image.Image, outcomes, total: int, center: tuple[int, int]) -> None:
    """Draw the results in legend order, clockwise from twelve o'clock."""
    if not total:
        return
    radius = 235
    # Draw at double resolution so the edges stay smooth in the Discord preview.
    ring = Image.new("RGBA", (radius * 4 + 8,) * 2)
    draw = ImageDraw.Draw(ring)
    position = -90.0
    for _, count, color in outcomes:
        if not count:
            continue
        end = position + 360 * count / total
        gap = 1.25 if count < total else 0
        draw.arc((4, 4, ring.width - 4, ring.height - 4), position + gap, end - gap, fill=color, width=146)
        position = end
    ring = ring.resize((ring.width // 2, ring.height // 2), Image.Resampling.LANCZOS)
    image.alpha_composite(ring, (center[0] - ring.width // 2, center[1] - ring.height // 2))


def build_war_summary_chart(
    clan_name: str,
    month_label: str,
    wins: int,
    losses: int,
    ties: int,
    *,
    art: Path,
    badge: bytes | None = None,
) -> discord.File:
    """Show every war in the ring and only decided wars in the win rate."""
    outcomes = (("Wins", wins, "#78ce3e"), ("Ties", ties, "#ffb62e"), ("Losses", losses, "#f35348"))
    total = wins + ties + losses
    decided = wins + losses
    rate = wins / decided * 100 if decided else 0.0
    win_rate = f"{rate:.1f}".removesuffix(".0") + "%"

    image = Image.composite(
        Image.new("RGBA", _SIZE, (30, 22, 20)), Image.new("RGBA", _SIZE, (50, 37, 32)),
        Image.linear_gradient("L").resize(_SIZE),
    )
    text = Lettering(image, art, {})
    draw = ImageDraw.Draw(image)
    left = _badge(image, badge)
    text.draw((left, 81), clan_name, 59, _GOLD)
    text.draw((left, 157), month_label, 39, _SOFT)
    text.draw((1540, 81), win_rate, 64, _WHITE, anchor="r")
    text.draw((1540, 157), "Win rate", 38, _SOFT, anchor="r")
    draw.line((60, 225, 1540, 225), fill="#5a4438", width=3)

    center = (377, 519)
    _ring(image, outcomes, total, center)
    text.draw((center[0], center[1] - 32), str(total), 107, _WHITE, anchor="m")
    text.draw((center[0], center[1] + 75), "War" if total == 1 else "Wars", 43, _SOFT, anchor="m")
    for index, (label, count, color) in enumerate(outcomes):
        y = center[1] + (index - 1) * 150
        if index:
            draw.line((778, y - 75, 1470, y - 75), fill="#4c3b33", width=3)
        draw.rounded_rectangle((778, y - 23, 824, y + 23), radius=10, fill=color)
        text.draw((863, y), label, 53, _WHITE)
        text.draw((1470, y), str(count), 68, _WHITE, anchor="r")

    buffer = BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    buffer.seek(0)
    return discord.File(buffer, filename=WAR_CHART_FILENAME)
