from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import weakref

import discord
from discord.ext import commands, tasks

from elbow_helper.configuration.channels import SUPPORT_TICKET_CATEGORY
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.core.background import start_resilient_loop
from elbow_helper.infrastructure.discord.transcripts import transcript_available

from .ai import SupportWelcomeService
from .applications import ApplicationsMixin
from .applications.records import Development
from .commands import SupportCommandMixin
from .config import TICKET_CATEGORIES, TICKET_TOOL_ID
from .intake import PanelIntakeMixin
from .queries import SupportTicketQueries
from .routing import RoutingMixin
from .state import TicketState
from .views import SupportTicketCloseView, SupportTicketConfirmView

LOGGER = logging.getLogger(__name__)


class SupportActions(commands.Cog, SupportCommandMixin, RoutingMixin, ApplicationsMixin, PanelIntakeMixin):
    """Support ticket open/close flow and ticket rename automation."""

    def __init__(
        self,
        bot: commands.Bot,
        welcome_messages: SupportWelcomeService,
    ):
        self.bot = bot
        self.welcome_messages = welcome_messages
        self.ticket_state = TicketState(bot.workflow_events)
        self.development = Development(bot)
        self.queries = SupportTicketQueries()
        self._scan_task = None
        self._dev_task = None
        self._dev_lock = asyncio.Lock()
        self._intake_locks = weakref.WeakValueDictionary()
        self._order_warnings: set[str] = set()

    async def cog_load(self):
        await self.ticket_state.startup()
        await self.development.startup()
        self._scan_task = asyncio.create_task(self.scan_existing_tickets())
        self._dev_task = asyncio.create_task(self.dev_run())
        start_resilient_loop(self.delete_closed_tickets)
        start_resilient_loop(self.organize_support_tickets)

    def cog_unload(self):
        self.organize_support_tickets.cancel()
        self.delete_closed_tickets.cancel()
        self.ticket_state.events.unregister_member_deletion("support")
        for task in (self._scan_task, self._dev_task):
            if task is not None and not task.done():
                task.cancel()

    @tasks.loop(minutes=1)
    async def delete_closed_tickets(self):
        for channel_id, saved in self.ticket_state.due_deletions(int(time.time())):
            try:
                async with self.ticket_state.channel_lock(channel_id):
                    await self._delete_if_closed(channel_id, saved)
            except (discord.HTTPException, OSError, sqlite3.Error):
                LOGGER.exception("Could not check or delete closed ticket %s", channel_id)

    @delete_closed_tickets.before_loop
    async def before_delete_closed_tickets(self):
        await self.bot.wait_until_ready()

    async def _delete_if_closed(self, channel_id, saved):
        # A reopen or a second close may have won the lock since the deadline check.
        info = self.ticket_state.registration(channel_id)
        if (not info or info.get("_status") != "closed" or info.get("_closing")
                or info.get("_transcript") != saved):
            return
        try:
            channel = await self.bot.fetch_channel(channel_id)
        except discord.NotFound:
            await self.ticket_state.channel_deleted(channel_id)
            return

        if (not isinstance(channel, discord.TextChannel) or channel.guild.id != GUILD_ID
                or channel.category_id != TICKET_CATEGORIES[info["source"]]
                or channel.overwrites_for(discord.Object(info["owner"])).send_messages is True):
            LOGGER.warning("Ticket %s moved or was unlocked. Cancelled automatic deletion.", channel_id)
            await self.ticket_state.cancel_deletion(channel_id)
            return

        # A successful upload yesterday does not guarantee a transcript still exists.
        log = channel.guild.get_channel(saved["channel"])
        if log is None:
            LOGGER.warning("Transcript channel unavailable for ticket %s", channel_id)
            return
        if not await transcript_available(log, saved["message"], self.bot.user.id):
            LOGGER.warning("Missing transcript for ticket %s. Cancelled automatic deletion.", channel_id)
            await self.ticket_state.cancel_deletion(channel_id)
            return
        try:
            await self.ticket_state.delete_channel(channel, actor_id=None, via="schedule")
        except discord.NotFound:
            await self.ticket_state.channel_deleted(channel_id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if self.ticket_state.registration(channel.id) is not None:
            await self.ticket_state.channel_deleted(channel.id)
        await self.dev_channel_gone(channel.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        await self.dev_member_gone(member.id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if (
            message.author.id == TICKET_TOOL_ID
            and isinstance(message.channel, discord.TextChannel)
            and message.channel.category_id == SUPPORT_TICKET_CATEGORY
        ):
            await self.start_ticket_guidance(message)

    def build_confirm_view(self) -> SupportTicketConfirmView:
        return SupportTicketConfirmView(self)

    def build_close_view(self) -> SupportTicketCloseView:
        return SupportTicketCloseView(self)
