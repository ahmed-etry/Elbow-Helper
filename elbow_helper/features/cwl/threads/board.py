"""Remove retired CWL status posts from registered discussion threads."""

from __future__ import annotations

import logging
from typing import Any

import discord

from ..config import CWL_CLAN_NAMES


LOGGER = logging.getLogger(__name__)


class CwlThreadBoardMixin:
    async def retire_registered_cwl_thread_board(self, clan_code: str) -> None:
        clan_name = CWL_CLAN_NAMES[clan_code]
        thread_key = str(self.clan_configs[clan_name].get("thread_id"))
        thread_data = self.data["threads"].get(thread_key)
        if not thread_data or not (thread_data.get("sticky_message_id")
                                   or self._get_pending_stale_sticky_ids(thread_data)):
            return
        try:
            thread = await self._resolve_registered_thread(thread_key)
            # The monthly reset also removes old boards after opening the thread.
            if thread is not None and not thread.archived:
                await self._remove_thread_status_board(thread, thread_data)
        except discord.HTTPException:
            LOGGER.exception("Failed to remove retired CWL status posts for %s", clan_code)

    async def _remove_thread_status_board(
        self, thread: discord.Thread, thread_data: dict[str, Any],
    ) -> bool:
        async with self._get_sticky_lock(str(thread.id)):
            message_id = thread_data.pop("sticky_message_id", None)
            if message_id:
                pending = self._get_pending_stale_sticky_ids(thread_data)
                self._set_pending_stale_sticky_ids(thread_data, [message_id, *pending])
            changed = await self._cleanup_stale_sticky_messages(thread, thread_data)
            if message_id or changed:
                await self._save_thread_data()
            return not self._get_pending_stale_sticky_ids(thread_data)
