"""Missing-elder board generation and sticky maintenance."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Optional

import discord

from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.configuration.style import DEFAULT_THUMBNAIL_URL

from .config import MISSING_ELDER_STICKY_BURIAL_MESSAGES
from .config import MISSING_ELDER_STICKY_REPOST_COOLDOWN_SECONDS
from .state import update_state
from .views import MissingElderBoardView


LOGGER = logging.getLogger(__name__)


class ClanReportingElderMixin:
    """Missing-elder board refresh, rendering, and sticky repost logic."""

    _board_last_repost_at: dict[str, float]
    _board_messages_seen: dict[str, int]
    _board_repost_locks: dict[str, asyncio.Lock]

    async def _refresh_all_elder_lists(self) -> None:
        await self.account_links.wait_until_snapshot_ready()
        for clan_code in self._board_clan_codes():
            await self._update_missing_elder_message(clan_code)
            await asyncio.sleep(0.4)

    def _board_clan_codes(self) -> tuple[str, ...]:
        from elbow_helper.configuration.channels import CLAN_LEADERSHIP_CHANNELS

        return tuple(CLAN_LEADERSHIP_CHANNELS.keys())

    async def _update_missing_elder_message(self, clan_code: str) -> bool:
        channel = await self._get_leadership_channel(clan_code)
        if channel is None:
            return False

        async with self._get_board_repost_lock(clan_code):
            embed = await self._build_missing_elder_embed(clan_code)
            board_message = self._saved_board_message(channel, clan_code)
            if embed is None:
                return await self._remove_missing_elder_board(clan_code, board_message)

            view = MissingElderBoardView(self, clan_code)
            if board_message is not None:
                result = await self.bot.publishing.edit_message(board_message, embed=embed, view=view)
                if not isinstance(result.error, discord.NotFound):
                    return bool(result)
            return await self._post_missing_elder_board(channel, clan_code, embed, view) is not None

    def _get_board_repost_lock(self, clan_code: str) -> asyncio.Lock:
        lock = self._board_repost_locks.get(clan_code)
        if lock is None:
            lock = asyncio.Lock()
            self._board_repost_locks[clan_code] = lock
        return lock

    def _saved_board_message(
        self,
        channel: discord.TextChannel,
        clan_code: str,
    ) -> Optional[discord.PartialMessage]:
        message_id = self.state.get("missing_elder_messages", {}).get(clan_code)
        return channel.get_partial_message(int(message_id)) if message_id else None

    async def _post_missing_elder_board(
        self,
        channel: discord.TextChannel,
        clan_code: str,
        embed: discord.Embed,
        view: MissingElderBoardView,
    ) -> Optional[discord.Message]:
        new_message = await self._run_discord_http_operation(
            clan_code,
            "send missing-elder board",
            lambda: channel.send(embed=embed, view=view),
        )
        if new_message is None:
            return None
        await update_state(self.state, self._state_lock, {"missing_elder_messages": {clan_code: new_message.id}})
        self._board_messages_seen[clan_code] = 0
        return new_message

    async def _delete_missing_elder_message(
        self,
        clan_code: str,
        message: discord.PartialMessage,
        operation: str,
    ) -> bool:
        async def delete_message() -> bool:
            await message.delete()
            return True

        try:
            deleted = await self._run_discord_http_operation(clan_code, operation, delete_message)
        except discord.NotFound:
            return True
        except (discord.Forbidden, discord.HTTPException) as exc:
            LOGGER.warning("Failed to %s for %s: %s", operation, clan_code, exc)
            return False
        return bool(deleted)

    async def _remove_missing_elder_board(
        self,
        clan_code: str,
        message: Optional[discord.PartialMessage],
    ) -> bool:
        board_messages = self.state.get("missing_elder_messages", {})
        previous_id = board_messages.get(clan_code)
        if previous_id is not None:
            await update_state(self.state, self._state_lock, {"missing_elder_messages": {clan_code: None}})
        if message is not None and not await self._delete_missing_elder_message(
            clan_code,
            message,
            "delete empty missing-elder board",
        ):
            if previous_id is not None:
                await update_state(self.state, self._state_lock, {"missing_elder_messages": {clan_code: previous_id}})
            return False
        self._board_messages_seen.pop(clan_code, None)
        self._board_last_repost_at.pop(clan_code, None)
        return True

    async def _repost_missing_elder_message_from_activity(
        self,
        clan_code: str,
        trigger_message: discord.Message,
    ) -> bool:
        """Move the board to the bottom once enough messages have buried it."""
        board_message_id = self.state.get("missing_elder_messages", {}).get(clan_code)
        if not board_message_id or trigger_message.id == int(board_message_id):
            return False
        seen = self._board_messages_seen.get(clan_code)
        if seen is not None:
            self._board_messages_seen[clan_code] = seen + 1
            if seen + 1 < MISSING_ELDER_STICKY_BURIAL_MESSAGES:
                return False

        channel = await self._get_leadership_channel(clan_code)
        if channel is None:
            return False

        async with self._get_board_repost_lock(clan_code):
            board_message = self._saved_board_message(channel, clan_code)
            if board_message is None:
                return False
            last_repost_at = self._board_last_repost_at.get(clan_code)
            if (
                last_repost_at is not None
                and time.monotonic() - last_repost_at < MISSING_ELDER_STICKY_REPOST_COOLDOWN_SECONDS
            ):
                return False

            async def count_newer_messages() -> int:
                newer_count = 0
                async for _ in channel.history(
                    limit=MISSING_ELDER_STICKY_BURIAL_MESSAGES,
                    after=board_message,
                    oldest_first=False,
                ):
                    newer_count += 1
                return newer_count

            try:
                newer_count = await self._run_discord_http_operation(
                    clan_code,
                    "check missing-elder board burial",
                    count_newer_messages,
                )
            except (discord.Forbidden, discord.HTTPException):
                return False
            if newer_count is None:
                return False
            if newer_count < MISSING_ELDER_STICKY_BURIAL_MESSAGES:
                self._board_messages_seen[clan_code] = newer_count
                return False

            embed = await self._build_missing_elder_embed(clan_code)
            if embed is None:
                return await self._remove_missing_elder_board(clan_code, board_message)
            new_message = await self._post_missing_elder_board(
                channel,
                clan_code,
                embed,
                MissingElderBoardView(self, clan_code),
            )
            if new_message is None:
                return False
            self._board_last_repost_at[clan_code] = time.monotonic()
            await self._delete_missing_elder_message(clan_code, board_message, "delete old missing-elder board")
            return True

    async def _build_missing_elder_embed(self, clan_code: str) -> Optional[discord.Embed]:
        rows = (await asyncio.to_thread(self.account_links.get_missing_elder_rows, clan_code))
        if not rows:
            return None

        title_base = f"Missing Elder Rank — {clan_code}"
        title = f"{title_base} ({len(rows)})"

        embed = discord.Embed(
            title=title,
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)

        lines = [
            f"- <@{int(row['discord_user_id'])}> - {row['player_name']}"
            for row in rows
        ]
        embed.description = "\n".join(lines)
        return embed
