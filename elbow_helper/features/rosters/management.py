"""Roster setup, editing, cloning and deletion."""

from __future__ import annotations

import asyncio
import logging

import discord

from .models import Roster
from .services.membership import account_count
from .services.service import RosterDeleteCleanupError
from .settings import clean_roster_name
from .settings import roster_setup_confirmation
from .settings import validate_roster_setup


LOGGER = logging.getLogger(__name__)


class RosterManagementMixin:
    @staticmethod
    def validate_roster_name(value: str) -> str | None:
        return clean_roster_name(value)

    async def roster_name_available(self, guild_id: int, name: str) -> bool:
        rows = await self.service.list_for_guild(guild_id)
        return all(row.name.casefold() != name.casefold() for row in rows)

    async def create_roster(self, *, guild_id: int, name: str,
                            clan_code: str, role_id: int | None,
                            max_members: int) -> Roster:
        return await self.service.create(
            guild_id=guild_id, name=name, clan_code=clan_code,
            role_id=role_id, max_members=max_members,
        )

    async def get_roster(self, roster_id: int) -> Roster | None:
        return await self.service.get(roster_id)

    def roster_edit_changes(self, *, name: str | None,
                            clan_code: str | None, role_id: int | None,
                            max_members: int | None,
                            min_townhall: int | None,
                            remove_signup_role: bool) -> tuple[dict[str, object], str | None]:
        if role_id is not None and remove_signup_role:
            return {}, "Choose a signup role or remove it, not both."
        try:
            values = validate_roster_setup(name=name, max_members=max_members,
                                           min_townhall=min_townhall)
        except ValueError as error:
            return {}, str(error)
        changes: dict[str, object] = {}
        if name is not None:
            changes["name"] = values["name"]
        if clan_code is not None:
            changes["clan_code"] = clan_code
        if role_id is not None:
            changes["role_id"] = role_id
        elif remove_signup_role:
            changes["role_id"] = None
        if max_members is not None:
            changes["max_members"] = values["max_members"]
        if min_townhall is not None and min_townhall > 0:
            changes["min_townhall"] = values["min_townhall"]
        elif min_townhall == 0:
            changes["min_townhall"] = None
        if not changes:
            return {}, "Choose at least one roster setting to change."
        return changes, None

    async def roster_edit_state(self, roster: Roster) -> dict[str, object]:
        members = await self.service.list_members(roster)
        posts = await asyncio.to_thread(self._repository.list_posts, roster.id)
        return {
            "roster": roster,
            "account_count": len(members),
            "accounts": tuple(sorted((row.player_tag, row.discord_user_id) for row in members)),
            "member_ids": tuple(sorted({row.discord_user_id for row in members})),
            "posts": tuple(sorted((post.channel_id, post.message_id) for post in posts)),
        }

    @staticmethod
    def roster_capacity_issue(current_count: int) -> str:
        return (f"This roster already has {account_count(current_count)} signed up. "
                f"Choose {current_count} or higher.")

    async def update_roster_settings(self, roster: Roster,
                                     changes: dict[str, object]) -> Roster:
        async with self._lock(roster.id):
            return await self.service.update(roster, changes)

    def roster_clone_settings(self, source: Roster, *, name: str,
                              clan_code: str | None, role_id: int | None,
                              max_members: int | None,
                              min_townhall: int | None) -> dict[str, object]:
        return {
            "source_id": source.id, "source_name": source.name,
            "name": name,
            "clan_code": clan_code if clan_code is not None else source.clan_code,
            "role_id": role_id if role_id is not None else source.role_id,
            "max_members": max_members if max_members is not None else source.max_members,
            "min_townhall": (source.min_townhall if min_townhall is None
                             else min_townhall or None),
            "buttons_hidden": source.buttons_hidden,
            "schedule_enabled": source.schedule_enabled,
            "schedule_utc_offset": source.schedule_utc_offset,
            "open_day": source.open_day, "open_time": source.open_time,
            "close_day": source.close_day, "close_time": source.close_time,
            "reset_on_open": source.reset_on_open,
        }

    async def clone_roster(self, source: Roster, *, name: str,
                           clan_code: str | None, role_id: int | None,
                           max_members: int | None,
                           min_townhall: int | None) -> Roster:
        return await self.service.clone(
            source, name=name, clan_code=clan_code, role_id=role_id,
            max_members=max_members, min_townhall=min_townhall,
        )

    async def roster_deletion_state(self, roster: Roster) -> dict[str, object]:
        members = await self.service.list_members(roster)
        posts = await asyncio.to_thread(self._repository.list_posts, roster.id)
        history = []
        before_id = None
        while True:
            page = await asyncio.to_thread(
                self._repository.list_cycles, roster.guild_id, roster.id,
                before_id=before_id, limit=100,
            )
            if page is None:
                break
            for cycle in page.cycles:
                rows = await asyncio.to_thread(
                    self._repository.list_members, roster.id, cycle.id,
                )
                history.append((cycle.id, tuple(sorted(
                    (row.player_tag, row.discord_user_id) for row in rows
                ))))
            before_id = page.next_before_id
            if before_id is None:
                break
        return {
            "roster": roster,
            "member_ids": tuple(sorted({row.discord_user_id for row in members})),
            "posts": tuple(sorted((post.channel_id, post.message_id) for post in posts)),
            "history": tuple(history),
        }

    async def roster_deletion_issue(self, state, check_members=None) -> str | None:
        expected = state["roster"]
        current = await self.service.get(expected.id)
        if current is None or current.guild_id != expected.guild_id:
            return "That roster no longer exists."
        if current.name != expected.name:
            return "The roster was renamed after the card was shown."
        if current.role_id != expected.role_id:
            return "The roster's signup role changed after the card was shown."
        if current.active_cycle_id != expected.active_cycle_id:
            return "The roster is now using a different signup cycle."
        live = await self.roster_deletion_state(current)
        if live["history"] != state["history"]:
            return "The signup history that would be deleted changed."
        if live["posts"] != state["posts"]:
            return "The roster posts that would be removed changed."
        if check_members is not None:
            return await check_members(current, live["member_ids"])
        return None

    async def delete_roster(self, state, check_members=None) -> str | None:
        """Both confirmation routes recheck the same snapshot inside the signup lock."""
        roster = state["roster"]
        async with self._lock(roster.id):
            issue = await self.roster_deletion_issue(state, check_members)
            if issue is None:
                await self.service.delete(roster)
            return issue

    async def confirm_delete(self, interaction: discord.Interaction, state) -> None:
        await interaction.response.defer()
        roster = state["roster"]
        try:
            reason = await self.delete_roster(state)
            if reason is not None:
                await interaction.edit_original_response(content=reason, view=None)
                return
        except RosterDeleteCleanupError as error:
            LOGGER.warning(
                "Roster deletion cleanup incomplete roster_id=%s members=%s messages=%s",
                roster.id,
                error.member_ids,
                error.message_ids,
            )
            await interaction.edit_original_response(
                content=(
                    f"**{roster.name}** was not deleted because one or more "
                    "signup roles or roster posts could not be removed. Try again."
                ),
                view=None,
            )
            return
        await interaction.edit_original_response(
            content=roster_setup_confirmation("delete", roster),
            view=None,
        )
