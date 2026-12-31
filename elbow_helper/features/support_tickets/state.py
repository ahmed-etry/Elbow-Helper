"""Ticket registrations, handoffs and their workflow events."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from math import ceil
import time
from weakref import WeakValueDictionary

from elbow_helper.data.events import Event, finish_on_cancel, initialize_state, load_state, now_us, record, save_state

from .config import TICKET_CATEGORIES

WORKFLOW = "support"


def ticket_event(channel_id, info, kind, *, at=None, actor_id=None, via="command"):
    return Event(
        WORKFLOW, str(channel_id), kind, now_us() if at is None else at,
        subject_discord_id=info.get("owner"), actor_discord_id=actor_id,
        actor_kind="import" if via == "import" else
        ("agent" if via == "agent" else "member") if actor_id is not None else "automatic",
        via=via, source_channel_id=channel_id,
        detail={"source": info.get("source", "reactivation")},
        sequence=info.get("_revision", 0),
    )


class TicketState:
    """Save ticket registrations and their events together in SQLite."""

    def __init__(self, events):
        self.events = events
        self.state = {}
        self._lock = asyncio.Lock()
        self._deleting = {}
        self._channel_locks = WeakValueDictionary()

    def channel_lock(self, channel_id):
        return self._channel_locks.setdefault(channel_id, asyncio.Lock())

    def registration(self, channel_id):
        return deepcopy(self.state.get(str(channel_id)))

    async def startup(self):
        async with self._lock:
            async def complete():
                self.state = await self.events.call(self._load)
            await finish_on_cancel(complete())
        self.events.register_member_deletion(WORKFLOW, self.refresh_after_deletion)

    def _load(self, connection):
        return initialize_state(connection, 'support', dict)

    async def _change(self, edit):
        async with self._lock:
            async def complete():
                def write(connection):
                    state = load_state(connection, WORKFLOW)
                    result = edit(connection, state)
                    save_state(connection, WORKFLOW, state)
                    return state, result
                self.state, result = await self.events.call(write)
                return result
            return await finish_on_cancel(complete())

    async def register(self, channel_id, info, *, actor_id, via="command"):
        info = deepcopy(info)
        # Only tickets created under this policy get a deadline. Old registrations
        # and recruitment's separate finalization schedule stay untouched.
        if info.get("source") in TICKET_CATEGORIES:
            info["_delete_after_seconds"] = 24 * 60 * 60

        def edit(connection, state):
            key = str(channel_id)
            if key in state:
                return False
            state[key] = info
            record(connection, ticket_event(channel_id, info, "ticket_opened", actor_id=actor_id, via=via))
            return True
        return await self._change(edit)

    async def save_transcript(self, channel_id, log_channel_id, log_message_id, *, status_id):
        def edit(connection, state):
            info = state.get(str(channel_id))
            if info is None or info.get("_status", "open") != "open":
                return False
            saved = {"channel": log_channel_id, "message": log_message_id, "status_id": status_id}
            if "_delete_after_seconds" in info:
                saved["delete_at"] = ceil(time.time()) + info["_delete_after_seconds"]
            info["_transcript"] = saved
            return True
        return await self._change(edit)

    async def cancel_deletion(self, channel_id):
        """Disarm the current deadline before granting the owner access again."""
        def edit(connection, state):
            info = state.get(str(channel_id))
            if info and info.get("_transcript"):
                info["_transcript"].pop("delete_at", None)
        await self._change(edit)

    def due_deletions(self, now: int):
        for key, info in self.state.items():
            saved = info.get("_transcript")
            if (info.get("_status") == "closed" and not info.get("_closing")
                    and info.get("source") in TICKET_CATEGORIES
                    and saved and isinstance(saved.get("delete_at"), int)
                    and 0 < saved["delete_at"] <= now):
                yield int(key), saved

    async def set_closing(self, channel_id, closing):
        def edit(connection, state):
            info = state.get(str(channel_id))
            if info is None:
                return False
            if closing is None:
                info.pop("_closing", None)
            else:
                info["_closing"] = closing
            return True
        return await self._change(edit)

    async def finish_intake(self, channel_id):
        def edit(connection, state):
            info = state.get(str(channel_id))
            if info is None:
                return False
            info.pop("_intake_pending", None)
            info.pop("_application", None)
            return True
        return await self._change(edit)

    async def transition(self, channel_id, status, *, actor_id=None, via="command", controls_id=None):
        if status not in {"closed", "open", "deleted"}:
            raise ValueError("Invalid ticket status")
        def edit(connection, state):
            info = state.get(str(channel_id))
            if info is None or info.get("_status", "open") == status:
                return False
            info["_revision"] = info.get("_revision", 0) + 1
            info["_status"] = status
            info.pop("_closing", None)
            if status == "open":
                info.pop("_transcript", None)
                info.pop("_controls_id", None)
            elif status == "closed" and controls_id is not None:
                info["_controls_id"] = controls_id
            kind = {"closed": "ticket_closed", "open": "ticket_reopened", "deleted": "ticket_deleted"}[status]
            record(connection, ticket_event(channel_id, info, kind, actor_id=actor_id, via=via))
            if status == "deleted":
                del state[str(channel_id)]
            return True
        return await self._change(edit)

    async def refresh_after_deletion(self, discord_id):
        async with self._lock:
            self.state = await self.events.call(load_state, WORKFLOW)

    async def delete_channel(self, channel, *, actor_id, via="button"):
        self._deleting[channel.id] = (actor_id, via)
        try:
            await channel.delete()
            await self.channel_deleted(channel.id)
        finally:
            self._deleting.pop(channel.id, None)

    async def channel_deleted(self, channel_id):
        actor_id, via = self._deleting.get(channel_id, (None, "schedule"))
        return await self.transition(channel_id, "deleted", actor_id=actor_id, via=via)
