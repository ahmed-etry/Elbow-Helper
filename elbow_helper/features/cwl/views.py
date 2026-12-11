"""Interactive CWL views."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING

import discord
from elbow_helper.infrastructure.discord.application_emojis import ApplicationEmojiCatalog
from elbow_helper.infrastructure.discord.pagination import (
    ADAPTIVE_JUMP_THRESHOLD, FIRST_PAGE_LABEL, LAST_PAGE_LABEL, NEXT_PAGE_LABEL, PREV_PAGE_LABEL, format_page_footer,
)
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

from .stats.scout import CLASH_UNAVAILABLE

if TYPE_CHECKING:
    from .cog import CwlManagement


CC_STATUS_OPTIONS = {
    "filled": ("Filled", "GreenTick"),
    "partial": ("Partially filled", "PartialTick"),
    "empty": ("Empty", "RedCross"),
}
CC_EMOJI_NAMES = ("CC", *(name for _, name in CC_STATUS_OPTIONS.values()))


def cc_status_line(catalog: ApplicationEmojiCatalog, status: str, text: str) -> str:
    emoji = catalog.get(CC_STATUS_OPTIONS[status][1])
    return f"{emoji} {text}" if emoji else text


class CwlBoardView(BaseTimeoutView):
    def __init__(
        self, cog: CwlManagement, clan_code: str, *, preparation: bool, stats: bool,
        cc_emoji: str | None = None, league_emoji: str | None = None, scout: bool = False,
        scout_emoji: str | None = None,
    ):
        super().__init__(timeout=None)
        self.cog = cog
        self.clan_code = clan_code
        if preparation:
            button = discord.ui.Button(
                label="Update CCs",
                style=discord.ButtonStyle.secondary,
                emoji=cc_emoji,
                custom_id=f"cwl:board:update_ccs:{clan_code.lower()}",
            )
            button.callback = self.show_status_menu
            self.add_item(button)
        if stats:
            button = discord.ui.Button(
                label="CWL Stats",
                style=discord.ButtonStyle.secondary,
                emoji=league_emoji,
                custom_id=f"cwl:board:stats:{clan_code.lower()}",
            )
            button.callback = self.show_stats
            self.add_item(button)
        if scout:
            button = discord.ui.Button(
                label="Scout",
                style=discord.ButtonStyle.secondary,
                emoji=scout_emoji,
                custom_id=f"cwl:board:scout:{clan_code.lower()}",
            )
            button.callback = self.show_scout
            self.add_item(button)

    def _is_current_board(self, interaction: discord.Interaction) -> bool:
        entry = self.cog.cwl_board_registry.get(self.clan_code, {})
        message = interaction.message
        return (message is not None and message.id == entry.get("message")
                and interaction.channel_id == entry.get("channel"))

    async def show_stats(self, interaction: discord.Interaction) -> None:
        if not self._is_current_board(interaction):
            await interaction.response.defer()
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embeds = await self.cog.cwl_board_stats(self.clan_code)
        if embeds:
            await interaction.edit_original_response(embeds=embeds)
        else:
            await interaction.delete_original_response()

    async def show_scout(self, interaction: discord.Interaction) -> None:
        if not self._is_current_board(interaction):
            await interaction.response.defer()
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        pages = await self.cog.cwl_board_scout(self.clan_code)
        if pages is None:
            await interaction.edit_original_response(content=CLASH_UNAVAILABLE)
        elif len(pages) > 1:
            view = CwlScoutPages(pages, interaction.user.id)
            view.bind_message(await interaction.edit_original_response(embed=pages[0], view=view))
        elif pages:
            await interaction.edit_original_response(embed=pages[0])
        else:
            await interaction.delete_original_response()

    async def show_status_menu(self, interaction: discord.Interaction) -> None:
        entry = self.cog.cwl_board_registry.get(self.clan_code, {})
        message = interaction.message
        if (message is None or message.id != entry.get("message")
                or interaction.channel_id != entry.get("channel")):
            await interaction.response.send_message(
                "This is an older CWL status post. Use the latest one.", ephemeral=True,
            )
            return
        war_tag = entry.get("preparation_war_tag")
        if not war_tag:
            await interaction.response.send_message(
                "No CWL preparation day is active right now.", ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        catalog = await self.cog.cwl_cc_emojis.get(required_names=CC_EMOJI_NAMES)
        view = CwlBoardCcSelectView(self.cog, self.clan_code, message, war_tag, catalog)
        view.bind_message(await interaction.edit_original_response(view=view))


class CwlScoutPages(BaseTimeoutView):
    def __init__(self, pages: list[discord.Embed], member_id: int):
        super().__init__(timeout=180)
        self.pages = pages
        self.member_id = member_id
        self.page = 0
        self._page_lock = asyncio.Lock()
        controls = [("prev", PREV_PAGE_LABEL), ("count", None), ("next", NEXT_PAGE_LABEL)]
        if len(pages) > ADAPTIVE_JUMP_THRESHOLD:
            controls = [("first", FIRST_PAGE_LABEL), *controls, ("last", LAST_PAGE_LABEL)]
        self.buttons = {}
        for action, label in controls:
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary,
                                       custom_id=f"cwl:scout:{action}")
            if action != "count":
                button.callback = partial(self.turn, action)
            self.buttons[action] = button
            self.add_item(button)
        self._update_buttons()

    def _targets(self) -> dict[str, int]:
        last = len(self.pages) - 1
        return {"first": 0, "prev": max(0, self.page - 1), "count": self.page,
                "next": min(last, self.page + 1), "last": last}

    def _update_buttons(self) -> None:
        for action, target in self._targets().items():
            if action in self.buttons:
                self.buttons[action].disabled = target == self.page
        self.buttons["count"].label = format_page_footer(self.page + 1, len(self.pages))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.member_id

    async def turn(self, action: str, interaction: discord.Interaction) -> None:
        async with self._page_lock:
            self.page = self._targets()[action]
            self._update_buttons()
            await interaction.response.edit_message(embed=self.pages[self.page], view=self)


class CwlBoardCcSelectView(BaseTimeoutView):
    def __init__(
        self, cog: CwlManagement, clan_code: str, message: discord.Message,
        war_tag: str, catalog: ApplicationEmojiCatalog,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.clan_code = clan_code
        self.board_message = message
        self.war_tag = war_tag
        self.catalog = catalog
        self.select = discord.ui.Select(options=[
            discord.SelectOption(label=label, value=status, emoji=catalog.get(emoji))
            for status, (label, emoji) in CC_STATUS_OPTIONS.items()
        ])
        self.select.callback = self.save_status
        self.add_item(self.select)

    async def save_status(self, interaction: discord.Interaction) -> None:
        status = self.select.values[0]
        await interaction.response.defer()
        result = await self.cog.update_cwl_board_cc_status(
            self.clan_code, status, interaction.user.id, self.board_message.channel.id,
            self.board_message.id, self.war_tag,
        )
        if result.refreshed:
            label = CC_STATUS_OPTIONS[status][0].lower()
            message = cc_status_line(
                self.catalog, status, f"Clan Castles for Round {result.round_number} marked {label}.",
            )
        else:
            message = result.message
        await interaction.edit_original_response(content=message, view=None)
        self.stop()


class CwlTransferHubView(BaseTimeoutView):
    def __init__(self, cog: CwlManagement, *, placements_released: bool):
        super().__init__(timeout=None)
        self.cog = cog

        accounts_button = discord.ui.Button(
            label="Where Am I Playing?",
            style=discord.ButtonStyle.success,
            custom_id="cwl:transfer_hub:accounts",
            disabled=not placements_released,
        )
        accounts_button.callback = self.show_accounts
        self.add_item(accounts_button)

        channels_button = discord.ui.Button(
            label="CWL Channels",
            style=discord.ButtonStyle.secondary,
            custom_id="cwl:transfer_hub:channels",
            disabled=not placements_released,
        )
        channels_button.callback = self.show_channels
        self.add_item(channels_button)

        self.add_item(
            discord.ui.Button(
                label="See All Rosters",
                style=discord.ButtonStyle.link,
                url=cog._full_rosters_url(),
            )
        )

    async def show_accounts(self, interaction: discord.Interaction) -> None:
        await self.cog.show_member_cwl(interaction)

    async def show_channels(self, interaction: discord.Interaction) -> None:
        await self.cog.show_member_cwl_channels(interaction)
