"""Shared controls and access checks for CWL bonus settings."""

from __future__ import annotations

from typing import Any, Dict, Optional

import discord

from elbow_helper.configuration.roles import LEAD
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.infrastructure.discord.interactions import deny, edit_bound_view
from elbow_helper.infrastructure.discord.views import BaseTimeoutView


def _is_lead(cog: Any, interaction: discord.Interaction) -> bool:
    return bool(cog._has_any_role(interaction, set(LEAD)))


async def _deny_settings(interaction: discord.Interaction) -> None:
    await deny(interaction, action="edit CWL bonus scoring")


def _load_clan_snapshot(cog: Any, clan_code: str) -> tuple[Dict[str, Any], Dict[str, Any], int]:
    return cog.bonus_scoring_snapshot(clan_code)


def _number(value: Any) -> str:
    return "Not set" if value is None else f"{float(value):g}"


def _settings_embed(title: str, description: str) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=description,
        color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
    )
    embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
    return embed


class LeadBonusSettingsView(BaseTimeoutView):
    def __init__(self, *, timeout: float = 86400):
        super().__init__(timeout=timeout)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        cog = getattr(self, "cog", None)
        if cog is not None and _is_lead(cog, interaction):
            return True
        await _deny_settings(interaction)
        return False


async def _show_home(
    interaction: discord.Interaction,
    parent: LeadBonusSettingsView,
    *,
    notice: Optional[str] = None,
) -> None:
    # The home panel imports each section, so resolve it only when returning.
    from .navigation import BonusSettingsHomeView

    view = BonusSettingsHomeView(parent.cog, parent.clan_code, notice=notice)
    parent.stop()
    await edit_bound_view(interaction, embed=view.build_embed(), view=view)


def _back_button(parent: LeadBonusSettingsView, *, row: int = 2) -> discord.ui.Button:
    button = discord.ui.Button(label="Back", style=discord.ButtonStyle.secondary, row=row)

    async def callback(interaction: discord.Interaction) -> None:
        await _show_home(interaction, parent)

    button.callback = callback
    return button
