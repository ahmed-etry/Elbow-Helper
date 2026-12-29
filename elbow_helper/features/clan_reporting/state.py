"""State persistence for clan data message tracking."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import logging
from typing import Any

from elbow_helper.data.events import finish_on_cancel
from elbow_helper.infrastructure.persistence.documents import read_document as read_json
from elbow_helper.infrastructure.persistence.documents import write_document as write_json_atomic
from .config import CLANS, STATE_FILE


LOGGER = logging.getLogger(__name__)

ClanReportingState = dict[str, Any]


def load_state() -> ClanReportingState:
    """Load message IDs; a missing-elder ID of None means intentionally absent."""
    try:
        data = read_json(STATE_FILE)
    except FileNotFoundError:
        data = {}
    except (json.JSONDecodeError, OSError) as exc:
        LOGGER.warning("Failed to load state from %s: %s", STATE_FILE, exc)
        data = {}

    data.setdefault("missing_elder_messages", {})
    data.setdefault("war_summaries", {})
    data.setdefault("last_summary_month", None)
    # Legacy state only recorded a completed month for the whole clan set.
    data.setdefault("last_summary_month_by_clan", {
        clan_code: data["last_summary_month"]
        for clan_code in CLANS if data["last_summary_month"]
    })
    return data


def save_state(state: ClanReportingState) -> None:
    """Persist state so restarts keep tracked message IDs."""
    try:
        write_json_atomic(STATE_FILE, state, indent=2)
    except (OSError, TypeError) as exc:
        LOGGER.error("Failed to save state to %s: %s", STATE_FILE, exc)
        raise


async def update_state(state: ClanReportingState, lock: asyncio.Lock, updates: dict[str, Any]) -> None:
    """Publish each change in memory only after its serialized write succeeds."""
    async with lock:
        updated = deepcopy(state)
        for key, value in updates.items():
            if isinstance(value, dict):
                updated.setdefault(key, {}).update(value)
            else:
                updated[key] = value

        async def publish():
            await asyncio.to_thread(save_state, updated)
            state.clear()
            state.update(updated)

        await finish_on_cancel(publish())
