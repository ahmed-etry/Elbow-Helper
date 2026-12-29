"""Application intake and record lifecycle."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import discord

from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import CO_APPLICANT_ROLE_ID, CO_LEADER_ROLE_ID
from elbow_helper.infrastructure.discord.message_text import normalize_message

from ..config import TICKET_TOOL_ID, TICKET_TYPES
from .access import CASE_KINDS, DONE_STAGES, _already_in_role, _owner_can_write
from .reminders import ESCALATE_AFTER
from .roles import CWL, LEADERSHIP, TRACKS, _ids

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Facts:
    kind: str
    applicant: int


def facts_from_starter(message: discord.Message) -> Facts | None:
    """Kind and applicant, trusted only from Ticket Tool's own opening message."""
    if message.author.id != TICKET_TOOL_ID:
        return None
    text = normalize_message(message.content)
    users, roles = set(message.raw_mentions), set(message.raw_role_mentions)
    if len(users) != 1:
        return None
    kinds = []
    if TICKET_TYPES["join_leadership"]["trigger"] in text and CO_LEADER_ROLE_ID in roles:
        kinds.append(LEADERSHIP)
    if TICKET_TYPES[CWL]["trigger"] in text and CO_LEADER_ROLE_ID in roles:
        kinds.append(CWL)
    if TICKET_TYPES["intern"]["trigger"] in text:
        kinds += [key for key, track in TRACKS.items() if {track.full, track.main} <= roles]
    return Facts(kinds[0], next(iter(users))) if len(kinds) == 1 else None


def _active_application(rows: list[dict], facts: Facts) -> bool:
    return any(row["stage"] not in DONE_STAGES
               and Facts(row["kind"], row["applicant"]) == facts for row in rows)


class ApplicationIntakeMixin:
    async def native_guidance_issue(self, kind: str, applicant: discord.Member) -> bool:
        """Caller holds the intake lock until the corresponding record is saved."""
        return ((kind in CASE_KINDS and _already_in_role(kind, applicant))
                or _active_application(await self.development.list(), Facts(kind, applicant.id)))

    async def start_ticket_guidance(self, starter: discord.Message) -> None:
        """Save a record for a new ticket opened by Ticket Tool."""
        facts, channel = facts_from_starter(starter), starter.channel
        if facts is None or channel.guild.id != GUILD_ID:
            return
        try:
            async with self._dev_lock:
                await self._create(channel, facts)
        except discord.HTTPException:
            LOGGER.warning("Could not record a new ticket in #%s", channel.name, exc_info=True)

    async def _create(self, channel: discord.TextChannel, facts: Facts) -> dict | None:
        rows = await self.development.list()
        if any(row["key"] == str(channel.id) for row in rows) or _active_application(rows, facts):
            return None
        stage = "open"
        if facts.kind in CASE_KINDS:
            try:
                member = await channel.guild.fetch_member(facts.applicant)
            except discord.NotFound:
                return None
            if _already_in_role(facts.kind, member) or not _owner_can_write(channel, member):
                return None
            if facts.kind == LEADERSHIP and CO_APPLICANT_ROLE_ID in _ids(member):
                stage = "candidate"
        now = int(time.time())
        row = {
            "key": str(channel.id), "channel": channel.id, "applicant": facts.applicant, "kind": facts.kind,
            "stage": stage, "handler": 0, "due": now + ESCALATE_AFTER, "created": now,
            "notice": 0, "reminded": 0, "rev": 0,
        }
        await self.development.save(row)
        row = await self._sync_notice(row)
        return row

    async def _row(self, key: str) -> dict | None:
        return next((row for row in await self.development.list() if row["key"] == key), None)

    async def _commit(self, row: dict, repost: bool = False, **changes) -> dict:
        new = {**row, **changes, "rev": row["rev"] + 1}
        await self.development.save(new, expected_rev=row["rev"])
        new = await self._sync_notice(new, repost)
        return new

    async def _close(self, row: dict) -> None:
        await self.development.drop(row["key"])
        if row["notice"]:
            await self._delete_notice(row["notice"])
        await self._invitation_changed()
