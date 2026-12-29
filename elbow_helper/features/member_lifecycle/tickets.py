from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import discord

from elbow_helper.configuration.channels import TICKETS_LOG

from .config import (
    TICKET_LOG_SCAN_BATCH_DELAY_SECONDS,
    TICKET_LOG_SCAN_BATCH_SIZE,
    TICKET_LOG_SCAN_MAX_RETRY_SECONDS,
    TICKET_LOG_SCAN_RETRY_SECONDS,
)
from .helpers import ticket_log_value

LOGGER = logging.getLogger(__name__)


def index_ticket_log_entries(state: dict[str, Any], entries) -> None:
    """Only a completed, ordered history page may advance the ticket cursor."""
    owner_links = state["ticket_owner_links"]
    for owner_ids, jump_url in entries:
        for owner_id in owner_ids:
            links = owner_links.setdefault(owner_id, [])
            if jump_url not in links:
                links.append(jump_url)


class TicketIndexMixin:
    @staticmethod
    def _ticket_owner_ids_in_message(message: discord.Message) -> set[str]:
        owner_ids: set[str] = set()
        for embed in message.embeds:
            for field in embed.fields:
                if (field.name or "").strip().lower() != "ticket owner":
                    continue
                owner_ids.update(re.findall(r"\d{15,22}", field.value or ""))
        return owner_ids

    @staticmethod
    def _ticket_scan_retry_seconds(error: discord.HTTPException) -> float:
        retry_after = getattr(error, "retry_after", None)
        if isinstance(retry_after, (int, float)) and retry_after > 0:
            return min(float(retry_after), TICKET_LOG_SCAN_MAX_RETRY_SECONDS)
        return TICKET_LOG_SCAN_RETRY_SECONDS

    async def _refresh_ticket_log_index(self, guild: discord.Guild) -> None:
        channel = guild.get_channel(TICKETS_LOG)
        if channel is None:
            try:
                channel = await guild.fetch_channel(TICKETS_LOG)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOGGER.debug("Ticket log channel not found: %s", TICKETS_LOG)
                return
        if not isinstance(channel, discord.TextChannel):
            LOGGER.debug("Ticket log channel is not a text channel: %s", TICKETS_LOG)
            return

        async with self._ticket_index_lock:
            last_id_raw = self.state.get("ticket_log_last_message_id")
            try:
                cursor_id = int(last_id_raw) if last_id_raw else None
            except (TypeError, ValueError):
                cursor_id = None

            while True:
                history_kwargs: dict[str, Any] = {
                    "limit": TICKET_LOG_SCAN_BATCH_SIZE,
                    "oldest_first": True,
                }
                if cursor_id is not None:
                    history_kwargs["after"] = discord.Object(id=cursor_id)
                try:
                    batch = [msg async for msg in channel.history(**history_kwargs)]
                except discord.Forbidden:
                    LOGGER.warning("Missing permissions to scan ticket logs")
                    return
                except discord.HTTPException as exc:
                    if exc.status == 429:
                        wait_for = self._ticket_scan_retry_seconds(exc)
                        LOGGER.warning("Ticket-log scan hit rate limit; retrying in %.1fs", wait_for)
                        await asyncio.sleep(wait_for)
                        continue
                    LOGGER.warning("Ticket-log scan failed: %s", exc)
                    return

                if not batch:
                    await self.lifecycle_state.update({"ticket_log_index_ready": True})
                    return

                entries = [(self._ticket_owner_ids_in_message(msg), msg.jump_url) for msg in batch]
                cursor_id = batch[-1].id
                finished = len(batch) < TICKET_LOG_SCAN_BATCH_SIZE

                def edit(connection, state, entries=entries, cursor_id=cursor_id, finished=finished):
                    index_ticket_log_entries(state, entries)
                    state["ticket_log_last_message_id"] = str(cursor_id)
                    if finished:
                        state["ticket_log_index_ready"] = True
                    return ()
                await self.lifecycle_state.change(edit)

                if finished:
                    return
                await asyncio.sleep(TICKET_LOG_SCAN_BATCH_DELAY_SECONDS)

    async def ticket_log_field(
        self,
        guild: discord.Guild,
        member_id: int,
        blank_emoji: str | None,
    ) -> tuple[str, str] | None:
        """The member's ticket-log field for a log post, or None when they have no logs."""
        links = await self._find_ticket_log_links_for_member(guild, member_id)
        if not links:
            return None
        name = "Ticket Log" if len(links) == 1 else "Ticket Logs"
        return name, ticket_log_value(links, blank_emoji)

    async def _find_ticket_log_links_for_member(
        self,
        guild: discord.Guild,
        member_id: int,
    ) -> list[str]:
        """Every ticket log of the member, newest first."""
        await self._refresh_ticket_log_index(guild)
        links = self.state.get("ticket_owner_links", {}).get(str(member_id), [])
        return list(reversed(links))
