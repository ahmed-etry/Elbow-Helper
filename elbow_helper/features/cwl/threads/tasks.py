"""Open, recover, and archive monthly CWL helper rooms."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS, CLAN_NAMES
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.domain.cwl_season import SECOND
from elbow_helper.infrastructure.discord.thread_discovery import fetch_thread

from ..config import CWL_CLAN_TAGS, CWL_HQ_CHANNEL_ID, CWL_THREAD_ARCHIVE_AFTER_DAYS


LOGGER = logging.getLogger(__name__)


class CwlThreadTasksMixin:
    @commands.Cog.listener("on_cwl_started")
    @commands.Cog.listener("on_cwl_ended")
    @commands.Cog.listener("on_cwl_seasons_checked")
    async def _refresh_monthly_cwl_rooms(self, *_moment):
        if self._monthly_rooms_lock.locked():
            return
        async with self._monthly_rooms_lock:
            for season, state in sorted(self._season_state["seasons"].items()):
                if "started" not in state or "archive_threads" in state.get("completed", ()):
                    continue
                clans = self._season_groups.get(season, {})
                try:
                    opened = await self._open_season_threads(season, clans)
                    if opened and "ended" in state:
                        await self._deliver_season_action(season, "archive_threads", self._archive_season_threads,
                                                          season, clans)
                except (RuntimeError, discord.HTTPException):
                    LOGGER.exception("Could not check CWL helper rooms for %s", season)

    async def _monthly_room(self, thread_id):
        thread = self.bot.get_channel(int(thread_id))
        if not isinstance(thread, discord.Thread):
            thread = await self.bot.fetch_channel(int(thread_id))
        if not isinstance(thread, discord.Thread):
            raise RuntimeError(f"CWL room {thread_id} is not a thread")
        return thread

    async def _open_season_threads(self, season: str, clans: dict) -> bool:
        participants = [code for code, tag in CWL_CLAN_TAGS.items()
                        if tag in clans and clans[tag]["found_at"] is not None]
        if not participants:
            return False

        season_data = self._season_state["seasons"][season]
        if "helpers_at_start" not in season_data:
            if not await self._capture_room_helpers(season):
                return False

        month = datetime.strptime(season, "%Y-%m")
        started = datetime.fromtimestamp(season_data["started"] / SECOND, timezone.utc)
        missing = {}
        complete = True
        for code in participants:
            entry = self._monthly_thread_entry(code, season)
            try:
                if entry is not None:
                    thread_id, state = entry
                    if state.get("archived_at"):
                        continue
                    try:
                        thread = await self._monthly_room(thread_id)
                    except discord.NotFound:
                        if not await finish_on_cancel(self._save_thread_entry(thread_id, None)):
                            complete = False
                            continue
                    else:
                        if not await self._ensure_room_opener(code, season, month, thread, state):
                            complete = False
                        continue
                missing[code] = f"{code} CWL {month:%B %Y}"
            except discord.HTTPException:
                complete = False
                LOGGER.exception("Could not check CWL helper room for %s in %s", code, season)

        if not missing:
            return complete
        channel = await self._season_channel(CWL_HQ_CHANNEL_ID)
        if channel is None:
            return False
        found = await self._find_season_threads(channel, set(missing.values()), started)
        for code, name in missing.items():
            try:
                thread = found.get(name)
                if thread is None:
                    thread = await channel.create_thread(
                        name=name, type=discord.ChannelType.public_thread, auto_archive_duration=10080,
                    )
                entry = {"clan_name": CLAN_NAMES[code], "season": season,
                         "last_activity": thread.created_at.isoformat()}
                if not await finish_on_cancel(self._save_thread_entry(str(thread.id), entry)):
                    complete = False
                    continue
                if not await self._ensure_room_opener(code, season, month, thread, entry):
                    complete = False
            except discord.HTTPException:
                complete = False
                LOGGER.exception("Could not open CWL helper room for %s in %s", code, season)
        return complete

    async def _capture_room_helpers(self, season):
        latest = self._latest_helper_signup()
        holders = None
        if self._utc_now().strftime("%Y-%m") == season and (latest is None or latest <= season):
            if latest == season and not self._helper_state(season).get("roles_reset"):
                return False
            guild = self.bot.get_guild(GUILD_ID)
            if guild is None:
                LOGGER.warning("Could not resolve guild %s for CWL helper room openers", GUILD_ID)
                return False
            members = [member async for member in guild.fetch_members(limit=None)]
            if guild.member_count is not None and len(members) < guild.member_count:
                return False
            holders = {code: sorted(member.id for member in members if member.get_role(role_id))
                       for code, role_id in CLAN_CWL_HELPER_ROLE_IDS.items()}

        def remember(seasons):
            entry = seasons[season]
            if "helpers_at_start" in entry:
                return False
            picks = entry.get("helper_picks", {})
            if holders is None or any(key > season and "signup_opened" in later for key, later in seasons.items()):
                by_clan = {code: [] for code in CLAN_CWL_HELPER_ROLE_IDS}
                for member_id, assignments in picks.get("members", {}).items():
                    for code in assignments.keys() & by_clan.keys():
                        by_clan[code].append(int(member_id))
            else:
                by_clan = holders
            late = picks.get("late_helpers", {})
            entry["helpers_at_start"] = {
                code: sorted(member_id for member_id in ids if member_id not in late.get(code, ()))
                for code, ids in by_clan.items()
            }
            return True

        await self._edit_season_state(remember)
        return True

    async def _ensure_room_opener(self, code, season, month, thread, entry):
        needs_opener = not entry.get("opener_message_id")
        ended = "ended" in self._season_state["seasons"][season]
        if thread.archived and (needs_opener or not ended):
            thread = await self._keep_season_thread_open(str(thread.id))
            if thread is None or thread.archived:
                return False
        if not needs_opener:
            return True
        role_id = CLAN_CWL_HELPER_ROLE_IDS[code]
        prefix = f"<@&{role_id}> {month:%B} CWL is on. Helping this month:"
        return await self._post_season_thread_opener(thread, entry, prefix, season, code)

    async def _find_season_threads(self, channel, names, started):
        # A thread can be created on Discord before its ID is saved locally.
        found = {
            thread.name: thread for thread in await channel.guild.active_threads()
            if thread.parent_id == channel.id and thread.owner_id == self.bot.user.id
            and not thread.is_private() and thread.name in names and thread.created_at >= started
        }
        if names <= found.keys():
            return found
        async for thread in channel.archived_threads(limit=None):
            if thread.archive_timestamp is not None and thread.archive_timestamp < started:
                break
            if thread.name in names and thread.owner_id == self.bot.user.id and thread.created_at >= started:
                found.setdefault(thread.name, thread)
                if names <= found.keys():
                    break
        return found

    async def _post_season_thread_opener(self, thread, entry, prefix, season, code):
        async for message in thread.history(limit=None, oldest_first=True):
            if message.author.id == self.bot.user.id and message.content.startswith(prefix):
                break
        else:
            async with self._helper_picks_lock:
                await self._edit_season_state(lambda _: False)
                helpers = self._season_state["seasons"][season]["helpers_at_start"]
                late = self._helper_state(season).get("late_helpers", {}).get(code, ())
                mentions = " ".join(f"<@{member_id}>" for member_id in helpers.get(code, ()) if member_id not in late)
                latest = self._latest_helper_signup()
                message = await thread.send(
                    f"{prefix} {mentions}".rstrip(),
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, roles=not late and (latest is None or latest <= season), users=True,
                    ),
                )
        return await finish_on_cancel(self._save_thread_entry(
            str(thread.id), {**entry, "opener_message_id": message.id},
        ))

    async def _keep_season_thread_open(self, thread_id: str) -> discord.Thread | None:
        thread = await fetch_thread(self.bot, int(thread_id))
        if thread is not None and thread.archived and not thread.locked:
            result = await self.bot.publishing.edit_channel(
                thread, archived=False, reason="Open registered CWL discussion thread for the season",
            )
            return result.value if result else None
        return thread

    async def _archive_season_threads(self, season: str, clans: dict) -> bool:
        cutoff = self._utc_now() - timedelta(days=CWL_THREAD_ARCHIVE_AFTER_DAYS)
        complete = True
        for code, tag in CWL_CLAN_TAGS.items():
            registration = self._monthly_thread_entry(code, season)
            if registration is None:
                continue
            thread_id, entry = registration
            if entry.get("archived_at"):
                continue
            finals = list(clans.get(tag, {}).get("final_wars", {}).values())
            if len(finals) != 1 or finals[0][1] != "warEnded":
                complete = False
                continue
            ended = datetime.fromtimestamp(finals[0][0] / SECOND, timezone.utc)
            if ended > cutoff:
                await self._keep_season_thread_open(thread_id)
                complete = False
                continue

            if self._room_has_pending_missed(code, season, int(thread_id)):
                complete = False
                continue
            try:
                thread = await self._monthly_room(thread_id)
                if not thread.archived and not await self.bot.publishing.edit_channel(
                    thread, archived=True, reason="CWL ended",
                ):
                    complete = False
                    continue
            except discord.NotFound:
                await finish_on_cancel(self._save_thread_entry(thread_id, None))
                complete = False
                continue
            if not await finish_on_cancel(self._save_thread_entry(
                thread_id, {**entry, "archived_at": self._utc_now_iso()},
            )):
                complete = False
        return complete
