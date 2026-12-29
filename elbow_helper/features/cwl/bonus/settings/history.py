"""Browse the history of CWL bonus scoring changes."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import discord

from elbow_helper.infrastructure.discord.interactions import edit_bound_view
from elbow_helper.infrastructure.discord.pagination import (
    ADAPTIVE_JUMP_THRESHOLD,
    FIRST_PAGE_LABEL,
    LAST_PAGE_LABEL,
    NEXT_PAGE_LABEL,
    PREV_PAGE_LABEL,
    format_page_footer,
)

from .base import LeadBonusSettingsView, _back_button, _settings_embed


class HistoryView(LeadBonusSettingsView):
    PAGE_SIZE = 8

    def __init__(self, cog: Any, clan_code: str, *, offset: int = 0):
        super().__init__()
        self.cog = cog
        self.clan_code = str(clan_code).upper()
        self.offset = max(0, int(offset))
        self.entries, self.total_entries = cog.bonus_config.history(
            self.clan_code,
            limit=self.PAGE_SIZE,
            offset=self.offset,
        )
        self.total_pages = max(1, math.ceil(self.total_entries / self.PAGE_SIZE))
        self.page = min(self.total_pages - 1, self.offset // self.PAGE_SIZE)
        if self.total_pages > ADAPTIVE_JUMP_THRESHOLD:
            first = discord.ui.Button(
                label=FIRST_PAGE_LABEL,
                style=discord.ButtonStyle.secondary,
                disabled=self.page == 0,
                row=0,
            )
            first.callback = self.first
            self.add_item(first)
        previous = discord.ui.Button(
            label=PREV_PAGE_LABEL,
            style=discord.ButtonStyle.secondary,
            disabled=self.page == 0,
            row=0,
        )
        following = discord.ui.Button(
            label=NEXT_PAGE_LABEL,
            style=discord.ButtonStyle.secondary,
            disabled=self.page >= self.total_pages - 1,
            row=0,
        )
        previous.callback = self.previous
        following.callback = self.following
        self.add_item(previous)
        self.add_item(following)
        if self.total_pages > ADAPTIVE_JUMP_THRESHOLD:
            last = discord.ui.Button(
                label=LAST_PAGE_LABEL,
                style=discord.ButtonStyle.secondary,
                disabled=self.page >= self.total_pages - 1,
                row=0,
            )
            last.callback = self.last
            self.add_item(last)
        self.add_item(_back_button(self, row=0))

    def build_embed(self) -> discord.Embed:
        embed = _settings_embed(
            f"Change History - {self.clan_code}",
            "Recent changes to this clan's CWL bonus scoring setup.",
        )
        if self.total_pages > 1:
            embed.set_footer(
                text=format_page_footer(self.page + 1, self.total_pages)
            )
        if not self.entries:
            embed.add_field(name="History", value="No scoring changes have been made from Discord yet.", inline=False)
            return embed
        for entry in self.entries:
            try:
                timestamp = int(datetime.fromisoformat(str(entry.get("ts_utc"))).timestamp())
                when = f"<t:{timestamp}:R>"
            except (TypeError, ValueError):
                when = str(entry.get("ts_utc") or "-")
            actor = str(entry.get("actor_display") or "Unknown")
            summary = str(entry.get("summary") or "Scoring setup updated")
            embed.add_field(
                name=f"{when} - {actor}"[:256],
                value=summary[:1024],
                inline=False,
            )
        return embed

    async def first(self, interaction: discord.Interaction) -> None:
        view = HistoryView(self.cog, self.clan_code, offset=0)
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)

    async def previous(self, interaction: discord.Interaction) -> None:
        view = HistoryView(
            self.cog,
            self.clan_code,
            offset=max(0, self.offset - self.PAGE_SIZE),
        )
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)

    async def following(self, interaction: discord.Interaction) -> None:
        view = HistoryView(
            self.cog,
            self.clan_code,
            offset=self.offset + self.PAGE_SIZE,
        )
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)

    async def last(self, interaction: discord.Interaction) -> None:
        view = HistoryView(
            self.cog,
            self.clan_code,
            offset=(self.total_pages - 1) * self.PAGE_SIZE,
        )
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)
