"""The bot's channel and thread renames, held back to Discord's limit."""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any
from weakref import WeakValueDictionary

import discord
from discord.ext import tasks

from elbow_helper.core.background import start_resilient_loop
from elbow_helper.data.events import initialize_state, load_state, save_state

LOGGER = logging.getLogger(__name__)
WORKFLOW = "renames"
LIMIT = 2
WINDOW_SECONDS = 600


def rename_notice(channel: Any, due_at: int) -> str:
    kind = "thread" if isinstance(channel, discord.Thread) else "channel"
    return (f"Discord is rate limiting renames. The {kind} will be renamed at <t:{due_at}:t>, "
            "nothing for you to do.")


async def edit_keeping_archived(channel: Any, *, reason: str | None = None, **fields: Any) -> None:
    """Discord refuses changes to an archived thread, so open it for the change and archive it again."""
    if isinstance(channel, discord.Thread) and channel.archived:
        await channel.edit(archived=False, reason=reason, **fields)
        await channel.edit(archived=True, reason=reason)
    else:
        await channel.edit(reason=reason, **fields)


class ChannelRenames:
    """Rename now when the limit allows it, otherwise save the name and rename when due.

    Only the bot's own renames are counted."""

    def __init__(self, bot: Any, events: Any):
        self.bot = bot
        self.events = events
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    async def on_ready(self) -> None:
        if not self._run_pending.is_running():
            start_resilient_loop(self._run_pending)

    async def name(self, channel: Any) -> str:
        """The name the channel is going to have: the pending one, else the current one."""
        state = await self.events.call(load_state, WORKFLOW) or {}
        pending = state.get(str(channel.id), {}).get("pending")
        return pending["name"] if pending else channel.name

    async def rename(self, channel: Any, name: str, reason: str | None = None) -> int | None:
        """Return None once the channel has the name, or when a scheduled rename is due."""
        async with self._lock(channel.id):
            def prepare(entry, now):
                entry.pop("pending", None)
                if name == channel.name or len(entry["renamed"]) < LIMIT:
                    return None
                due_at = math.ceil(entry["renamed"][-LIMIT] + WINDOW_SECONDS)
                entry["pending"] = {"name": name, "reason": reason, "due_at": due_at}
                return due_at

            due_at = await self._change(channel.id, prepare)
            if due_at is None and name != channel.name:
                await edit_keeping_archived(channel, name=name, reason=reason)
                await self.count(channel.id)
            return due_at

    async def count(self, channel_id: int) -> None:
        """Count a rename the bot has made."""
        await self._change(channel_id, lambda entry, now: entry["renamed"].append(now))

    def _lock(self, channel_id: int) -> asyncio.Lock:
        return self._locks.setdefault(channel_id, asyncio.Lock())

    async def _change(self, channel_id: int, edit):
        def write(connection):
            state = initialize_state(connection, WORKFLOW, dict)
            now = time.time()
            entry = state.setdefault(str(channel_id), {"renamed": []})
            entry["renamed"] = [at for at in entry["renamed"] if now - at < WINDOW_SECONDS]
            result = edit(entry, now)
            for key, row in list(state.items()):
                if not row.get("pending") and all(now - at >= WINDOW_SECONDS for at in row["renamed"]):
                    del state[key]
            save_state(connection, WORKFLOW, state)
            return result

        return await self.events.call(write)

    @tasks.loop(seconds=15)
    async def _run_pending(self) -> None:
        state = await self.events.call(load_state, WORKFLOW) or {}
        for key, entry in state.items():
            if entry.get("pending") and entry["pending"]["due_at"] <= time.time():
                await self._rename_pending(int(key))

    async def _rename_pending(self, channel_id: int) -> None:
        async with self._lock(channel_id):
            def take(entry, now):
                pending = entry.get("pending")
                if not pending or pending["due_at"] > now:
                    return None
                if len(entry["renamed"]) >= LIMIT:
                    pending["due_at"] = math.ceil(entry["renamed"][-LIMIT] + WINDOW_SECONDS)
                    return None
                return pending

            pending = await self._change(channel_id, take)
            if pending is None:
                return
            try:
                channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
                if channel.name != pending["name"]:
                    await edit_keeping_archived(channel, name=pending["name"], reason=pending["reason"])
                    await self.count(channel_id)
            except discord.NotFound:
                pass
            except discord.Forbidden:
                LOGGER.warning("Missing permission for the scheduled rename of channel %s", channel_id)
            except discord.HTTPException as error:
                LOGGER.warning("Scheduled rename of channel %s will be retried: %s", channel_id, error)

                def postpone(entry, now):
                    entry["pending"]["due_at"] = math.ceil(now + WINDOW_SECONDS)

                await self._change(channel_id, postpone)
                return
            await self._change(channel_id, lambda entry, now: entry.pop("pending", None))
