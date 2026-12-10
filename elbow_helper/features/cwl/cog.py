"""Main CWL management cog shell."""

from __future__ import annotations

import asyncio
import copy
import logging
from typing import Any
from typing import Dict
from typing import Optional
from typing import TYPE_CHECKING

import discord
from discord.ext import commands
from elbow_helper.core.background import start_resilient_loop
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.war_emojis import WarEmojiProvider
from elbow_helper.domain.cwl import is_cwl_window
from elbow_helper.data.collectors import ProfileDemand
from elbow_helper.infrastructure.exports import GoogleSheetsPublisher
from elbow_helper.infrastructure.exports import WorkbookWriter
from elbow_helper.configuration.roles import CWL_HELPERS
from elbow_helper.configuration.roles import LEAD_PLUS

from .announcements import CwlAnnouncementMixin
from .bonus import CwlBonusDashboardMixin
from .bonus import CwlBonusMixin
from .bonus import BonusAnalysisService
from .bonus import BonusConfigRepository
from .bonus import BonusDashboardStore
from .bonus import BonusReportService
from .bonus import BonusWorkbookWriter
from .config import CLAN_NAME_TO_TAG
from .config import THREAD_CLAN_CONFIGS
from .config import THREAD_STATE_FILE
from .queries import CwlQueries
from .record import CwlGroups
from .record import CwlHistory
from .dashboard import CwlDashboardMixin
from .helper_picks.posts import CwlHelperPicksMixin
from .stats.ranking_art import RankingArt
from .roster import CwlRosterAnalysisMixin
from .roster import CwlRosterExportMixin
from .roster import CwlRosterMixin
from .router import CwlRouterMixin
from .season.clock import CwlSeasonMixin
from .season.cleanup import CwlSeasonCleanupMixin
from .threads import CwlThreadMixin
from .transfer_hub import CwlTransferHubMixin
from .transfers import CwlTransferMixin
from .war_board import CwlWarBoardMixin

if TYPE_CHECKING:
    from elbow_helper.data.reads import CwlReads
    from elbow_helper.features.achievements.rewards import AchievementRewardService
    from elbow_helper.features.clan_health.record import HealthRecord
    from elbow_helper.features.rosters.services.accounts import AccountLinkSource
    from elbow_helper.features.rosters.services.automation import RosterAutomationService
    from elbow_helper.features.rosters.services.queries import RosterQueries


