"""Clan transfer slash commands, persistent buttons, and checks."""

from __future__ import annotations

import asyncio
import logging

from discord.ext import commands, tasks

from elbow_helper.core.background import start_resilient_loop
from elbow_helper.features.rosters.ui.emojis import TownHallEmojiProvider
from .commands import ClanTransfersCommandMixin
from .config import DESTINATIONS
from .queries import ClanTransferQueries
from .state import TransferState
from .views import WaitingView
from .workflow import TransferWorkflow


class ClanTransfers(TransferWorkflow, ClanTransfersCommandMixin, commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.logger = logging.getLogger(__name__)
        self.state_store = TransferState(bot.workflow_events)
        self.queries = ClanTransferQueries(lambda: self.state, clock=self._now)
        self.lock = asyncio.Lock()
        self.townhall_emojis = TownHallEmojiProvider(bot)
        self._last_wait_animation = None

    @property
    def state(self):
        return self.state_store.state

    async def cog_load(self):
        await self.state_store.startup(self._now())
        self.state_store.events.register_member_deletion("transfers", self.refresh_after_deletion)
        start_resilient_loop(self.waiting_loop)

    def cog_unload(self):
        self.state_store.events.unregister_member_deletion("transfers")
        self.waiting_loop.cancel()

    @tasks.loop(seconds=30)
    async def waiting_loop(self):
        await self.check_waiting()

    @waiting_loop.before_loop
    async def before_waiting_loop(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(ClanTransfers(bot))
    for code in DESTINATIONS:
        bot.add_view(WaitingView(code))
