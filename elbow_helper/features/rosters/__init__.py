"""Native Discord roster extension."""

from __future__ import annotations

import asyncio

from elbow_helper.core.lifecycle import ElbowHelperBot

from .services.accounts import RosterAccountDirectory
from .repository import RosterRepository
from .cog import Rosters
from .services.roles import RosterRoleSynchronizer


async def setup(bot: ElbowHelperBot) -> None:
    account_links = bot.get_cog("AccountLinks")
    if account_links is None:
        raise RuntimeError("Rosters requires the AccountLinks cog")
    war_manager = bot.get_cog("WarManager")
    if war_manager is None:
        raise RuntimeError("Rosters requires the WarManager cog")

    profiles = getattr(bot.family_collectors, "profiles", None)
    if profiles is None:
        raise RuntimeError("Rosters requires the collectors' profiles")

    repository = await asyncio.to_thread(RosterRepository)
    cog = Rosters(
        bot,
        profiles,
        bot.google_publisher,
        bot.workbook_writer,
        bot.local_exports,
        repository,
        RosterAccountDirectory(account_links),
        RosterRoleSynchronizer(
            bot,
            repository,
            war_manager.war_lineup_needs_role,
        ),
        bot.ranked_reads,
    )
    war_manager.set_roster_role_claim(cog.queries.role_has_signup)
    await bot.add_cog(cog)
