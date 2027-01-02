"""CWL season moments from the signup roster and family war collection."""

import asyncio
from datetime import datetime, timedelta, timezone
import logging

from discord.ext import commands

from elbow_helper.configuration.clans import CLAN_TAGS
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.data.events import finish_on_cancel, initialize_state, load_state, now_us, save_state
from elbow_helper.domain.cwl import league_month_from_signup
from elbow_helper.domain.cwl_season import SECOND, record_season_moments, season_start
from elbow_helper.features.rosters.config import CWL_SIGNUP_ROSTER_ID

from ..config import CWL_CLAN_TAGS
from ..helpers import wait_for_boot_complete


LOGGER = logging.getLogger(__name__)
WORKFLOW = "cwl_season"


class CwlSeasonMixin:
    async def _load_season_clock(self):
        self._season_state_lock = asyncio.Lock()
        self._season_groups = {}
        self._season_absences = {}
        self._season_check_requested = asyncio.Event()
        started_at = datetime.now(timezone.utc)
        if await self.bot.workflow_events.call(load_state, WORKFLOW) is None:
            since = started_at.strftime("%Y-%m")
            groups, _ = await self.cwl_groups.reads.season_clock(CWL_CLAN_TAGS.values(), since=since)
            if since in groups and season_start(groups[since]) <= int(started_at.timestamp() * SECOND):
                since = (started_at.replace(day=1) + timedelta(days=31)).strftime("%Y-%m")
            await self.bot.workflow_events.call(
                initialize_state, WORKFLOW, lambda: {"since": since, "seasons": {}},
            )
        non_cwl_tags = set(CLAN_TAGS.values()) - set(CWL_CLAN_TAGS.values())

        def drop_non_cwl_clans(seasons):
            changed = False
            for season in seasons.values():
                tags = season.get("family_tags", ())
                if "ended" not in season and non_cwl_tags.intersection(tags):
                    season["family_tags"] = [tag for tag in tags if tag not in non_cwl_tags]
                    changed = True
            return changed

        await self._edit_season_state(drop_non_cwl_clans)

    @commands.Cog.listener("on_family_wars_collected")
    async def _wake_season_clock_from_wars(self):
        self._season_check_requested.set()

    @commands.Cog.listener("on_roster_cycle_opened")
    async def _wake_season_clock_from_roster(self, roster):
        if roster.id == CWL_SIGNUP_ROSTER_ID:
            self._season_check_requested.set()

    async def _run_season_clock(self):
        await wait_for_boot_complete(self.bot)
        while True:
            self._season_check_requested.clear()
            try:
                await self._check_season_clock()
            except Exception:
                LOGGER.exception("CWL season check failed")
            try:
                await asyncio.wait_for(self._season_check_requested.wait(), timeout=60)
            except TimeoutError:
                pass

    async def _signup_moments(self, since):
        opened = {}
        before_id = None
        while True:
            page = await self.roster_queries.cycles(
                GUILD_ID, CWL_SIGNUP_ROSTER_ID, before_id=before_id, limit=25,
            )
            if page is None:
                return opened
            for cycle in page.cycles:
                # Only scheduled cycles dispatch roster_cycle_opened.
                if cycle.cycle_key.startswith("manual-"):
                    continue
                key = league_month_from_signup(cycle.opened_ts)
                if key >= since:
                    at = cycle.opened_ts * SECOND
                    opened[key] = min(at, opened.get(key, at))
            before_id = page.next_before_id
            if before_id is None:
                return opened

    async def _edit_season_state(self, edit, publish=None):
        def write(connection):
            state = load_state(connection, WORKFLOW)
            result = edit(state["seasons"])
            if result:
                save_state(connection, WORKFLOW, state)
            return state, result

        async def apply():
            self._season_state, result = await self.bot.workflow_events.call(write)
            if publish is not None:
                publish(result)
            return result

        async with self._season_state_lock:
            return await finish_on_cancel(apply())

    async def _check_season_clock(self):
        since = self._season_state["since"]
        opened = await self._signup_moments(since)
        family_tags = tuple(CWL_CLAN_TAGS.values())
        known_tags = set(family_tags)
        for season in self._season_state["seasons"].values():
            if "ended" not in season:
                known_tags.update(season.get("family_tags", ()))
        groups, absences = await self.cwl_groups.reads.season_clock(sorted(known_tags), since=since)

        self._season_groups = groups
        self._season_absences = absences

        def publish(events):
            for event, key, at in events:
                self.bot.dispatch(event, key, datetime.fromtimestamp(at / SECOND, timezone.utc))

        await self._edit_season_state(
            lambda seasons: record_season_moments(seasons, opened, groups, absences, family_tags, now_us()),
            publish,
        )
        self.bot.dispatch("cwl_seasons_checked")

    async def _deliver_season_action(self, key, name, action, *args):
        if name in self._season_state["seasons"][key].get("completed", ()):
            return
        try:
            complete = await action(*args)
        except Exception:
            LOGGER.exception("CWL season %s action %s failed", key, name)
            return
        if complete:
            def mark(seasons):
                seasons[key].setdefault("completed", []).append(name)
                return True
            await self._edit_season_state(mark)
