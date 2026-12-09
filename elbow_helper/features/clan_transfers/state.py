"""Save waiting accounts and their events together in SQLite."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from elbow_helper.data.events import Event, finish_on_cancel, initialize_state, load_state, record, save_state
from .config import DESTINATIONS, REQUEST_TTL_HOURS


REQUEST_TTL = timedelta(hours=REQUEST_TTL_HOURS)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def timestamp_us(at):
    return (at - EPOCH) // timedelta(microseconds=1)


def expiry(entry):
    return datetime.fromisoformat(entry["created_at"]) + REQUEST_TTL


def request_event(kind, code, entry, at, *, via="schedule", actor_id=None):
    started = timestamp_us(datetime.fromisoformat(entry["created_at"]))
    return Event(
        "transfers", f"{entry['user_id']}:{code}:{started}", kind, timestamp_us(at),
        subject_discord_id=entry["user_id"], subject_tag=entry.get("player_tag"), clan_code=code,
        actor_kind=("agent" if via == "agent" else "member") if actor_id is not None else "automatic",
        actor_discord_id=actor_id, via=via, source_channel_id=DESTINATIONS[code][0],
        detail={"after_hours": REQUEST_TTL_HOURS} if kind == "transfer_expired" else {},
    )


def default_state():
    return {"clans": {code: {
        "pending": [], "channel_id": None, "message_id": None,
        "last_ping_at": None, "member_count": None,
        "clan_name": None, "clan_badge_url": None,
        "post_accounts": None, "post_updated_at": None,
    } for code in DESTINATIONS}}


class TransferState:
    def __init__(self, events):
        self.events = events
        self.state = default_state()
        self._lock = asyncio.Lock()

    async def startup(self, at):
        async with self._lock:
            self.state = await self.events.call(self._load, at)

    @staticmethod
    def _load(connection, at):
        old = initialize_state(connection, "transfers", default_state)
        new = default_state()
        for code, saved in old["clans"].items():
            clan = new["clans"][code]
            clan.update({key: saved.get(key, value) for key, value in clan.items() if key != "pending"})
            for entry in saved["pending"]:
                if entry.get("player_tag"):
                    clan["pending"].append(entry)
                    continue
                expires = expiry(entry)
                kind = "transfer_expired" if expires <= at else "transfer_cancelled"
                record(connection, request_event(kind, code, entry, min(at, expires)))
        if new != old:
            save_state(connection, "transfers", new)
        return new

    async def change(self, edit):
        async with self._lock:
            async def complete():
                self.state = await self.events.call(self._change, edit)
            await finish_on_cancel(complete())

    @staticmethod
    def _change(connection, edit):
        state = load_state(connection, "transfers")
        events = edit(state["clans"])
        save_state(connection, "transfers", state)
        for event in events:
            record(connection, event)
        return state

    async def refresh(self):
        async with self._lock:
            self.state = await self.events.call(load_state, "transfers")
