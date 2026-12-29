from __future__ import annotations

import asyncio
import weakref

import discord
from discord.ext import commands

from elbow_helper.configuration.channels import SUPPORT_TICKET_CATEGORY

from .ai import SupportWelcomeService
from .applications import ApplicationsMixin
from .applications.records import Development
from .commands import SupportCommandMixin
from .config import TICKET_TOOL_ID
from .intake import PanelIntakeMixin
from .queries import SupportTicketQueries
from .routing import RoutingMixin
from .state import TicketState
from .views import SupportTicketCloseView, SupportTicketConfirmView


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

    async def cog_load(self):
        await self.ticket_state.startup()
        await self.development.startup()
        self._scan_task = asyncio.create_task(self.scan_existing_tickets())
        self._dev_task = asyncio.create_task(self.dev_run())

    def cog_unload(self):
        self.ticket_state.events.unregister_member_deletion("support")
        for task in (self._scan_task, self._dev_task):
            if task is not None and not task.done():
                task.cancel()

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
