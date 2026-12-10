"""CWL management package."""

from __future__ import annotations

from elbow_helper.core.lifecycle import ElbowHelperBot
from .bonus.draft_views import BonusDraftView
from .config import BONUS_THREADS
from .config import CWL_CLAN_CODES
from .config import DASHBOARD_THREADS
from .cog import CwlManagement
from .queries import CwlQueries
from .views import CwlBoardView
from .views import CwlPrepRefreshView
from .views import CwlTransferHubView

__all__ = ["CwlQueries", "setup"]


async def setup(bot: ElbowHelperBot) -> None:
    clan_health = bot.get_cog("ClanHealth")
    clan_health_repository = getattr(clan_health, "directory", None)
    if clan_health_repository is None:
        raise RuntimeError(
            "CWL management requires Clan Health history"
        )
    account_links = bot.get_cog("AccountLinks")
    if account_links is None:
        raise RuntimeError(
            "CWL management requires Account Links"
        )
    rosters = bot.get_cog("Rosters")
    if rosters is None:
        raise RuntimeError(
            "CWL management requires Rosters"
        )
    cwl_reads = getattr(bot, "cwl_reads", None)
    if cwl_reads is None:
        raise RuntimeError(
            "CWL management requires the family record's league reads"
        )
    profiles = getattr(bot.family_collectors, "profiles", None)
    if profiles is None:
        raise RuntimeError(
            "CWL management requires the collectors' profiles"
        )
    cog = CwlManagement(
        bot,
        profiles,
        bot.google_publisher,
        bot.workbook_writer,
        clan_health_repository,
        account_links,
        rosters.queries,
        rosters.automation,
        cwl_reads,
    )
    await bot.add_cog(cog)
    for clan_code in BONUS_THREADS:
        bot.add_view(BonusDraftView(cog, clan_code))
    bot.add_view(CwlTransferHubView(cog, placements_released=False))
    for clan_code in CWL_CLAN_CODES:
        bot.add_view(CwlBoardView(cog, clan_code, preparation=True, stats=True))

    for clan_code in DASHBOARD_THREADS:
        bot.add_view(CwlPrepRefreshView(cog, clan_code))
