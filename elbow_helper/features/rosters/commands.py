"""Slash commands and autocomplete for rosters."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone as dt_timezone
import logging
import sqlite3

import discord
from discord import app_commands

from elbow_helper.configuration.clans import CLANS
from elbow_helper.configuration.clans import CLAN_ORDER
from elbow_helper.configuration.roles import LEAD_PLUS
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import warn
from elbow_helper.infrastructure.discord.timezones import build_timezone_choices

from .config import DEFAULT_MAX_MEMBERS
from .config import FAMILY_CLAN_CODE
from .config import MAX_ROSTER_MEMBERS
from .models import Roster
from .services.membership import account_count
from .services.scheduling import due_window
from .services.scheduling import next_window
from .services.service import RosterCapacityError
from .settings import ROSTER_NAME_CONFLICT
from .settings import roster_setup_confirmation
from .ui.settings import ConfirmDeleteView


LOGGER = logging.getLogger(__name__)
CLAN_CHOICES = [
    app_commands.Choice(name="Full clan family", value=FAMILY_CLAN_CODE),
    *[
        app_commands.Choice(name=f"{code} - {CLANS[code].name}", value=code)
        for code in CLAN_ORDER
    ],
]


def _is_roster_name_conflict(error: sqlite3.IntegrityError) -> bool:
    return "UNIQUE constraint failed: rosters.guild_id, rosters.name" in str(error)


class RosterCommandsMixin:
    @staticmethod
    def is_lead(member: discord.abc.User) -> bool:
        return any(role.id in LEAD_PLUS for role in getattr(member, "roles", []))

    async def _require_lead(self, interaction: discord.Interaction) -> bool:
        if self.is_lead(interaction.user):
            return True
        await deny(interaction)
        return False

    async def roster_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None:
            return []
        rows = await self._get_roster_search().rows(interaction.guild_id)
        needle = current.casefold().strip()
        return [
            app_commands.Choice(name=row.name[:100], value=str(row.id))
            for row in rows
            if not needle or needle in row.name.casefold() or needle == str(row.id)
        ][:25]

    async def timezone_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        return build_timezone_choices(current)

    async def _resolve_roster(self, interaction: discord.Interaction, value: str) -> Roster | None:
        try:
            roster = await self.service.get(int(value))
        except (TypeError, ValueError):
            roster = None
        if roster and roster.guild_id == interaction.guild_id:
            return roster
        await warn(interaction, "That roster no longer exists.")
        return None

    @app_commands.choices(clan=CLAN_CHOICES)
    @app_commands.describe(
        name="Name members see at the top of the roster.",
        clan="Show the roster for the full clan family or a single clan.",
        signup_role="Role given while a member has at least one account signed up.",
        max_members="Maximum Clash accounts; defaults to 500.",
    )
    async def roster_create(
        self,
        interaction: discord.Interaction,
        name: str,
        clan: app_commands.Choice[str],
        signup_role: discord.Role | None = None,
        max_members: app_commands.Range[int, 1, MAX_ROSTER_MEMBERS] = DEFAULT_MAX_MEMBERS,
    ) -> None:
        if not await self._require_lead(interaction):
            return
        if interaction.guild_id is None:
            await warn(interaction, "Run this command in the server.")
            return
        clean_name = self.validate_roster_name(name)
        if clean_name is None:
            await warn(interaction, "Enter a roster name between 1 and 100 characters.")
            return
        try:
            roster = await self.create_roster(
                guild_id=interaction.guild_id,
                name=clean_name,
                clan_code=clan.value,
                role_id=signup_role.id if signup_role else None,
                max_members=int(max_members),
            )
        except sqlite3.IntegrityError as error:
            if _is_roster_name_conflict(error):
                await warn(interaction, ROSTER_NAME_CONFLICT)
            else:
                LOGGER.exception("Roster creation failed guild_id=%s", interaction.guild_id)
                await warn(interaction, "The roster couldn't be created.")
            return
        await interaction.response.send_message(
            roster_setup_confirmation("create", roster),
            ephemeral=True,
        )

    @app_commands.autocomplete(roster=roster_autocomplete)
    @app_commands.choices(clan=CLAN_CHOICES)
    @app_commands.describe(
        roster="Roster to update.",
        name="New name members see at the top of the roster.",
        clan="Show the roster for the full clan family or a single clan.",
        signup_role="Role given while a member has at least one account signed up.",
        max_members="Maximum number of Clash accounts that can sign up.",
        min_townhall="Minimum Town Hall for member signups; enter 0 for no minimum.",
        remove_signup_role="Remove the roster's current signup role.",
    )
    async def roster_edit(
        self,
        interaction: discord.Interaction,
        roster: str,
        name: str | None = None,
        clan: app_commands.Choice[str] | None = None,
        signup_role: discord.Role | None = None,
        max_members: app_commands.Range[int, 1, MAX_ROSTER_MEMBERS] | None = None,
        min_townhall: app_commands.Range[int, 0] | None = None,
        remove_signup_role: bool = False,
    ) -> None:
        if not await self._require_lead(interaction):
            return
        target = await self._resolve_roster(interaction, roster)
        if target is None:
            return
        changes, issue = self.roster_edit_changes(
            name=name, clan_code=clan.value if clan else None,
            role_id=signup_role.id if signup_role else None,
            max_members=max_members, min_townhall=min_townhall,
            remove_signup_role=remove_signup_role,
        )
        if issue:
            await warn(interaction, issue)
            return
        try:
            target = await self.update_roster_settings(target, changes)
        except RosterCapacityError as error:
            await warn(interaction, self.roster_capacity_issue(error.current_count))
            return
        except sqlite3.IntegrityError as error:
            if _is_roster_name_conflict(error):
                await warn(interaction, ROSTER_NAME_CONFLICT)
            else:
                LOGGER.exception("Roster update failed roster_id=%s", target.id)
                await warn(interaction, "The roster couldn't be updated.")
            return
        await interaction.response.send_message(roster_setup_confirmation("edit", target), ephemeral=True)

    @app_commands.autocomplete(roster=roster_autocomplete, timezone=timezone_autocomplete)
    @app_commands.describe(
        roster="Roster whose opening and closing times you want to set.",
        opens_on="Opening date and time as YYYY-MM-DD HH:mm.",
        closes_on="Closing date and time as YYYY-MM-DD HH:mm.",
        timezone="Timezone for the opening and closing times.",
        reset_on_open="Clear existing signups when the roster opens.",
    )
    async def roster_timing(
        self,
        interaction: discord.Interaction,
        roster: str,
        opens_on: str | None = None,
        closes_on: str | None = None,
        timezone: str | None = None,
        reset_on_open: bool = True,
    ) -> None:
        if not await self._require_lead(interaction):
            return
        target = await self._resolve_roster(interaction, roster)
        if target is None:
            return
        plan = self.plan_roster_timing(
            target, opens_on=opens_on, closes_on=closes_on,
            timezone=timezone, reset_on_open=reset_on_open,
        )
        if plan["issue"]:
            await warn(interaction, plan["issue"])
            return
        if plan["clear"]:
            await interaction.response.defer(ephemeral=True)
            target = await self.apply_roster_timing(target, plan)
            await interaction.followup.send(
                f"Cleared one-off timing for **{target.name}**.",
                ephemeral=True,
            )
            return
        window = plan["window"]
        await interaction.response.defer(ephemeral=True)
        target = await self.apply_roster_timing(target, plan)
        await interaction.followup.send(
            f"Set **{target.name}** to open {discord.utils.format_dt(window.opens_at)} "
            f"and close {discord.utils.format_dt(window.closes_at)}.",
            ephemeral=True,
        )

    @app_commands.autocomplete(
        roster=roster_autocomplete,
        timezone=timezone_autocomplete,
    )
    @app_commands.describe(
        roster="Roster to schedule.",
        open_day="Opening day: 1–28, last, last-1, or last-2.",
        open_time="Opening time in 24-hour HH:mm format.",
        close_day="Closing day: 1–28, last, last-1, or last-2.",
        close_time="Closing time in 24-hour HH:mm format.",
        timezone="Timezone for the opening and closing times.",
        enabled="Enable or disable this monthly schedule.",
        reset_on_open="Clear existing signups each time the roster opens.",
    )
    async def roster_schedule(
        self,
        interaction: discord.Interaction,
        roster: str,
        open_day: str | None = None,
        open_time: str | None = None,
        close_day: str | None = None,
        close_time: str | None = None,
        timezone: str | None = None,
        enabled: bool = True,
        reset_on_open: bool | None = None,
    ) -> None:
        if not await self._require_lead(interaction):
            return
        target = await self._resolve_roster(interaction, roster)
        if target is None:
            return

        plan = self.plan_roster_schedule(
            target, open_day=open_day, open_time=open_time,
            close_day=close_day, close_time=close_time,
            timezone=timezone, enabled=enabled,
            reset_on_open=reset_on_open,
        )
        if plan["issue"]:
            await warn(interaction, plan["issue"])
            return
        await interaction.response.defer(ephemeral=True)
        _, message = await self.apply_roster_schedule(target, plan)
        await interaction.followup.send(message, ephemeral=True)

    @app_commands.autocomplete(roster=roster_autocomplete)
    @app_commands.describe(roster="Roster to post.")
    async def roster_post(self, interaction: discord.Interaction, roster: str) -> None:
        if not await self._require_lead(interaction):
            return
        target = await self._resolve_roster(interaction, roster)
        if target is None:
            return
        if interaction.channel is None:
            await warn(interaction, "Run this command in the channel where the roster should appear.")
            return
        await interaction.response.defer(thinking=True)
        result = await self.post_roster(
            target.id,
            lambda **kwargs: interaction.edit_original_response(
                content=None, **kwargs,
            ),
            interaction=interaction,
        )
        if result is None:
            await interaction.edit_original_response(
                content="That roster no longer exists.",
            )

    @app_commands.autocomplete(roster=roster_autocomplete)
    @app_commands.describe(roster="Roster whose current signups you want to export.")
    async def roster_export(self, interaction: discord.Interaction, roster: str) -> None:
        if not await self._require_lead(interaction):
            return
        target = await self._resolve_roster(interaction, roster)
        if target is None:
            return
        await interaction.response.defer(ephemeral=True)
        async with self._lock(target.id):
            current = await self.service.get(target.id)
            if current is None:
                await interaction.edit_original_response(content="That roster no longer exists.")
                return
            await self._send_roster_export(interaction, current)

    async def roster_list(self, interaction: discord.Interaction) -> None:
        if not await self._require_lead(interaction):
            return
        if interaction.guild_id is None:
            return
        rows = await self.service.list_for_guild(interaction.guild_id)
        if not rows:
            await interaction.response.send_message("No rosters have been created.", ephemeral=True)
            return
        lines = []
        now = datetime.now(dt_timezone.utc)
        for row in rows:
            if row.one_off_open_ts is not None and row.one_off_close_ts is not None:
                opens_at = datetime.fromtimestamp(row.one_off_open_ts, dt_timezone.utc)
                closes_at = datetime.fromtimestamp(row.one_off_close_ts, dt_timezone.utc)
                schedule = (
                    f"One-off: {discord.utils.format_dt(opens_at)} to "
                    f"{discord.utils.format_dt(closes_at)}"
                )
            elif row.schedule_enabled:
                window = due_window(row, now)
                window_label = "Current"
                if window is None or not window.opens_at <= now < window.closes_at:
                    window = next_window(row, now)
                    window_label = "Next"
                schedule = (
                    f"{window_label}: {discord.utils.format_dt(window.opens_at)} to "
                    f"{discord.utils.format_dt(window.closes_at)}"
                    if window is not None
                    else "Schedule unavailable"
                )
            else:
                schedule = None
            minimum = (
                f", TH{row.min_townhall}+"
                if row.min_townhall is not None
                else ""
            )
            line = (
                f"- **{row.name}** — {row.status.title()} — "
                f"{account_count(row.max_members)} max{minimum}"
            )
            if schedule is not None:
                line += f" — {schedule}"
            lines.append(line)
        await interaction.response.send_message("\n".join(lines), ephemeral=True)

    @app_commands.autocomplete(roster=roster_autocomplete)
    @app_commands.choices(clan=CLAN_CHOICES)
    @app_commands.describe(
        roster="Roster to use as the starting point.",
        name="Name members should see on the new roster.",
        clan="Clan for the new roster. Leave empty to use the source roster's clan.",
        signup_role="Signup role for the new roster. Leave empty to use the source roster's role.",
        max_members="Account limit for the new roster. Leave empty to use the source roster's limit.",
        min_townhall="Town Hall minimum. Leave empty to use the source minimum; enter 0 for none.",
    )
    async def roster_clone(
        self,
        interaction: discord.Interaction,
        roster: str,
        name: str,
        clan: app_commands.Choice[str] | None = None,
        signup_role: discord.Role | None = None,
        max_members: app_commands.Range[int, 1, MAX_ROSTER_MEMBERS] | None = None,
        min_townhall: app_commands.Range[int, 0] | None = None,
    ) -> None:
        if not await self._require_lead(interaction):
            return
        source = await self._resolve_roster(interaction, roster)
        if source is None or interaction.guild_id is None:
            return
        clean_name = self.validate_roster_name(name)
        if clean_name is None:
            await warn(interaction, "Enter a roster name between 1 and 100 characters.")
            return
        try:
            clone = await self.clone_roster(
                source,
                name=clean_name,
                clan_code=clan.value if clan is not None else None,
                role_id=signup_role.id if signup_role is not None else None,
                max_members=int(max_members) if max_members is not None else None,
                min_townhall=(
                    int(min_townhall)
                    if min_townhall is not None
                    else None
                ),
            )
        except sqlite3.IntegrityError as error:
            if _is_roster_name_conflict(error):
                await warn(interaction, ROSTER_NAME_CONFLICT)
            else:
                LOGGER.exception("Roster clone failed source_roster_id=%s", source.id)
                await warn(interaction, "The roster couldn't be created.")
            return
        await interaction.response.send_message(
            roster_setup_confirmation("clone", clone, source=source),
            ephemeral=True,
        )

    @app_commands.autocomplete(roster=roster_autocomplete)
    @app_commands.describe(roster="Roster to permanently delete.")
    async def roster_delete(self, interaction: discord.Interaction, roster: str) -> None:
        if not await self._require_lead(interaction):
            return
        target = await self._resolve_roster(interaction, roster)
        if target is None:
            return
        async with self._lock(target.id):
            target = await self.service.get(target.id)
            if target is None:
                await warn(interaction, "That roster no longer exists.")
                return
            state = await self.roster_deletion_state(target)
        await interaction.response.send_message(
            f"Delete **{target.name}** and all of its signup history?",
            view=ConfirmDeleteView(self, state),
            ephemeral=True,
        )
