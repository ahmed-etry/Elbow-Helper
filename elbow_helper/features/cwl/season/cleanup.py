"""Discord cleanup driven by the saved CWL end moment."""

from datetime import datetime, timedelta, timezone
import logging

import discord
from discord.ext import commands

from elbow_helper.configuration.channels import CLAN_TRANSFERS, CWL_FULL_ROSTERS_THREAD, CWL_SIGNUP
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.domain.cwl_season import SECOND
from elbow_helper.features.rosters.config import CWL_CLAN_ROSTER_IDS, CWL_SIGNUP_ROSTER_ID


LOGGER = logging.getLogger(__name__)


class CwlSeasonCleanupMixin:
    @commands.Cog.listener("on_cwl_ended")
    @commands.Cog.listener("on_cwl_seasons_checked")
    async def _finish_cwl_season_cleanup(self, *_moment):
        if self._season_cleanup_lock.locked():
            return
        async with self._season_cleanup_lock:
            seasons = self._season_state["seasons"]
            for key, season in sorted(seasons.items()):
                if "ended" not in season:
                    continue
                newer_signup = (entry["signup_opened"] for later, entry in seasons.items()
                                if later > key and "signup_opened" in entry)
                cutoff = min(season["cleanup_before"], min(newer_signup, default=season["cleanup_before"]))
                before = datetime.fromtimestamp(cutoff / SECOND, timezone.utc)
                await self._deliver_season_action(key, "signup_channel", self._clear_season_signup_channel, before)
                await self._deliver_season_action(key, "transfer_channel", self._clear_season_transfer_channel, key, before)

    async def _season_channel(self, channel_id):
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID:
            LOGGER.warning("CWL cleanup could not resolve text channel %s", channel_id)
            return None
        return channel

    async def _clear_season_signup_channel(self, before):
        posts = await self.roster_queries.posts(CWL_SIGNUP_ROSTER_ID)
        message_id = next((post.message_id for post in reversed(posts) if post.channel_id == CWL_SIGNUP), None)
        if message_id is None:
            LOGGER.warning("CWL cleanup skipped channel %s because no signup post is saved", CWL_SIGNUP)
            return True
        channel = await self._season_channel(CWL_SIGNUP)
        return channel is not None and await self._clear_season_messages(channel, message_id, before)

    async def _clear_season_transfer_channel(self, season, before):
        async with self._transfer_hub_lock:
            channel = await self._season_channel(CLAN_TRANSFERS)
            if channel is None:
                return False
            archived = await self._archive_season_roster_threads(channel, season, before)
            message_id = self.transfer_state.get("hub_message_id")
            if not isinstance(message_id, int) or message_id <= 0:
                LOGGER.warning("CWL cleanup skipped messages in channel %s because no transfer hub is saved", channel.id)
                return archived
            # Keep roster starter messages until their threads have been identified and archived.
            return archived and await self._clear_season_messages(channel, message_id, before)

    async def _archive_season_roster_threads(self, channel, season, before):
        threads = [thread for thread in await channel.guild.active_threads()
                   if thread.parent_id == channel.id and thread.owner_id == self.bot.user.id
                   and thread.id != CWL_FULL_ROSTERS_THREAD and thread.created_at < before]
        if not threads:
            return True
        entry = self._season_state["seasons"][season]
        opened_at = datetime.fromtimestamp(entry.get("signup_opened", entry["started"]) / SECOND, timezone.utc)
        clan_roster_ids = CWL_CLAN_ROSTER_IDS.values()
        posts = [post for post in await self.roster_queries.posts() if post.roster_id in clan_roster_ids]
        roster_threads = {post.channel_id for post in posts}
        roster_threads.update(post.message_id for post in posts if post.channel_id == channel.id)
        complete = True
        for thread in threads:
            if thread.id not in roster_threads or thread.created_at < opened_at:
                continue
            result = await self.bot.publishing.edit_channel(thread, archived=True, reason="CWL ended")
            if not result:
                LOGGER.warning("Could not archive CWL roster thread %s", thread.id)
                complete = False
        return complete

    @staticmethod
    async def _clear_season_messages(channel, keep_id, before):
        try:
            await channel.fetch_message(keep_id)
        except discord.NotFound:
            LOGGER.warning("CWL cleanup skipped channel %s because saved post %s is missing", channel.id, keep_id)
            return True

        complete = True

        async def delete_one(message):
            nonlocal complete
            try:
                await message.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException:
                complete = False
                LOGGER.exception("CWL cleanup could not delete message %s from channel %s", message.id, channel.id)

        async def delete_batch(messages):
            if len(messages) > 1:
                try:
                    await channel.delete_messages(messages, reason="CWL ended")
                    return
                except discord.HTTPException:
                    LOGGER.warning("CWL bulk cleanup failed in channel %s, deleting messages individually", channel.id)
            for message in messages:
                await delete_one(message)

        batch = []
        async for message in channel.history(limit=None, before=before):
            if message.id == keep_id:
                continue
            if message.created_at <= datetime.now(timezone.utc) - timedelta(days=14):
                await delete_batch(batch)
                batch.clear()
                await delete_one(message)
            else:
                batch.append(message)
                if len(batch) == 100:
                    await delete_batch(batch)
                    batch.clear()
        await delete_batch(batch)
        return complete
