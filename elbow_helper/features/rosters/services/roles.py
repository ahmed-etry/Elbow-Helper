"""Discord role synchronization for roster membership."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import AsyncExitStack
import logging

import discord
from discord.ext import commands

from ..repository import RosterRepository
from ..models import Roster


LOGGER = logging.getLogger(__name__)

WarRoleClaim = Callable[[int, int], bool]


class RosterRoleSynchronizer:
    """Reconcile a roster role without owning signup workflow decisions."""

    def __init__(
        self,
        bot: commands.Bot,
        repository: RosterRepository,
        war_role_claim: WarRoleClaim,
    ):
        self._bot = bot
        self._repository = repository
        self._war_role_claim = war_role_claim

    async def _can_remove(self, roster: Roster, member_id: int) -> bool:
        needed = await asyncio.to_thread(
            self._repository.role_still_needed,
            roster.role_id,
            member_id,
            excluding_roster_id=roster.id,
        )
        return not needed and not self._war_role_claim(roster.role_id, member_id)

    async def will_change(self, roster: Roster, member_id: int, *, should_have: bool) -> bool:
        guild = self._bot.get_guild(roster.guild_id)
        if guild is None or roster.role_id is None:
            return False
        member = guild.get_member(member_id)
        role = guild.get_role(roster.role_id)
        if member is None or role is None:
            return False
        if should_have:
            return role not in member.roles
        return role in member.roles and await self._can_remove(roster, member_id)

    async def sync(
        self,
        roster: Roster,
        member_id: int,
        *,
        should_have: bool,
        rollback: AsyncExitStack | None = None,
    ) -> bool:
        if roster.role_id is None:
            return True
        guild = self._bot.get_guild(roster.guild_id)
        if guild is None:
            return False
        member = guild.get_member(member_id)
        role = guild.get_role(roster.role_id)
        if not should_have and (member is None or role is None):
            return True
        if member is None or role is None:
            return False
        try:
            if should_have and role not in member.roles:
                await member.add_roles(role, reason=f"Signed up for roster: {roster.name}")
            elif not should_have and role in member.roles and await self._can_remove(roster, member_id):
                await member.remove_roles(role, reason=f"Left roster: {roster.name}")
                if rollback is not None:
                    rollback.push_async_callback(self._restore_role, member, role, roster)
            return True
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning(
                "Could not sync roster role guild=%s member=%s role=%s",
                roster.guild_id,
                member_id,
                roster.role_id,
            )
            return False

    async def _restore_role(self, member: discord.Member, role: discord.Role, roster: Roster) -> None:
        # A successful remove can still be present in Discord's member cache.
        try:
            await member.add_roles(role, reason=f"Signed up for roster: {roster.name}")
        except Exception:
            LOGGER.exception(
                "Could not restore roster role guild=%s member=%s role=%s",
                roster.guild_id, member.id, role.id,
            )
