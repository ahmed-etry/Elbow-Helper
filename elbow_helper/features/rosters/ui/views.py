"""Persistent controls on roster messages."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.pagination import ADAPTIVE_JUMP_THRESHOLD
from elbow_helper.infrastructure.discord.pagination import FIRST_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import format_page_footer
from elbow_helper.infrastructure.discord.pagination import LAST_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

if TYPE_CHECKING:
    from ..cog import Rosters


class RosterMessageView(BaseTimeoutView):
    def __init__(
        self,
        cog: "Rosters",
        roster_id: int,
        *,
        is_open: bool = True,
        buttons_hidden: bool = False,
        page: int = 0,
        page_count: int = 1,
    ):
        super().__init__(timeout=None)
        self.cog = cog
        self.roster_id = roster_id

        refresh = discord.ui.Button(
            emoji="🔁",
            style=discord.ButtonStyle.secondary,
            custom_id=f"roster:refresh:{roster_id}",
            row=0,
        )
        refresh.callback = self.refresh
        self.add_item(refresh)

        if not buttons_hidden:
            signup = discord.ui.Button(
                label="Signup",
                style=discord.ButtonStyle.success,
                custom_id=f"roster:signup:{roster_id}",
                disabled=not is_open,
                row=0,
            )
            signup.callback = self.signup
            self.add_item(signup)

            opt_out = discord.ui.Button(
                label="Opt-out",
                style=discord.ButtonStyle.danger,
                custom_id=f"roster:optout:{roster_id}",
                disabled=not is_open,
                row=0,
            )
            opt_out.callback = self.opt_out
            self.add_item(opt_out)

        settings = discord.ui.Button(
            emoji="⚙️",
            style=discord.ButtonStyle.secondary,
            custom_id=f"roster:settings:{roster_id}",
            row=0,
        )
        settings.callback = self.settings
        self.add_item(settings)

        if page_count > 1:
            if page_count > ADAPTIVE_JUMP_THRESHOLD:
                first = discord.ui.Button(
                    label=FIRST_PAGE_LABEL,
                    style=discord.ButtonStyle.secondary,
                    custom_id=f"roster:first:{roster_id}",
                    disabled=page <= 0,
                    row=1,
                )
                first.callback = self.first_page
                self.add_item(first)

            previous = discord.ui.Button(
                label=PREV_PAGE_LABEL,
                style=discord.ButtonStyle.secondary,
                custom_id=f"roster:previous:{roster_id}",
                disabled=page <= 0,
                row=1,
            )
            previous.callback = self.previous_page
            self.add_item(previous)

            self.add_item(
                discord.ui.Button(
                    label=format_page_footer(page + 1, page_count),
                    style=discord.ButtonStyle.secondary,
                    custom_id=f"roster:page:{roster_id}",
                    disabled=True,
                    row=1,
                )
            )

            following = discord.ui.Button(
                label=NEXT_PAGE_LABEL,
                style=discord.ButtonStyle.secondary,
                custom_id=f"roster:next:{roster_id}",
                disabled=page >= page_count - 1,
                row=1,
            )
            following.callback = self.next_page
            self.add_item(following)

            if page_count > ADAPTIVE_JUMP_THRESHOLD:
                last = discord.ui.Button(
                    label=LAST_PAGE_LABEL,
                    style=discord.ButtonStyle.secondary,
                    custom_id=f"roster:last:{roster_id}",
                    disabled=page >= page_count - 1,
                    row=1,
                )
                last.callback = self.last_page
                self.add_item(last)

    async def refresh(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_refresh(interaction, self.roster_id)

    async def signup(self, interaction: discord.Interaction) -> None:
        await self.cog.show_account_picker(interaction, self.roster_id, mode="signup")

    async def opt_out(self, interaction: discord.Interaction) -> None:
        await self.cog.show_account_picker(interaction, self.roster_id, mode="remove")

    async def settings(self, interaction: discord.Interaction) -> None:
        if not self.cog.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await self.cog.show_settings(interaction, self.roster_id)

    async def first_page(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_page(interaction, self.roster_id, "first")

    async def previous_page(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_page(interaction, self.roster_id, "previous")

    async def next_page(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_page(interaction, self.roster_id, "next")

    async def last_page(self, interaction: discord.Interaction) -> None:
        await self.cog.handle_page(interaction, self.roster_id, "last")
