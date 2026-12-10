"""Persistent CWL war boards."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
import logging
from typing import Any

import discord

from elbow_helper.configuration.channels import CLAN_CWL_INFO_CHANNELS
from elbow_helper.domain.numbers import non_negative_int
from elbow_helper.domain.wars import attacks_per_member, normalize_war_state
from elbow_helper.infrastructure.discord.embeds import stable_embed_payload
from elbow_helper.infrastructure.discord.war_boards import build_war_board_embed, coc_time_to_datetime
from elbow_helper.infrastructure.discord.war_emojis import WarEmojiSet

from .config import CWL_CLAN_TAGS
from .views import CC_EMOJI_NAMES, CC_STATUS_OPTIONS, CwlBoardCcView, cc_status_line


LOGGER = logging.getLogger(__name__)


def _war_round(war: dict[str, Any]) -> int:
    return non_negative_int(war.get("_round"))


def _war_state(war: dict[str, Any]) -> str:
    return normalize_war_state(war.get("_state") or war.get("state"))


def cwl_board_snapshot_is_complete(wars: list[dict[str, Any]]) -> bool:
    """Reject partial snapshots that would temporarily drop an overlapping day."""
    total_rounds = max(
        (
            non_negative_int(war.get("_total_rounds"))
            for war in wars
            if war.get("_total_rounds") is not None
        ),
        default=0,
    )
    if total_rounds <= 0:
        return True

    battle_rounds = {
        _war_round(war)
        for war in wars
        if normalize_war_state(war.get("_state") or war.get("state")) == "inwar"
    }
    preparation_rounds = {
        _war_round(war)
        for war in wars
        if normalize_war_state(war.get("_state") or war.get("state"))
        == "preparation"
    }
    if battle_rounds:
        battle_round = max(battle_rounds)
        if battle_round < total_rounds and battle_round + 1 not in preparation_rounds:
            return False
    if preparation_rounds:
        preparation_round = min(preparation_rounds)
        ended_rounds = {_war_round(war) for war in wars
                        if normalize_war_state(war.get("_state") or war.get("state")) == "warended"}
        if (preparation_round > 1 and preparation_round - 1 not in battle_rounds
                and preparation_round - 1 not in ended_rounds):
            return False
    if not battle_rounds and not preparation_rounds:
        ended_rounds = {
            _war_round(war)
            for war in wars
            if normalize_war_state(war.get("_state") or war.get("state"))
            == "warended"
        }
        if ended_rounds and max(ended_rounds) < total_rounds:
            return False
    return True


def select_cwl_board_wars(wars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Select battle and upcoming preparation, or the latest final result."""
    battle_wars = [
        war
        for war in wars
        if normalize_war_state(war.get("_state") or war.get("state")) == "inwar"
    ]
    preparation_wars = [
        war
        for war in wars
        if normalize_war_state(war.get("_state") or war.get("state"))
        == "preparation"
    ]

    selected: list[dict[str, Any]] = []
    if battle_wars:
        selected.append(max(battle_wars, key=_war_round))
    if preparation_wars:
        selected.append(min(preparation_wars, key=_war_round))
    if selected:
        return selected

    ended_wars = [
        war
        for war in wars
        if normalize_war_state(war.get("_state") or war.get("state"))
        == "warended"
    ]
    if not ended_wars:
        return []
    return [
        max(
            ended_wars,
            key=lambda war: (
                _war_round(war),
                coc_time_to_datetime(war.get("endTime"))
                or datetime.min.replace(tzinfo=timezone.utc),
            ),
        )
    ]


def orient_cwl_war(war: dict[str, Any], clan_tag: str) -> dict[str, Any] | None:
    """Return a copy with the configured clan consistently on the left."""
    clan = war.get("clan")
    opponent = war.get("opponent")
    if not isinstance(clan, dict) or not isinstance(opponent, dict):
        return None
    oriented = deepcopy(war)
    if clan.get("tag") == clan_tag:
        return oriented
    if opponent.get("tag") == clan_tag:
        oriented["clan"], oriented["opponent"] = (
            oriented["opponent"],
            oriented["clan"],
        )
        return oriented
    return None


