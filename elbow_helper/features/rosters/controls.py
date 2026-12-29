"""Roster settings panel, layout and signup controls."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone as dt_timezone
import time

import discord

from elbow_helper.infrastructure.discord.application_emojis import loading_status
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import warn

from .models import Roster
from .ui.layout import ROSTER_LAYOUT_PROMPT
from .ui.layout import RosterLayoutView
from .ui.layout import roster_layout_columns_feedback
from .ui.layout import roster_layout_lengths_feedback
from .ui.layout import roster_layout_order_feedback
from .ui.settings import ConfirmClearView
from .ui.settings import RosterSettingsView


class RosterControlsMixin:
    async def show_settings(self, interaction: discord.Interaction, roster_id: int) -> None:
        roster = await self.service.get(roster_id)
        if roster is None:
            await warn(interaction, "That roster no longer exists.")
            return
        await interaction.response.send_message(
            view=RosterSettingsView(
                self,
                roster_id,
                is_open=roster.status == "open",
                buttons_hidden=roster.buttons_hidden,
            ),
            ephemeral=True,
        )

    async def show_roster_settings(
        self,
        interaction: discord.Interaction,
        roster_id: int,
    ) -> None:
        roster = await self.service.get(roster_id)
        if roster is None:
            await interaction.response.edit_message(
                content="That roster no longer exists.",
                view=None,
            )
            return
        await interaction.response.edit_message(
            content=None,
            view=RosterSettingsView(
                self,
                roster.id,
                is_open=roster.status == "open",
                buttons_hidden=roster.buttons_hidden,
            ),
        )

    async def show_roster_layout(
        self,
        interaction: discord.Interaction,
        roster_id: int,
    ) -> None:
        roster = await self.service.get(roster_id)
        if roster is None:
            await interaction.response.edit_message(
                content="That roster no longer exists.",
                view=None,
            )
            return
        layout = await self.service.get_layout(roster.id)
        await interaction.response.edit_message(
            content=ROSTER_LAYOUT_PROMPT,
            view=RosterLayoutView(self, roster.id, layout),
        )

    async def roster_layout_state(self, roster_id: int):
        roster = await self.service.get(roster_id)
        if roster is None:
            return None
        return roster, await self.service.get_layout(roster_id)

    async def set_roster_layout(self, roster_id: int, **changes):
        """Apply layout changes for the panel and agent."""
        async with self._lock(roster_id):
            return await self.service.update_layout(roster_id, **changes)

    async def update_roster_layout_columns(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        columns: set[str],
    ) -> None:
        if not self.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.defer()
        roster, layout = await self.set_roster_layout(
            roster_id,
            show_townhall="townhall" in columns,
            show_discord="discord" in columns,
            show_clan="clan" in columns,
        )
        if roster is None:
            await interaction.edit_original_response(
                content="That roster no longer exists.", view=None,
            )
            return
        await interaction.edit_original_response(
            content=roster_layout_columns_feedback(layout),
            view=RosterLayoutView(self, roster.id, layout),
        )

    async def update_roster_layout_order(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        sort_order: str,
    ) -> None:
        if not self.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.defer()
        roster, layout = await self.set_roster_layout(
            roster_id, sort_order=sort_order,
        )
        if roster is None:
            await interaction.edit_original_response(
                content="That roster no longer exists.", view=None,
            )
            return
        await interaction.edit_original_response(
            content=roster_layout_order_feedback(layout),
            view=RosterLayoutView(self, roster.id, layout),
        )

    async def update_roster_layout_widths(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        *,
        player_width: int,
        discord_width: int,
    ) -> None:
        if not self.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.defer()
        roster, layout = await self.set_roster_layout(
            roster_id, player_width=player_width,
            discord_width=discord_width,
        )
        if roster is None:
            await interaction.edit_original_response(
                content="That roster no longer exists.", view=None,
            )
            return
        await interaction.edit_original_response(
            content=roster_layout_lengths_feedback(layout),
            view=RosterLayoutView(self, roster.id, layout),
        )

    async def roster_management_state(self, roster_id: int) -> dict[str, object] | None:
        roster = await self.service.get(roster_id)
        return await self.roster_edit_state(roster) if roster is not None else None

    def roster_can_open_now(self, roster: Roster) -> bool:
        opens, _ = self.automation.manual_open_window(roster, datetime.now(dt_timezone.utc))
        return opens

    def manual_open_resets_signups(self, roster: Roster) -> bool:
        opens, cycle_key = self.automation.manual_open_window(roster, datetime.now(dt_timezone.utc))
        return (opens and cycle_key is not None and cycle_key != roster.last_open_cycle_key
                and roster.reset_on_open)

    async def change_roster_management(self, roster_id: int, action: str, recheck=None) -> str:
        """Apply a roster management control and return its existing reply text."""
        if action not in {"open", "close", "toggle_buttons"}:
            raise ValueError("Unknown roster management action")
        async with self._lock(roster_id):
            if recheck is not None:
                await recheck()
            roster = await self.service.get(roster_id)
            if roster is None:
                return "That roster no longer exists."
            if action == "open":
                roster = await self.service.open(roster)
                if roster.status == "open":
                    return f"Opened **{roster.name}**."
                if (roster.one_off_open_ts is not None
                        and int(time.time()) < roster.one_off_open_ts):
                    return (f"**{roster.name}** opens "
                            f"{discord.utils.format_dt(datetime.fromtimestamp(roster.one_off_open_ts, dt_timezone.utc))}.")
                return f"**{roster.name}** has passed its closing time."
            if action == "close":
                roster = await self.service.close(roster)
                return f"Closed **{roster.name}**."
            roster = await self.service.toggle_buttons(roster)
            return "Buttons shown." if not roster.buttons_hidden else "Buttons hidden."

    async def clear_roster_signups(self, roster_id: int, recheck=None):
        """Clear current signups for both the panel and agent."""
        return await self.membership.clear(roster_id, recheck)

    async def handle_management_action(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        action: str,
    ) -> None:
        if not self.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        if action == "clear":
            async with self._lock(roster_id):
                state = await self.roster_management_state(roster_id)
            if state is None:
                await interaction.response.edit_message(content="That roster no longer exists.", view=None)
                return
            await interaction.response.edit_message(
                content="Clear all current signups from this roster?",
                view=ConfirmClearView(self, roster_id, state),
            )
            return
        if action == "export":
            await interaction.response.edit_message(
                content=await loading_status(self.bot, "Exporting signups"),
                view=None,
            )
        else:
            await interaction.response.defer()
        if action == "export":
            async with self._lock(roster_id):
                roster = await self.service.get(roster_id)
                if roster is None:
                    await interaction.edit_original_response(
                        content="That roster no longer exists.", view=None,
                    )
                    return
                await self._send_roster_export(interaction, roster)
            return
        text = (await self.change_roster_management(roster_id, action)
                if action in {"open", "close", "toggle_buttons"}
                else "That roster action isn't available.")
        await interaction.edit_original_response(content=text, view=None)

    async def confirm_clear(self, interaction: discord.Interaction, roster_id: int, state) -> None:
        await interaction.response.edit_message(
            content=await loading_status(self.bot, "Clearing signups"),
            view=None,
        )
        async def recheck():
            current = await self.roster_management_state(roster_id)
            if current is None:
                return "That roster no longer exists."
            if current["roster"].role_id != state["roster"].role_id:
                return "The roster's signup role changed after the card was shown."
            if (current["roster"].active_cycle_id != state["roster"].active_cycle_id
                    or current["accounts"] != state["accounts"]):
                return "The signups that would be cleared changed after the card was shown."
            return None

        result = await self.clear_roster_signups(roster_id, recheck)
        await interaction.edit_original_response(content=result.message, view=None)
