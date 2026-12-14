"""Saved application follow-up records."""

from __future__ import annotations

import asyncio

from elbow_helper.data.events import finish_on_cancel, initialize_state, load_state, save_state

from .model import WORKFLOW, _clean
from .role_changes import DevelopmentRoles


class Development(DevelopmentRoles):
    """Saved follow-up records and their role changes."""

    def __init__(self, bot):
        self.bot = bot
        self._lock = asyncio.Lock()

    @property
    def events(self):
        return self.bot.workflow_events

    async def startup(self) -> None:
        await finish_on_cancel(self.events.call(initialize_state, WORKFLOW, dict))

    async def list(self) -> list[dict]:
        state = await self.events.call(load_state, WORKFLOW)
        return [dict(row) for row in (state or {}).values()]

    async def save(self, row: dict, *, expected_rev: int | None = None) -> None:
        clean = _clean(row)

        def write(connection):
            state = load_state(connection, WORKFLOW) or {}
            if expected_rev is not None:
                previous = state.get(clean["key"])
                if previous is None or previous["rev"] != expected_rev:
                    raise ValueError("This application has changed. Open it again.")
            state[clean["key"]] = clean
            save_state(connection, WORKFLOW, state)
        await finish_on_cancel(self.events.call(write))

    async def drop(self, key: str) -> None:
        def write(connection):
            state = load_state(connection, WORKFLOW) or {}
            if state.pop(str(key), None) is not None:
                save_state(connection, WORKFLOW, state)
        await finish_on_cancel(self.events.call(write))