def _board_wars(clan_code: str, wars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    clan_tag = CWL_CLAN_TAGS.get(clan_code)
    if not clan_tag or not cwl_board_snapshot_is_complete(wars):
        return []
    return [
        payload
        for war in select_cwl_board_wars(wars)
        if (payload := orient_cwl_war(war, clan_tag)) is not None
    ]


def _preparation_war(wars: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((war for war in wars if _war_state(war) == "preparation"), None)


def _preparation_is_current(war: dict[str, Any], now: datetime) -> bool:
    start = coc_time_to_datetime(war.get("startTime"))
    return start is None or start > now


def _still_to_attack(war: dict[str, Any], emojis: WarEmojiSet, now: datetime) -> str | None:
    if _war_state(war) != "inwar":
        return None
    end = coc_time_to_datetime(war.get("endTime"))
    if end is None or not timedelta(0) < end - now <= timedelta(hours=4):
        return None
    per_member = attacks_per_member(war)
    members = sorted(
        (member for member in war["clan"].get("members") or [] if isinstance(member, dict)),
        key=lambda member: non_negative_int(member.get("mapPosition")),
    )
    lines = [
        f"{emojis.town_hall(non_negative_int(member.get('townhallLevel')))} "
        f"{discord.utils.escape_markdown(str(member.get('name') or member.get('tag') or 'Unknown'))}"
        for member in members
        if len(member.get("attacks") or []) < per_member
    ]
    return "\n".join(("**Still to Attack**", *lines)) if lines else None


def _component_payload(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    # Discord assigns IDs to component rows and buttons on receipt.
    return [
        [{key: value for key, value in item.items() if key != "id"} for item in row["components"]]
        for row in rows
    ]


@dataclass(frozen=True)
class CwlCcStatusUpdate:
    message: str
    round_number: int | None = None
    refreshed: bool = False


class CwlWarBoardMixin:
    async def _cwl_board_channel(
        self,
        clan_code: str,
    ) -> discord.TextChannel | None:
        channel_id = CLAN_CWL_INFO_CHANNELS.get(clan_code)
        if channel_id is None:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None
        return channel if isinstance(channel, discord.TextChannel) else None

    async def _registered_cwl_board_message(
        self,
        clan_code: str,
        channel: discord.TextChannel,
    ) -> tuple[discord.Message | None, bool]:
        entry = self.cwl_board_registry.get(clan_code)
        if not entry or entry.get("channel") != channel.id:
            return None, True
        try:
            return await channel.fetch_message(entry["message"]), False
        except discord.NotFound:
            return None, True
        except (discord.Forbidden, discord.HTTPException):
            return None, False

    async def _save_cwl_board_message(
        self,
        clan_code: str,
        message: discord.Message,
        preparation_war_tag: str | None,
    ) -> None:
        entry: dict[str, int | str] = {
            "channel": message.channel.id,
            "message": message.id,
        }
        if preparation_war_tag:
            entry["preparation_war_tag"] = preparation_war_tag
        if self.cwl_board_registry.get(clan_code) == entry:
            return
        self.cwl_board_registry[clan_code] = entry
        self.state["cwl_board_messages"] = self.cwl_board_registry
        await self._save_state()

    def _cwl_cc_record(self, clan_code: str, war_tag: str | None) -> dict[str, Any]:
        return self.data.get("cc_statuses", {}).get(clan_code, {}).get(war_tag, {})

    def can_change_cc_status(self, member: discord.Member, clan_code: str) -> bool:
        channel_id = CLAN_CWL_INFO_CHANNELS.get(clan_code)
        if channel_id is None:
            return False
        channel = member.guild.get_channel(channel_id)
        return channel is not None and channel.permissions_for(member).view_channel

    async def cc_status_snapshot(self, clan_code: str) -> dict[str, Any] | None:
        wars = _board_wars(clan_code, await self._get_league_wars(clan_code) or [])
        preparation = _preparation_war(wars)
        entry = self.cwl_board_registry.get(clan_code, {})
        if (preparation is None or preparation.get("_snapshot_stale")
                or not _preparation_is_current(preparation, self._utc_now())
                or entry.get("channel") != CLAN_CWL_INFO_CHANNELS.get(clan_code)):
            return None
        war_tag = preparation.get("_warTag")
        if not war_tag or entry.get("preparation_war_tag") != war_tag:
            return None
        record = self._cwl_cc_record(clan_code, war_tag)
        return {
            "channel_id": entry["channel"],
            "message_id": entry["message"],
            "war_tag": war_tag,
            "round": _war_round(preparation),
            "season": preparation.get("_season"),
            "status": record.get("status", "empty"),
            "updated_by": record.get("updated_by"),
        }

    async def set_cwl_cc_status(
        self, clan_code: str, status: str, actor: discord.Member,
        channel_id: int, message_id: int, war_tag: str, *, expected_status: str,
    ) -> tuple[bool, str]:
        if not self.can_change_cc_status(actor, clan_code):
            return False, "You don't have permission to use this."
        result = await self.update_cwl_board_cc_status(
            clan_code, status, actor.id, channel_id, message_id, war_tag,
            expected_status=expected_status,
        )
        return result.round_number is not None, result.message

    async def update_cwl_board_cc_status(
        self, clan_code: str, status: str, actor_id: int,
        channel_id: int, message_id: int, war_tag: str, *, expected_status: str | None = None,
    ) -> CwlCcStatusUpdate:
        if status not in CC_STATUS_OPTIONS:
            return CwlCcStatusUpdate("That Clan Castle status isn't valid.")
        channel = await self._cwl_board_channel(clan_code)
        lock = self._cwl_board_locks.setdefault(clan_code, asyncio.Lock())
        async with lock:
            entry = self.cwl_board_registry.get(clan_code, {})
            if (channel is None or channel.id != channel_id
                    or entry.get("channel") != channel_id or entry.get("message") != message_id):
                return CwlCcStatusUpdate("This is an older CWL status post. Use the latest one.")
            if entry.get("preparation_war_tag") != war_tag:
                return CwlCcStatusUpdate("The preparation round changed. Use the updated status post.")

            wars = await self._get_league_wars(clan_code)
            if wars is None:
                return CwlCcStatusUpdate("CWL data is unavailable right now. Nothing was changed.")
            oriented = _board_wars(clan_code, wars)
            preparation = _preparation_war(oriented)
            if (wars and not oriented) or (preparation and preparation.get("_snapshot_stale")):
                return CwlCcStatusUpdate("CWL data is unavailable right now. Nothing was changed.")
            if preparation is None:
                return CwlCcStatusUpdate("No CWL preparation day is active right now.")
            if (preparation.get("_warTag") != war_tag
                    or not _preparation_is_current(preparation, self._utc_now())):
                return CwlCcStatusUpdate("The preparation round changed. Use the updated status post.")

            previous = self._cwl_cc_record(clan_code, war_tag).get("status", "empty")
            if expected_status is not None and previous != expected_status:
                return CwlCcStatusUpdate("The Clan Castle status on the card changed.")
            round_number = _war_round(preparation)
            record = {
                "round": round_number,
                "season": preparation.get("_season"),
                "status": status,
                "updated_at": self._utc_now_iso(),
                "updated_by": actor_id,
            }
            if not await self._save_cwl_cc_record(clan_code, war_tag, record):
                return CwlCcStatusUpdate("CWL data is unavailable right now. Nothing was changed.")

            refreshed = await self._publish_cwl_board(clan_code, channel, oriented)
            message = f"Day {round_number} CCs marked **{status}**."
            if not refreshed:
                message += " The status post couldn't be refreshed."
            return CwlCcStatusUpdate(message, round_number, refreshed)

    async def _upsert_cwl_board(
        self,
        clan_code: str,
        channel: discord.TextChannel,
        wars: list[dict[str, Any]],
    ) -> bool:
        oriented = _board_wars(clan_code, wars)
        if not oriented:
            return False
        lock = self._cwl_board_locks.setdefault(clan_code, asyncio.Lock())
        async with lock:
            return await self._publish_cwl_board(clan_code, channel, oriented)

    async def _publish_cwl_board(
        self, clan_code: str, channel: discord.TextChannel, wars: list[dict[str, Any]],
    ) -> bool:
        emojis = await self.cwl_war_emojis.get()
        preparation = _preparation_war(wars)
        war_tag = None
        cc_block = None
        view = None
        if preparation is not None:
            war_tag = preparation.get("_warTag")
            catalog = await self.cwl_cc_emojis.get(required_names=CC_EMOJI_NAMES)
            status = self._cwl_cc_record(clan_code, war_tag).get("status", "empty")
            line = cc_status_line(catalog, status, CC_STATUS_OPTIONS[status][0])
            cc_block = f"**Clan Castles**\n{line}"
            view = CwlBoardCcView(self, clan_code, emoji=catalog.get("CC"))
        now = self._utc_now()
        embeds = [
            build_war_board_embed(
                war, emojis, after_state=cc_block if war is preparation else None,
                after_stats=_still_to_attack(war, emojis, now),
            )
            for war in wars
        ]
        # The clan name goes on the author line: it keeps its Clash link but shows white,
        # and Discord only merges embeds that share a title link, which would hide later rounds.
        clan_link = embeds[0].url
        for embed in embeds:
            embed.set_author(name=embed.title, url=clan_link)
            embed.title = None
            embed.url = None
        message, can_create = await self._registered_cwl_board_message(clan_code, channel)
        if message is None:
            if not can_create:
                return False
            for embed in embeds:
                embed.timestamp = now
            try:
                message = await channel.send(embeds=embeds, view=view)
            except discord.HTTPException as error:
                LOGGER.warning("CWL war board could not be posted for %s: %s", clan_code, error)
                return False
            await self._save_cwl_board_message(clan_code, message, war_tag)
            return True

        content_changed = len(message.embeds) != len(embeds) or any(
            stable_embed_payload(current) != stable_embed_payload(replacement)
            for current, replacement in zip(message.embeds, embeds)
        )
        controls_changed = _component_payload([row.to_dict() for row in message.components]) != (
            _component_payload(view.to_components()) if view is not None else []
        )
        if content_changed or controls_changed:
            for index, embed in enumerate(embeds):
                embed.timestamp = now if content_changed else message.embeds[index].timestamp
            result = await self.bot.publishing.edit_message(message, content=None, embeds=embeds, view=view)
            if not result:
                if isinstance(result.error, discord.NotFound):
                    self.cwl_board_registry.pop(clan_code, None)
                    await self._save_state()
                return False
        await self._save_cwl_board_message(clan_code, message, war_tag)
        return True

    async def _sync_cwl_channel(
        self,
        clan_code: str,
        wars: list[dict[str, Any]],
    ) -> None:
        channel = await self._cwl_board_channel(clan_code)
        if channel is None:
            return
        await self._upsert_cwl_board(clan_code, channel, wars)