class CwlManagement(
    CwlThreadMixin,
    CwlAnnouncementMixin,
    CwlTransferHubMixin,
    CwlTransferMixin,
    CwlDashboardMixin,
    CwlBonusDashboardMixin,
    CwlBonusMixin,
    CwlRosterAnalysisMixin,
    CwlRosterExportMixin,
    CwlRosterMixin,
    CwlWarBoardMixin,
    CwlRouterMixin,
    CwlHelperPicksMixin,
    CwlSeasonMixin,
    CwlSeasonCleanupMixin,
    commands.Cog,
):
    """Unified CWL management domain."""

    def __init__(
        self,
        bot: commands.Bot,
        profiles: ProfileDemand,
        google_publisher: GoogleSheetsPublisher,
        workbook_writer: WorkbookWriter,
        achievement_rewards: AchievementRewardService,
        # Clan health's account directory, from the family record.
        clan_health_repository: HealthRecord,
        account_links: AccountLinkSource,
        roster_queries: RosterQueries,
        roster_automation: RosterAutomationService,
        cwl_reads: CwlReads,
    ):
        self.bot = bot
        # Player and clan profiles come from the collectors, never from Clash directly.
        self.profiles = profiles
        self.google_publisher = google_publisher
        self.workbook_writer = workbook_writer
        self.achievement_rewards = achievement_rewards
        self.clan_health_repository = clan_health_repository
        self.account_links = account_links
        self.roster_queries = roster_queries
        self.roster_automation = roster_automation
        self.logger = logging.getLogger(__name__)

        self.data_file = THREAD_STATE_FILE
        self.clan_configs = copy.deepcopy(THREAD_CLAN_CONFIGS)
        self.clan_tags = dict(CLAN_NAME_TO_TAG)
        self.lead_role_ids = set(LEAD_PLUS)
        self.helper_role_ids = set(CWL_HELPERS)

        self.init_thread_feature(load=False)
        self._sent_keys = set()
        self.dashboard_state = {}
        self.bonus_config = BonusConfigRepository()
        self.cwl_exports = bot.local_exports
        # League history and groups come from the family record; the collectors keep them.
        self.cwl_history = CwlHistory(cwl_reads, clan_health_repository)
        self.cwl_groups = CwlGroups(cwl_reads)
        self.bonus_analysis = BonusAnalysisService(
            profiles,
            self.cwl_history,
            self.cwl_groups,
        )
        self.queries = CwlQueries(
            self.cwl_history,
            lambda: self.data.get("threads", {}),
            bonus_analysis=self.bonus_analysis,
            bonus_config=self.bonus_config,
        )
        self.bonus_workbook_writer = BonusWorkbookWriter()
        self.bonus_reports = BonusReportService(
            self.bonus_analysis,
            self.bonus_config,
            self.bonus_workbook_writer,
            google_publisher,
            self.cwl_exports,
        )
        self.bonus_dashboard_store = BonusDashboardStore(load=False)
        self._season_cleanup_lock = asyncio.Lock()
        self.transfer_state = {}
        self._transfer_reminder_lock = asyncio.Lock()
        self._transfer_hub_lock = asyncio.Lock()
        self._hero_sum_cache: Dict[str, Dict[str, Any]] = {}
        self._first_war_check = asyncio.Event()
        self._manual_dashboard_refresh_locks: Dict[str, asyncio.Lock] = {}
        self._manual_dashboard_refresh_last_ts: Dict[str, float] = {}
        self._dashboard_refresh_warning_state: Dict[str, Dict[str, Any]] = {}

        self.state = {}
        self.cwl_board_registry = self.state.setdefault("cwl_board_messages", {})
        self._cwl_board_locks: Dict[str, asyncio.Lock] = {}
        self.cwl_war_emojis = WarEmojiProvider(bot)
        self.cwl_cc_emojis = get_application_emoji_provider(bot)
        self.cwl_ranking_art = RankingArt(bot.paths.data_root, bot.http.get_from_cdn)
        self._helper_view = None
        self._poll_task: Optional[asyncio.Task] = None
        self._transfer_hub_task: Optional[asyncio.Task] = None
        self._season_task: Optional[asyncio.Task] = None

    def _load_storage(self):
        self.load_data()
        self._sent_keys = set(self._load_sent_keys())
        self.dashboard_state = self._load_dashboard_state()
        self.bonus_dashboard_store.state = self.bonus_dashboard_store._load()
        self.transfer_state = self._load_transfer_state()
        if getattr(self, "_transfer_state_needs_save", False):
            self._save_transfer_state()
            self._transfer_state_needs_save = False
        self.bonus_config.load()
        self.state = self._load_state()
        self.cwl_board_registry = self.state.setdefault("cwl_board_messages", {})

    async def cog_load(self):
        await asyncio.to_thread(self._load_storage)
        self.start_thread_tasks()
        await self._load_season_clock()
        self._init_helper_picks()
        self._season_task = asyncio.create_task(self._run_season_clock())
        start_resilient_loop(self.reminder_loop)
        start_resilient_loop(self.dashboard_loop)
        self._transfer_hub_task = asyncio.create_task(
            self._bootstrap_transfer_hub()
        )

    def cog_unload(self) -> None:
        self.stop_thread_tasks()
        if self._helper_view is not None:
            self._helper_view.stop()
        self.reminder_loop.cancel()
        self.dashboard_loop.cancel()
        if self._transfer_hub_task and not self._transfer_hub_task.done():
            self._transfer_hub_task.cancel()
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
        if self._season_task and not self._season_task.done():
            self._season_task.cancel()

    def _has_any_role(self, interaction: discord.Interaction, role_ids: set[int]) -> bool:
        return any(role.id in role_ids for role in getattr(interaction.user, 'roles', []))

    def _is_cwl_window(self) -> bool:
        return is_cwl_window()
