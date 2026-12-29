"""Roster services, Discord listeners and scheduler."""

from __future__ import annotations

import asyncio
from datetime import datetime
from datetime import timezone as dt_timezone
import logging

import discord
from discord.ext import commands
from discord.ext import tasks

from elbow_helper.configuration.roles import HIBERNATING_ROLE_ID
from elbow_helper.core.background import start_resilient_loop
from elbow_helper.data.collectors import ProfileDemand
from elbow_helper.data.reads import RankedReads
from elbow_helper.infrastructure.exports import GoogleSheetsPublisher
from elbow_helper.infrastructure.exports import LocalExportStore
from elbow_helper.infrastructure.exports import WorkbookWriter

from .commands import RosterCommandsMixin
from .config import SCHEDULER_INTERVAL_SECONDS
from .controls import RosterControlsMixin
from .management import RosterManagementMixin
from .publishing import RosterPublishingMixin
from .repository import RosterRepository
from .scheduling import RosterSchedulingMixin
from .services.accounts import RosterAccountDirectory
from .services.automation import RosterAutomationService
from .services.membership import RosterMembershipService
from .services.ordering import RosterOrder
from .services.posts import RosterPostService
from .services.profiles import RosterProfileService
from .services.publishing import RosterSheetPublisher
from .services.queries import RosterQueries
from .services.roles import RosterRoleSynchronizer
from .services.search import RosterSearchCache
from .services.service import RosterService
from .signups import RosterSignupsMixin


LOGGER = logging.getLogger(__name__)


class Rosters(
    RosterCommandsMixin,
    RosterManagementMixin,
    RosterSchedulingMixin,
    RosterPublishingMixin,
    RosterSignupsMixin,
    RosterControlsMixin,
    commands.Cog,
):
    """Account-level Discord rosters backed by AccountLinks."""

    def __init__(
        self,
        bot: commands.Bot,
        player_profiles: ProfileDemand,
        google_publisher: GoogleSheetsPublisher,
        workbook_writer: WorkbookWriter,
        local_exports: LocalExportStore,
        repository: RosterRepository,
        account_directory: RosterAccountDirectory,
        role_synchronizer: RosterRoleSynchronizer,
        ranked_reads: RankedReads,
    ):
        self.bot = bot
        self._order = RosterOrder(ranked_reads)
        self._repository = repository
        self._account_directory = account_directory
        self._roles = role_synchronizer
        self._locks: dict[int, asyncio.Lock] = {}
        self._refresh_times: dict[int, float] = {}
        self._membership_reconciled = False
        self._roster_search = RosterSearchCache(self._repository)
        self.queries = RosterQueries(self._repository)
        self.profiles = RosterProfileService(
            self._repository,
            player_profiles,
        )
        self.posts = RosterPostService(
            self.bot,
            self._repository,
            player_profiles,
            account_directory,
            self,
            order=self._order,
        )
        self.publisher = RosterSheetPublisher(
            self.bot,
            self._repository,
            self.profiles,
            google_publisher,
            workbook_writer,
            local_exports,
        )
        self.automation = RosterAutomationService(
            self.bot,
            self._repository,
            self._roles,
            self._lock,
            self.posts.refresh,
        )
        self.service = RosterService(
            self._repository,
            self._roster_search,
            self._roles,
            self.posts,
            self.automation,
        )
        self.membership = RosterMembershipService(
            self._repository,
            account_directory,
            player_profiles,
            self._roles,
            self._lock,
            self.posts.refresh,
        )
        start_resilient_loop(self.scheduler_loop)

    async def cog_load(self) -> None:
        await self._get_roster_search().warm()
        await self.posts.restore_persistent_views()

    def cog_unload(self) -> None:
        self.scheduler_loop.cancel()
        search = getattr(self, "_roster_search", None)
        if search is not None:
            search.close()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        await self.posts.refresh_posts_after_emoji_load()
        if not self._membership_reconciled:
            await self._reconcile_membership()

    @commands.Cog.listener()
    async def on_disconnect(self) -> None:
        self._membership_reconciled = False

    @commands.Cog.listener()
    async def on_guild_available(self, guild: discord.Guild) -> None:
        if self.bot.is_ready() and not self._membership_reconciled:
            await self._reconcile_membership()

    async def _reconcile_membership(self) -> None:
        reconciled = True
        for guild in self.bot.guilds:
            if guild.unavailable:
                reconciled = False
                continue
            if guild.chunked:
                members = guild.members
            else:
                try:
                    members = await guild.chunk(cache=True)
                except (discord.ClientException, asyncio.TimeoutError):
                    LOGGER.warning(
                        "Could not reconcile roster membership guild=%s",
                        guild.id,
                    )
                    reconciled = False
                    continue
            eligible_member_ids = {
                member.id
                for member in members
                if not any(
                    role.id == HIBERNATING_ROLE_ID for role in member.roles
                )
            }
            await self.membership.reconcile_eligible_members(
                guild.id,
                eligible_member_ids,
            )
        self._membership_reconciled = reconciled

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self.posts.remove_deleted_message(payload.message_id)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(
        self,
        payload: discord.RawBulkMessageDeleteEvent,
    ) -> None:
        await self.posts.remove_deleted_messages(payload.message_ids)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self.posts.remove_deleted_channel(channel.id)

    @commands.Cog.listener()
    async def on_thread_delete(self, thread: discord.Thread) -> None:
        await self.posts.remove_deleted_channel(thread.id)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        await self.membership.remove_ineligible_member(member.guild.id, member.id)

    @commands.Cog.listener()
    async def on_member_update(
        self,
        before: discord.Member,
        after: discord.Member,
    ) -> None:
        was_hibernating = any(
            role.id == HIBERNATING_ROLE_ID for role in before.roles
        )
        is_hibernating = any(
            role.id == HIBERNATING_ROLE_ID for role in after.roles
        )
        if not was_hibernating and is_hibernating:
            await self.membership.remove_ineligible_member(after.guild.id, after.id)

    def _lock(self, roster_id: int) -> asyncio.Lock:
        return self._locks.setdefault(roster_id, asyncio.Lock())

    def _get_roster_search(self) -> RosterSearchCache:
        search = getattr(self, "_roster_search", None)
        if search is None:
            search = RosterSearchCache(self._repository)
            self._roster_search = search
        return search

    @tasks.loop(seconds=SCHEDULER_INTERVAL_SECONDS)
    async def scheduler_loop(self) -> None:
        await self.automation.run_due(datetime.now(dt_timezone.utc))

    @scheduler_loop.before_loop
    async def before_scheduler_loop(self) -> None:
        await self.bot.wait_until_ready()
        await self.posts.prune_stale()
