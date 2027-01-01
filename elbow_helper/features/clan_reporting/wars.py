"""Monthly war-summary workflow for clan leadership rooms."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timezone
from typing import Optional

import aiohttp
import discord
from discord.ext import tasks

from elbow_helper.configuration.clans import CLAN_NAMES, CLAN_TAGS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX

from .charts import build_war_summary_chart
from .config import CLANS
from .record_wars import monthly_results
from .state import update_state

LOGGER = logging.getLogger(__name__)


class ClanReportingWarMixin:
    """War summary scheduling, counting, and posting."""

    @tasks.loop(minutes=30)
    async def _monthly_summary_loop(self):
        await self.bot.wait_until_ready()
        now = datetime.now(timezone.utc)
        month_key, month_start, month_end = self._previous_month_bounds(now)
        target_time = datetime(now.year, now.month, 1, 8, 0, tzinfo=timezone.utc)
        if now < target_time:
            return
        completed = await self._post_monthly_war_summaries(month_start, month_end)
        if completed and self.state.get("last_summary_month") != month_key:
            await update_state(self.state, self._state_lock, {"last_summary_month": month_key})

    async def _post_monthly_war_summaries(
        self, month_start: datetime, month_end: datetime
    ) -> bool:
        month_key = month_start.strftime("%Y-%m")
        for clan_code in CLANS:
            if self.state.get("last_summary_month_by_clan", {}).get(clan_code) == month_key:
                continue
            try:
                await self._post_war_summary_for_clan(clan_code, month_start, month_end)
            except discord.HTTPException as exc:
                LOGGER.warning("Failed to post monthly war summary for %s: %s", clan_code, exc)
            await asyncio.sleep(0.5)
        return all(self.state.get("last_summary_month_by_clan", {}).get(clan_code) == month_key for clan_code in CLANS)

    async def _post_war_summary_for_clan(
        self, clan_code: str, month_start: datetime, month_end: datetime
    ) -> bool:
        channel = await self._get_leadership_channel(clan_code)
        if not channel:
            return False

        clan_tag = CLAN_TAGS.get(clan_code)
        if not clan_tag:
            return False

        status, (wins, losses, ties) = await self._month_war_counts(clan_tag, month_start)
        if status == "waiting":
            return False
        log_available = status == "available"
        summaries = self.state.get("war_summaries", {})
        summary_months = self.state.get("war_summary_month_by_clan", {})
        month_key = month_start.strftime("%Y-%m")
        if not log_available and summaries.get(clan_code) and summary_months.get(clan_code) == month_key:
            return False
        total = wins + losses + ties
        month_label = month_start.strftime("%B %Y")

        chart_file = None
        embed: Optional[discord.Embed] = None

        def _new_summary_embed() -> discord.Embed:
            return discord.Embed(
                title=f"War Summary - {month_label}",
                color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
                timestamp=datetime.now(timezone.utc),
            )

        clan_label = CLAN_NAMES.get(clan_code, clan_code)
        if not log_available:
            embed = _new_summary_embed()
            embed.description = "The war log isn't available."
        elif total == 0:
            embed = _new_summary_embed()
            embed.description = "No wars recorded for this month."
        else:
            badge = await self._war_summary_badge(clan_tag)
            try:
                chart_file = await asyncio.to_thread(
                    build_war_summary_chart, clan_label, month_label, wins, losses, ties,
                    art=self.bot.paths.data_root / "appearance" / "cwl", badge=badge,
                )
            except OSError:
                LOGGER.exception("Could not render monthly war summary for %s", clan_code)
                return False

        old_message_id = summaries.get(clan_code)
        if chart_file:
            new_message = await channel.send(file=chart_file)
        elif embed is not None:
            new_message = await channel.send(embed=embed)
        else:
            LOGGER.warning("Nothing to post for %s monthly summary", clan_code)
            return False

        updates = {"war_summaries": {clan_code: new_message.id},
                   "war_summary_month_by_clan": {clan_code: month_key}}
        if log_available:
            updates["last_summary_month_by_clan"] = {clan_code: month_key}
        await update_state(self.state, self._state_lock, updates)
        if old_message_id:
            old_message = await self._fetch_message(channel, old_message_id)
            if old_message:
                try:
                    await old_message.delete()
                except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                    LOGGER.debug("Failed to delete previous summary for %s: %s", clan_code, exc)
        return log_available

    async def _war_summary_badge(self, clan_tag: str) -> bytes | None:
        """A missing badge shouldn't hold up the month's results."""
        try:
            appearances = await self.bot.cwl_reads.clan_appearances((clan_tag,))
            _, url = appearances[clan_tag]
            if url:
                async with asyncio.timeout(5):
                    return await self.bot.http.get_from_cdn(url)
        except (sqlite3.Error, OSError, discord.HTTPException, aiohttp.ClientError) as exc:
            LOGGER.warning("Could not load the war summary badge for %s: %s", clan_tag, exc)
        return None

    async def _month_war_counts(
        self, clan_tag: str, month_start: datetime
    ) -> tuple[str, tuple[int, int, int]]:
        """Regular wars that ended in the calendar month.

        The status is "available", "unavailable" (no log to count; the notice
        stays pending) or "waiting" (nothing to post yet, try again later).
        """
        if self.war_reads is None:
            LOGGER.warning("Monthly war summary for %s waits: the family record's war reads are unavailable", clan_tag)
            return "waiting", (0, 0, 0)
        try:
            recorded = await monthly_results(self.war_reads, clan_tag, month_start.strftime("%Y-%m"))
        except (sqlite3.Error, OSError, RuntimeError):
            LOGGER.exception("Failed to read the recorded war log for %s", clan_tag)
            return "waiting", (0, 0, 0)
        if recorded["status"] != "available":
            return "unavailable", (0, 0, 0)
        if recorded["unknown_result"]:
            return "waiting", (0, 0, 0)
        if not recorded["coverage"]["read_after_month"]:
            # A log read before the month ended may lack its last wars.
            LOGGER.info("Monthly war summary for %s waits for a war log read after the month", clan_tag)
            return "waiting", (0, 0, 0)
        return "available", (recorded["wins"], recorded["losses"], recorded["ties"])
