"""Roster management actions and confirmations."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.views import BaseTimeoutView
from .accounts import RosterTargetMemberView

if TYPE_CHECKING:
    from ..cog import Rosters


class RosterSettingsSelect(discord.ui.Select):
    def __init__(self, *, is_open: bool, buttons_hidden: bool):
        state_action = "close" if is_open else "open"
        super().__init__(
            placeholder="Select an action",
            options=[
                discord.SelectOption(
                    label="Export to Google Sheets",
                    value="export",
                    description="Create a spreadsheet of the current signups.",
                ),
                discord.SelectOption(
                    label=f"{state_action.title()} roster",
                    value=state_action,
                    description=(
                        "Prevent new signups." if is_open else "Allow new signups."
                    ),
                ),
                discord.SelectOption(
                    label="Clear signups",
                    value="clear",
                    description="Remove every current signup.",
                ),
                discord.SelectOption(
                    label="Show buttons" if buttons_hidden else "Hide buttons",
                    value="toggle_buttons",
                    description=(
                        "Show Signup and Opt-out."
                        if buttons_hidden
                        else "Hide Signup and Opt-out."
                    ),
                ),
                discord.SelectOption(
                    label="Layout",
                    value="layout",
                    description="Choose the roster's columns, order and name lengths.",
                ),
                discord.SelectOption(
                    label="Add accounts",
                    value="add",
                    description="Add accounts for a member.",
                ),
                discord.SelectOption(
                    label="Remove accounts",
                    value="remove",
                    description="Remove accounts from the roster.",
                ),
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, RosterSettingsView):
            await view.run_action(interaction, self.values[0])


class RosterSettingsView(BaseTimeoutView):
    def __init__(
        self,
        cog: "Rosters",
        roster_id: int,
        *,
        is_open: bool,
        buttons_hidden: bool,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.roster_id = roster_id
        self.add_item(
            RosterSettingsSelect(
                is_open=is_open,
                buttons_hidden=buttons_hidden,
            )
        )

    async def run_action(self, interaction: discord.Interaction, action: str) -> None:
        if not self.cog.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        if action == "add":
            await interaction.response.edit_message(
                content=None,
                view=RosterTargetMemberView(self.cog, self.roster_id),
            )
            return
        if action == "remove":
            await self.cog.show_roster_removal_picker(interaction, self.roster_id)
            return
        if action == "layout":
            await self.cog.show_roster_layout(interaction, self.roster_id)
            return
        await self.cog.handle_management_action(interaction, self.roster_id, action)


class ConfirmDeleteView(BaseTimeoutView):
    def __init__(self, cog: "Rosters", state):
        super().__init__(timeout=60)
        self.cog = cog
        self.state = state

    @discord.ui.button(label="Delete roster", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.cog.is_lead(interaction.user):
            await deny(interaction, action="delete this roster")
            return
        await self.cog.confirm_delete(interaction, self.state)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="Roster was not deleted.", view=None)


class ConfirmClearView(BaseTimeoutView):
    def __init__(self, cog: "Rosters", roster_id: int, state):
        super().__init__(timeout=60)
        self.cog = cog
        self.roster_id = roster_id
        self.state = state

    @discord.ui.button(label="Clear current signups", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if not self.cog.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await self.cog.confirm_clear(interaction, self.roster_id, self.state)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.edit_message(content="No signups were cleared.", view=None)
