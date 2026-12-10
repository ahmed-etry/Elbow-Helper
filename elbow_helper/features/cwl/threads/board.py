"""Remove retired status posts from old CWL threads."""

import logging

import discord
from discord.ext import commands

from elbow_helper.data.events import finish_on_cancel


LOGGER = logging.getLogger(__name__)


def _retired_post_ids(entry):
    stale = entry.get("stale_sticky_message_ids")
    ids = [entry.get("sticky_message_id"), *(stale if isinstance(stale, list) else ())]
    return {int(message_id) for message_id in ids if str(message_id).isdigit() and int(message_id) > 0}


class CwlThreadBoardMixin:
    @commands.Cog.listener("on_cwl_seasons_checked")
    async def _retire_old_cwl_posts(self):
        old = [(key, entry) for key, entry in self.data["threads"].items() if not entry.get("season")]
        if not old:
            self.bot.remove_listener(self._retire_old_cwl_posts, "on_cwl_seasons_checked")
            return
        if self._old_cwl_posts_lock.locked():
            return
        async with self._old_cwl_posts_lock:
            for key, entry in old:
                try:
                    if await self._delete_retired_posts(key, entry):
                        await finish_on_cancel(self._save_thread_entry(key, None))
                except discord.HTTPException:
                    LOGGER.exception("Could not clear retired CWL posts in thread %s", key)

    async def _delete_retired_posts(self, key, entry):
        pending = _retired_post_ids(entry)
        restore_archive = entry.get("restore_archive", False)
        if not pending and not restore_archive:
            return True
        try:
            thread = await self.bot.fetch_channel(int(key))
        except discord.NotFound:
            return True
        if not isinstance(thread, discord.Thread):
            return True
        try:
            await self._delete_retired_messages(thread, pending)
        except discord.HTTPException as error:
            if error.code != 50083:
                raise
            if not restore_archive and not await finish_on_cancel(self._save_thread_entry(
                key, {**entry, "restore_archive": True},
            )):
                return False
            restore_archive = True
            opened = await self.bot.publishing.edit_channel(thread, archived=False)
            if not opened:
                return isinstance(opened.error, discord.NotFound)
            thread = opened.value
            await self._delete_retired_messages(thread, pending)
        if restore_archive and not thread.archived:
            archived = await self.bot.publishing.edit_channel(thread, archived=True)
            return bool(archived) or isinstance(archived.error, discord.NotFound)
        return True

    @staticmethod
    async def _delete_retired_messages(thread, pending):
        for message_id in sorted(pending):
            try:
                await thread.get_partial_message(message_id).delete()
            except discord.NotFound:
                continue
