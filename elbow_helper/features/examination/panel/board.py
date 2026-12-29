"""Publish the examiner availability board and render private roster pages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

import discord

from elbow_helper.configuration.channels import EXAMINATION_AVAILABILITY_CHANNEL
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.domain.timezones import format_timezone_display
from elbow_helper.infrastructure.discord.pagination import format_page_footer

from ..config import ROSTER_PAGE_SIZE
from .matching import ExaminerMatchingMixin
from .profiles import ExaminerProfilesMixin

BOARD_AUTHOR = "Brown Elbow Clan Family"
BOARD_TITLE = "Examiner Availability"
BOARD_HINT = "Press **My Profile** to set your Town Halls and hours."
FIELD_LIMIT = 1024


def format_town_halls(levels: Iterable[int]) -> str:
    """Show Town Hall levels as ranges, such as `TH11-14, TH16`."""
    values = sorted({int(level) for level in levels})
    parts: List[str] = []
    index = 0
    while index < len(values):
        end = index
        while end + 1 < len(values) and values[end + 1] == values[end] + 1:
            end += 1
        if end - index >= 1:
            parts.append(f"TH{values[index]}-{values[end]}")
        else:
            parts.append(f"TH{values[index]}")
        index = end + 1
    return ", ".join(parts)


def roster_page_count(entries: List[Dict[str, Any]]) -> int:
    return (len(entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE


class ExaminationPanelMixin(ExaminerProfilesMixin, ExaminerMatchingMixin):
    async def refresh_availability_board(self) -> None:
        """Bring the board up to date; a request made mid-refresh is folded into the running one."""
        self._board_dirty = True
        if self._board_lock.locked():
            return
        async with self._board_lock:
            while self._board_dirty:
                self._board_dirty = False
                try:
                    await self._publish_board()
                except (discord.Forbidden, discord.HTTPException):
                    self.logger.exception("Examiner availability board update failed")

    async def _board_channel(self) -> Optional[discord.TextChannel]:
        channel = self.bot.get_channel(EXAMINATION_AVAILABILITY_CHANNEL)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(EXAMINATION_AVAILABILITY_CHANNEL)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                self.logger.warning("Examiner availability channel unavailable: channel_id=%s",
                                    EXAMINATION_AVAILABILITY_CHANNEL)
                return None
        return channel if isinstance(channel, discord.TextChannel) else None

    async def _find_board_message(self, channel: discord.TextChannel) -> Optional[discord.Message]:
        """The board already in the channel, or None when there is none. Other failures raise."""
        message_id = self.state.get("board_message_id")
        if message_id:
            try:
                return await channel.fetch_message(message_id)
            except discord.NotFound:
                pass
        # Adopt a board whose saved id was lost, so a second one is never posted.
        async for message in channel.history(limit=50):
            if (message.author.id == self.bot.user.id
                    and any(embed.title == BOARD_TITLE and embed.author.name == BOARD_AUTHOR
                            for embed in message.embeds)):
                self.state["board_message_id"] = message.id
                self._save()
                return message
        return None

    def _board_lines(self, guild: discord.Guild) -> Tuple[List[str], List[str]]:
        roster = self._get_examiner_roster()
        active: List[str] = []
        away: List[str] = []
        for member in sorted(self._collect_examiners(guild), key=lambda item: item.display_name.lower()):
            profile = roster.get(str(member.id)) or {}
            levels = format_town_halls(profile.get("th_levels") or []) or "No Town Halls"
            line = f"{member.mention} `{levels}`"
            target = away if self._normalize_examiner_status(profile.get("status")) == "Away" else active
            target.append(line)
        return active, away

    @staticmethod
    def _add_board_field(embed: discord.Embed, name: str, lines: List[str], empty: str) -> None:
        chunks: List[str] = []
        current = ""
        for line in lines or [empty]:
            if current and len(current) + len(line) + 1 > FIELD_LIMIT:
                chunks.append(current)
                current = ""
            current = f"{current}\n{line}" if current else line
        chunks.append(current)
        for index, chunk in enumerate(chunks):
            embed.add_field(name=name if index == 0 else "​", value=chunk, inline=False)

    async def _publish_board(self) -> None:
        channel = await self._board_channel()
        if channel is None:
            return
        active, away = self._board_lines(channel.guild)
        embed = discord.Embed(title=BOARD_TITLE, description=BOARD_HINT,
                              color=discord.Color(DEFAULT_EMBED_COLOR_HEX))
        embed.set_author(name=BOARD_AUTHOR, icon_url=DEFAULT_THUMBNAIL_URL)
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        self._add_board_field(embed, "🟢 Active", active, "No active examiners.")
        if away:
            self._add_board_field(embed, "💤 Away", away, "")
        message = await self._find_board_message(channel)
        if message is not None:
            result = await self.bot.publishing.edit_message(message, embed=embed, view=self.panel_view)
            if result or not isinstance(result.error, discord.NotFound):
                return
        message = await channel.send(embed=embed, view=self.panel_view)
        self.state["board_message_id"] = message.id
        self._save()

    def _build_roster_page(self, entries: List[Dict[str, Any]], index: int) -> discord.Embed:
        # Build a paginated roster page with multiple examiners.
        if not entries:
            embed = discord.Embed(
                title="Examiner Roster",
                description="No examiner profiles yet.",
                color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
                timestamp=datetime.now(timezone.utc),
            )
            embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
            return embed
        total_pages = roster_page_count(entries)
        safe_index = max(0, min(index, total_pages - 1))
        start = safe_index * ROSTER_PAGE_SIZE
        page_entries = entries[start : start + ROSTER_PAGE_SIZE]
        embed = discord.Embed(
            title="Examiner Roster",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        for entry in page_entries:
            # Every saved window is shown, not only the first.
            availability_text = entry.get("availability") or "Not set"
            if len(availability_text) > 600:
                availability_text = f"{availability_text[:597]}..."
            embed.add_field(
                name=entry["name"],
                value=(
                    f"Town Halls: {entry['ths']} • "
                    f"Timezone: {format_timezone_display(str(entry['timezone']))} • "
                    f"Status: {entry['status']}\n"
                    f"Availability: {availability_text}"
                ),
                inline=False,
            )
        embed.set_footer(text=format_page_footer(safe_index + 1, total_pages))
        return embed
