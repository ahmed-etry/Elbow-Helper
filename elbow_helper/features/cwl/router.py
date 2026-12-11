"""Poll saved CWL groups and route board, rotation and alert updates."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from copy import deepcopy

import discord
from discord.ext import commands

from elbow_helper.data.events import finish_on_cancel
from elbow_helper.infrastructure.persistence.documents import read_document, write_document_async

from .config import CWL_CLAN_TAGS, ROUTER_STATE_FILE
from .helpers import wait_for_boot_complete
from .record import group_checked, league_wars
from .threads.missed_attacks import CwlMissedAttacksMixin
from .threads.rotations import CwlRotationsMixin


LOGGER = logging.getLogger(__name__)
_RETIRED_FIELDS = ("rosters", "roster_names", "last_war_tag", "name_cache")


class CwlRouterMixin(CwlMissedAttacksMixin, CwlRotationsMixin):
    def _load_state(self) -> dict:
        try:
            if ROUTER_STATE_FILE.exists():
                data = read_document(ROUTER_STATE_FILE, exclude_fields=_RETIRED_FIELDS)
                if not isinstance(data, dict):
                    raise TypeError("router state root must be an object")
                for key in (
                    "missed_posted",
                    "missed_pending",
                    "rotation_messages",
                    "cwl_board_pending",
                ):
                    if not isinstance(data.get(key), dict):
                        data[key] = {}
                try:
                    data["last_poll_ts"] = int(data.get("last_poll_ts", int(time.time())))
                except (TypeError, ValueError):
                    data["last_poll_ts"] = int(time.time())
                raw_board_messages = data.get("cwl_board_messages")
                board_messages: dict[str, dict[str, int | str]] = {}
                if isinstance(raw_board_messages, dict):
                    for clan_code, entry in raw_board_messages.items():
                        if not isinstance(clan_code, str) or not isinstance(entry, dict):
                            continue
                        channel_id = entry.get("channel")
                        message_id = entry.get("message")
                        if isinstance(channel_id, int) and isinstance(message_id, int):
                            board_messages[clan_code] = {
                                "channel": channel_id,
                                "message": message_id,
                            }
                            war_tag = entry.get("preparation_war_tag")
                            if isinstance(war_tag, str) and war_tag:
                                board_messages[clan_code]["preparation_war_tag"] = war_tag
                            ranking_key = entry.get("ranking_key")
                            if isinstance(ranking_key, str) and ranking_key:
                                board_messages[clan_code]["ranking_key"] = ranking_key
                            season_id = entry.get("season_id")
                            if type(season_id) is int and season_id > 0:
                                board_messages[clan_code]["season_id"] = season_id
                data["cwl_board_messages"] = board_messages
                return data
        except (OSError, json.JSONDecodeError, TypeError) as e:
            LOGGER.warning("Failed loading router state: %s", e)
        # missed_posted: tracks which war tags already logged missed attacks via API
        return {
            "missed_posted": {},
            "missed_pending": {},
            "last_poll_ts": int(time.time()),
            "rotation_messages": {},
            "cwl_board_messages": {},
            "cwl_board_pending": {},
        }


    async def _save_state(self):
        try:
            async with self._router_state_save_lock:
                await finish_on_cancel(write_document_async(
                    ROUTER_STATE_FILE, deepcopy(self.state), preserve_fields=_RETIRED_FIELDS, indent=2,
                ))
        except (OSError, TypeError) as e:
            LOGGER.warning("Failed saving router state: %s", e)
            raise


    async def _get_league_wars(self, clan_key: str) -> list[dict] | None:
        """Return all CWL wars for this clan (preparation/inWar/warEnded), as the family record holds them."""
        group = await self.cwl_groups.group(clan_key)
        if group is None:
            return None
        wars = league_wars(group)
        if not wars:
            if group["state"] == "notInWar" and group["signal"]["last_outcome"] == "not_in_war":
                return []
            return [] if group_checked(group) and not group["coverage"].get("missing_wars") else None
        return wars

    async def _poll_rosters(self):
        # Background loop: read the family record's league wars and act on roster/missed data.
        await wait_for_boot_complete(self.bot)
        while True:
            try:
                await self._poll_once()
            except (asyncio.TimeoutError, discord.HTTPException, RuntimeError) as e:
                LOGGER.exception("roster poll error: %s", e)
            except Exception as e:
                LOGGER.exception("unexpected roster poll error: %s", e)
            await asyncio.sleep(60)

    async def _poll_once(self):
        now = self._utc_now()
        await self._sync_missed_attacks(now)
        for clan, tag in CWL_CLAN_TAGS.items():
            try:
                board_wars = await self.cwl_groups.board_wars(clan)
                if board_wars is not None:
                    await self._sync_cwl_channel(clan, board_wars)
                wars = await self._get_league_wars(clan)
                if not wars:
                    continue
                season = wars[0]["_season"]
                registration = self._monthly_thread_entry(clan, season)
                if (registration is not None and registration[1].get("opener_message_id")
                        and not registration[1].get("archived_at")):
                    await self._sync_rotation(clan, tag, season, int(registration[0]), wars)
            except (OSError, RuntimeError, discord.HTTPException):
                LOGGER.exception("Could not sync CWL updates for %s", clan)

    @commands.Cog.listener()
    async def on_ready(self):
        # Start polling once the bot is ready
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_rosters())
