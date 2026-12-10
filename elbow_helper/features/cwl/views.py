"""Interactive CWL views."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from elbow_helper.infrastructure.discord.application_emojis import ApplicationEmojiCatalog
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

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
        cc_emoji: str | None = None, league_emoji: str | None = None,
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

    async def show_stats(self, interaction: discord.Interaction) -> None:
        entry = self.cog.cwl_board_registry.get(self.clan_code, {})
        message = interaction.message
        if (message is None or message.id != entry.get("message")
                or interaction.channel_id != entry.get("channel")):
            await interaction.response.defer()
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embeds = await self.cog.cwl_board_stats(self.clan_code)
        if embeds:
            await interaction.edit_original_response(embeds=embeds)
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


class CwlPrepRefreshView(BaseTimeoutView):
    def __init__(self, cog: CwlManagement, clan_code: str):
        super().__init__(timeout=None)
        self.cog = cog
        self.clan_code = clan_code
        # Custom ID must stay stable across restarts for persistent views.
        refresh_button = discord.ui.Button(
            emoji="\U0001F501",
            style=discord.ButtonStyle.secondary,
            custom_id=f"cwl:prep_refresh:{clan_code.lower()}",
        )
        refresh_button.callback = self.refresh
        self.add_item(refresh_button)

    async def refresh(self, interaction: discord.Interaction) -> None:
        async def defer() -> None:
            await interaction.response.defer()

        try:
            status, remaining = await self.cog.refresh_prep_dashboard(self.clan_code, on_ready=defer)
        except discord.NotFound:
            return
        if status == "busy":
            await interaction.response.send_message(
                "This clan's roster is already being updated.",
                ephemeral=True,
            )
            return
        if status == "cooldown":
            if remaining == 1:
                cooldown_message = "Wait 1 second before updating the rosters again."
            else:
                cooldown_message = (
                    f"Wait {remaining} seconds before updating the rosters again."
                )
            await interaction.response.send_message(
                cooldown_message,
                ephemeral=True,
            )
            return

        if status == "failed":
            await interaction.followup.send("The roster couldn't be updated. Try again in a moment.", ephemeral=True)
