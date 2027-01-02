"""Open, recover, and archive monthly CWL helper rooms."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands

from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS, CLAN_NAMES
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.domain.cwl_season import SECOND, absence_cutoff, helper_threads_open_at, scheduled_start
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
                if "archive_threads" in state.get("completed", ()):
                    continue
                if "started" not in state and (
                    season != self._latest_helper_signup() or self._utc_now() < helper_threads_open_at(season)
                ):
                    continue
                clans = self._season_groups.get(season, {})
                try:
                    absent = self._season_absences.get(season, {})
                    skipped = {tag for tag in CWL_CLAN_TAGS.values() if tag not in clans
                               and absent.get(tag, 0) >= absence_cutoff(season)}
                    opened = await self._open_season_threads(season, clans, skipped)
                    if opened and ("ended" in state or len(skipped) == len(CWL_CLAN_TAGS)):
                        await self._deliver_season_action(season, "archive_threads", self._archive_season_threads,
                                                          season, clans, skipped)
                except (RuntimeError, discord.HTTPException):
                    LOGGER.exception("Could not check CWL helper rooms for %s", season)

    async def _monthly_room(self, thread_id):
        thread = self.bot.get_channel(int(thread_id))
        if not isinstance(thread, discord.Thread):
            thread = await self.bot.fetch_channel(int(thread_id))
        if not isinstance(thread, discord.Thread):
            raise RuntimeError(f"CWL room {thread_id} is not a thread")
        return thread

    async def _open_season_threads(self, season: str, clans: dict, skipped: set) -> bool:
        season_data = self._season_state["seasons"][season]
        current = season == self._latest_helper_signup()
        if current and not self._helper_state(season).get("roles_reset"):
            return False
        if "started" in season_data and "helpers_at_start" not in season_data:
            if not await self._capture_room_helpers(season):
                return False

        # Resolve membership and transferred accounts once for all nine rooms.
        picks = self._helper_state(season)
        if picks.get("pending"):
            return False
        if "members" in picks:
            guild = self.bot.get_guild(GUILD_ID)
            if guild is None:
                return False
            visible = await self._current_helper_picks(guild, season)
            helpers = {code: list(map(int, ids)) for code, ids in visible["pick_order"].items()}
        else:
            helpers = self._season_state["seasons"][season].get("helpers_at_start", {})

        month = scheduled_start(season)
        opening = helper_threads_open_at(season)
        preparing = current and self._utc_now().timestamp() * SECOND < absence_cutoff(season)
        missing = {}
        complete = True
        for code, tag in CWL_CLAN_TAGS.items():
            entry = self._monthly_thread_entry(code, season)
            if tag in skipped or (not preparing and not entry and clans.get(tag, {}).get("found_at") is None):
                continue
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
                        if not await self._ensure_room_opener(code, season, thread, state, picks, helpers):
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
        found = await self._find_season_threads(channel, set(missing.values()), opening)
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
                if not await self._ensure_room_opener(code, season, thread, entry, picks, helpers):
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

    async def _clear_room_notice(self, thread, needs_opener):
        if thread.parent_id != CWL_HQ_CHANNEL_ID or thread.owner_id != self.bot.user.id:
            return False
        channel = await self._season_channel(CWL_HQ_CHANNEL_ID)
        if channel is None:
            return False
        # The creation notice in HQ shares the thread's ID.
        try:
            notice = await channel.fetch_message(thread.id)
            if notice.type == discord.MessageType.thread_created and notice.author.id == self.bot.user.id:
                await notice.delete()
        except discord.NotFound:
            # A new room can be visible before its notice.
            return not needs_opener
        except discord.HTTPException:
            LOGGER.exception("Could not clear CWL room notice for %s", thread.id)
            return False
        return True

    async def _ensure_room_opener(self, code, season, thread, entry, picks, helpers):
        needs_opener = not entry.get("opener_message_id")
        ended = "ended" in self._season_state["seasons"][season]
        if thread.archived and (needs_opener or not ended):
            thread = await self._keep_season_thread_open(str(thread.id))
            if thread is None or thread.archived:
                return False
        cleared = not entry.get("notice_cleared") and await self._clear_room_notice(thread, needs_opener)
        if cleared:
            entry = {**entry, "notice_cleared": True}
        ids = helpers.get(code, [])
        if not needs_opener and entry.get("helper_ids") == ids:
            if cleared:
                return await finish_on_cancel(self._save_thread_entry(str(thread.id), entry))
            return True
        async with self._helper_picks_lock:
            # A move while the rooms were opening will trigger a fresh check.
            current = self._helper_state(season)
            if current.get("pending") or current.get("members") != picks.get("members"):
                return False
            return await self._sync_room_helpers(thread, entry, season, code, ids)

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

    async def _sync_room_helpers(self, thread, entry, season, code, helpers):
        month = scheduled_start(season)
        role = f"<@&{CLAN_CWL_HELPER_ROLE_IDS[code]}>"
        content = (
            f"{role} welcome to your {month:%B} CWL discussion room! <:giga:1207390487284027502>\n\n"
            f"Keep everything related to running {code} this CWL in here, from the first roster discussions "
            "to the final bonus decisions.\n\n"
            "You'll also find lineup changes, missed attacks and your bonus draft posted here automatically.\n\n"
            f"Let's keep <#{CWL_HQ_CHANNEL_ID}> for discussions involving multiple clans or the whole family."
        )
        if helpers:
            content += "\n\n**Helping this month**\n" + " ".join(f"<@{uid}>" for uid in helpers)

        active = "ended" not in self._season_state["seasons"][season] and self._latest_helper_signup() in (None, season)
        message = None
        if entry.get("opener_message_id"):
            message = thread.get_partial_message(entry["opener_message_id"])
        else:
            # Recover a send that reached Discord before the thread record was saved.
            async for candidate in thread.history(limit=None, oldest_first=True):
                if candidate.author.id == self.bot.user.id and candidate.content.startswith(role + " "):
                    message = candidate
                    break

        previous = entry.get("helper_ids")
        if message is not None:
            try:
                if previous is None:
                    if isinstance(message, discord.PartialMessage):
                        message = await message.fetch()
                    previous = message.raw_mentions
                await message.edit(content=content, allowed_mentions=discord.AllowedMentions.none())
            except discord.NotFound:
                message = None
        if message is None:
            message = await thread.send(
                content, allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=active and previous is None,
                ), nonce=f"room-{thread.id}",
            )

        updated = {**entry, "opener_message_id": message.id, "helper_ids": helpers}
        if active and previous is not None:
            added = [uid for uid in helpers if uid not in previous]
            if added:
                names = " ".join(f"<@{uid}>" for uid in added)
                verb = "is" if len(added) == 1 else "are"
                notice = await thread.send(
                    f"{names} {verb} now helping {code}.",
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
                    nonce=f"join-{entry.get('last_join_id', message.id)}",
                )
                updated["last_join_id"] = notice.id
        return await finish_on_cancel(self._save_thread_entry(str(thread.id), updated))

    async def _keep_season_thread_open(self, thread_id: str) -> discord.Thread | None:
        thread = await fetch_thread(self.bot, int(thread_id))
        if thread is not None and thread.archived and not thread.locked:
            result = await self.bot.publishing.edit_channel(
                thread, archived=False, reason="Open registered CWL discussion thread for the season",
            )
            return result.value if result else None
        return thread

    async def _archive_season_threads(self, season: str, clans: dict, skipped: set) -> bool:
        cutoff = self._utc_now() - timedelta(days=CWL_THREAD_ARCHIVE_AFTER_DAYS)
        complete = True
        for code, tag in CWL_CLAN_TAGS.items():
            registration = self._monthly_thread_entry(code, season)
            if registration is None:
                continue
            thread_id, entry = registration
            if entry.get("archived_at"):
                continue
            if tag not in skipped:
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
