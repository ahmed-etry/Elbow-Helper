"""Persistent CWL war boards."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from functools import lru_cache
from io import BytesIO
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import discord
from PIL import Image

from elbow_helper.configuration.channels import CLAN_CWL_INFO_CHANNELS
from elbow_helper.domain.numbers import non_negative_int
from elbow_helper.domain.player_tags import clash_profile_url
from elbow_helper.domain.wars import attacks_per_member, normalize_war_state
from elbow_helper.infrastructure.discord.embeds import stable_embed_payload
from elbow_helper.infrastructure.discord.war_boards import build_war_board_embed, coc_time_to_datetime
from elbow_helper.infrastructure.discord.war_emojis import WarEmojiSet

from .bonus.draft import guaranteed_bonus_slots
from .config import CWL_CLAN_TAGS
from .record import complete_lineup
from .stats.report import LEAGUES, RANKING_EMOJIS, ROUND_EMOJIS, League, Ranking, build_ranking
from .stats.report import private_stats_embeds, ranking_embed, ranking_title
from .views import CC_EMOJI_NAMES, CC_STATUS_OPTIONS, CwlBoardView, cc_status_line


LOGGER = logging.getLogger(__name__)
WIDTH_STRIP = "width-strip.png"


def _war_round(war: dict[str, Any]) -> int:
    return non_negative_int(war.get("_round"))


def _war_state(war: dict[str, Any]) -> str:
    return normalize_war_state(war.get("_state") or war.get("state"))


def cwl_board_snapshot_is_complete(wars: list[dict[str, Any]]) -> bool:
    """Accept battle before the next prep appears and reject gaps in earlier rounds."""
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


def _scouting_war(wars: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    preparation = _preparation_war(wars)
    if preparation is not None and _preparation_is_current(preparation, now):
        return preparation
    battle = next((war for war in wars if _war_state(war) == "inwar"), None)
    if battle is not None:
        end = coc_time_to_datetime(battle.get("endTime"))
        if end is None or end > now:
            return battle
    return None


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


def _board_embed_payload(embed: discord.Embed, attachments: dict[str, discord.Attachment]) -> dict:
    payload = stable_embed_payload(embed)
    image = payload.get("image")
    if image:
        image_path = urlsplit(image["url"]).path
        filename = image_path.rsplit("/", 1)[-1]
        attachment = attachments.get(filename)
        if attachment and image_path in (urlsplit(attachment.url).path, urlsplit(attachment.proxy_url).path):
            payload["image"] = {"url": f"attachment://{filename}"}
    return payload


async def _board_file(path: Path) -> discord.File:
    return discord.File(BytesIO(await asyncio.to_thread(path.read_bytes)), filename=path.name)


@lru_cache(maxsize=1)
def _width_strip() -> bytes:
    output = BytesIO()
    Image.new("RGBA", (1024, 6)).save(output, format="PNG")
    return output.getvalue()


async def _board_attachments(uploaded: dict[str, Path | None]) -> list[discord.File]:
    files = []
    for path in uploaded.values():
        if path is None:
            files.append(discord.File(BytesIO(await asyncio.to_thread(_width_strip)), filename=WIDTH_STRIP))
        else:
            files.append(await _board_file(path))
    return files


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
        try:
            if entry and entry.get("channel") == channel.id:
                try:
                    return await channel.fetch_message(entry["message"]), False
                except discord.NotFound:
                    pass
            pending = self.state["cwl_board_pending"].get(clan_code)
            if pending and pending["channel"] == channel.id:
                if not channel.permissions_for(channel.guild.me).read_message_history:
                    return None, False
                url = clash_profile_url("Clan", CWL_CLAN_TAGS[clan_code])
                async for message in channel.history(after=discord.Object(pending["after"]), limit=None):
                    if (message.author.id == self.bot.user.id and message.embeds
                            and message.embeds[0].author.url == url
                            and (message.embeds[0].description or "").startswith("**War Against**")):
                        return message, False
        except discord.HTTPException:
            return None, False
        return None, True

    async def _queue_cwl_board(self, clan_code, channel, now):
        pending = self.state["cwl_board_pending"]
        previous = pending.get(clan_code)
        if previous is not None and previous["channel"] == channel.id:
            return previous["after"]
        after = discord.utils.time_snowflake(now)
        pending[clan_code] = {"channel": channel.id, "after": after}
        try:
            await self._save_state()
        except (OSError, TypeError):
            if previous is None:
                pending.pop(clan_code, None)
            else:
                pending[clan_code] = previous
            raise
        return after

    async def _save_cwl_board_message(
        self,
        clan_code: str,
        message: discord.Message,
        preparation_war_tag: str | None,
        ranking_key: str | None,
        season_id: int | None,
    ) -> None:
        entry: dict[str, int | str] = {
            "channel": message.channel.id,
            "message": message.id,
        }
        if preparation_war_tag:
            entry["preparation_war_tag"] = preparation_war_tag
        if ranking_key:
            entry["ranking_key"] = ranking_key
        if season_id:
            entry["season_id"] = season_id
        pending = self.state["cwl_board_pending"]
        previous = self.cwl_board_registry.get(clan_code)
        queued = pending.pop(clan_code, None)
        if previous == entry and queued is None:
            return
        self.cwl_board_registry[clan_code] = entry
        self.state["cwl_board_messages"] = self.cwl_board_registry
        try:
            await self._save_state()
        except (OSError, TypeError):
            if previous is None:
                self.cwl_board_registry.pop(clan_code, None)
            else:
                self.cwl_board_registry[clan_code] = previous
            if queued is not None:
                pending[clan_code] = queued
            raise

    async def cwl_board_stats(self, clan_code: str) -> list[discord.Embed]:
        async with self._cwl_board_locks.setdefault(clan_code, asyncio.Lock()):
            season_id = self.cwl_board_registry.get(clan_code, {}).get("season_id")
            wars = await self.cwl_groups.board_wars(clan_code, season_id=season_id)
        if not wars or not (season := wars[0].get("_season")):
            return []
        catalog = await self.cwl_cc_emojis.get(required_names=ROUND_EMOJIS)
        return private_stats_embeds(season, CWL_CLAN_TAGS[clan_code], wars, catalog)

    async def cwl_board_scout(self, clan_code: str) -> list[discord.Embed] | None:
        now = self._utc_now()
        wars = _board_wars(clan_code, await self._get_league_wars(clan_code) or [])
        war = _scouting_war(wars, now)
        if war is None:
            return []
        opponent = war["opponent"]
        lineup = complete_lineup(war, opponent["tag"])
        if lineup is None or not all(member.get("name") for member in lineup.values()):
            return []
        prior = await self.cwl_groups.prior_group_wars(war["_season_id"], opponent["tag"], war["_round"])
        if prior is None:
            return []
        return await self.cwl_scout.report(war, lineup, prior, int(now.timestamp() * 1_000_000))

    async def _cwl_board_ranking(
        self, wars: list[dict[str, Any]], league: League, now: datetime,
    ) -> Ranking | None:
        war = wars[0]
        scores = await self.cwl_groups.standing_scores(war["_season_id"])
        if not scores:
            return None
        clans, rounds = scores["clans"], scores["rounds"]
        clan_tag = war["clan"]["tag"]
        if len(clans) > len(league.medals) or clan_tag not in {clan["tag"] for clan in clans}:
            return None
        round_number = _war_round(war)
        if _war_state(war) == "preparation":
            round_number = max(1, round_number - 1)
        # A partial round would give clans playing in missing pairings a lower rank.
        now_us = int(now.timestamp() * 1_000_000)
        for number in range(1, round_number + 1):
            pairings = rounds.get(number, [])
            if len(pairings) != len(clans) // 2 or any(
                pairing is None or (pairing["state"] == "preparation" and pairing["start_at"] <= now_us)
                for pairing in pairings
            ):
                return None
        matches = [pairing for pairings in rounds.values() for pairing in pairings if pairing is not None]
        return build_ranking(war["_season"], clan_tag, league, round_number, war["_total_rounds"], clans, matches)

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

    async def _clear_cwl_board_controls(self, clan_code, channel):
        message, _ = await self._registered_cwl_board_message(clan_code, channel)
        if message is None:
            return
        entry = self.cwl_board_registry.get(clan_code, {})
        if message.components:
            result = await self.bot.publishing.edit_message(message, view=None)
            if not result:
                return
        await self._save_cwl_board_message(clan_code, message, None, entry.get("ranking_key"), entry.get("season_id"))

    async def _publish_cwl_board(
        self, clan_code: str, channel: discord.TextChannel, wars: list[dict[str, Any]],
    ) -> bool:
        emojis = await self.cwl_war_emojis.get()
        preparation = _preparation_war(wars)
        now = self._utc_now()
        has_preparation = preparation is not None and _preparation_is_current(preparation, now)
        war_tag = preparation.get("_warTag") if preparation is not None else None
        prep_control_tag = war_tag if has_preparation else None
        season = wars[0].get("_season")
        season_id = wars[0].get("_season_id")
        stats = bool(season)
        scout = _scouting_war(wars, now) is not None
        league = LEAGUES.get(wars[0].get("_league")) if stats else None
        ranking = await self._cwl_board_ranking(wars, league, now) if league and season_id else None
        required_names = CC_EMOJI_NAMES if preparation is not None else ()
        if league:
            required_names += (league.emoji,)
        if scout:
            required_names += ("scout",)
        if ranking:
            required_names += RANKING_EMOJIS
        catalog = await self.cwl_cc_emojis.get(required_names=required_names) if required_names else None
        cc_block = None
        view = None
        if preparation is not None and catalog is not None:
            status = self._cwl_cc_record(clan_code, war_tag).get("status", "empty")
            line = cc_status_line(catalog, status, CC_STATUS_OPTIONS[status][0])
            cc_block = f"**Clan Castles**\n{line}"
        if has_preparation or stats or scout:
            view = CwlBoardView(
                self, clan_code, preparation=has_preparation, stats=stats,
                scout=scout,
                cc_emoji=catalog.get("CC") if catalog else None,
                league_emoji=catalog.get(league.emoji) if catalog and league else None,
                scout_emoji=catalog.get("scout") if scout and catalog else None,
            )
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
        if message is None and not can_create:
            return False
        existing = {attachment.filename: attachment for attachment in message.attachments} if message else {}
        previous_key = self.cwl_board_registry.get(clan_code, {}).get("ranking_key")
        ranking_path = ranking_key = None
        ranking_card = None
        if ranking and catalog is not None:
            try:
                ranking_path, ranking_key = await self.cwl_ranking_art.prepare(ranking)
            except (OSError, aiohttp.ClientError, TimeoutError, discord.HTTPException) as error:
                LOGGER.warning("CWL ranking image could not be prepared for %s: %s", clan_code, error)
            else:
                guaranteed = guaranteed_bonus_slots(ranking.league.name, wars[0].get("teamSize"))
                ranking_card = ranking_embed(ranking, guaranteed, catalog)

        # Keep the last published standings if a newer complete image is temporarily unavailable.
        board_embeds = list(embeds)
        image_filenames = {WIDTH_STRIP, "ranking.png"}
        if (ranking_card is None and stats and message is not None and message.embeds and previous_key
                and image_filenames <= existing.keys() and message.embeds[-1].title == ranking_title(season)):
            ranking_key = previous_key
            ranking_card = message.embeds[-1].copy().set_image(url="attachment://ranking.png")
        uploaded = {}
        if ranking_card is not None:
            for embed in board_embeds:
                embed.set_image(url=f"attachment://{WIDTH_STRIP}")
            embeds.append(ranking_card)
            if WIDTH_STRIP not in existing:
                uploaded[WIDTH_STRIP] = None
            if ranking_path is not None and ("ranking.png" not in existing or ranking_key != previous_key):
                uploaded[ranking_path.name] = ranking_path
        removed = existing.keys() & image_filenames if ranking_card is None else set()
        if message is None:
            for embed in board_embeds:
                embed.timestamp = now
            try:
                nonce = await self._queue_cwl_board(clan_code, channel, now)
                files = await _board_attachments(uploaded)
                message = await channel.send(embeds=embeds, view=view, files=files, nonce=str(nonce))
            except discord.HTTPException as error:
                LOGGER.warning("CWL war board could not be posted for %s: %s", clan_code, error)
                return False
            await self._save_cwl_board_message(clan_code, message, prep_control_tag, ranking_key, season_id)
            return True

        content_changed = len(message.embeds) != len(embeds) or any(
            _board_embed_payload(current, existing) != stable_embed_payload(replacement)
            for current, replacement in zip(message.embeds, embeds)
        )
        controls_changed = _component_payload([row.to_dict() for row in message.components]) != (
            _component_payload(view.to_components()) if view is not None else []
        )
        if content_changed or controls_changed or uploaded or removed:
            for index, embed in enumerate(board_embeds):
                embed.timestamp = now if content_changed else message.embeds[index].timestamp
            fields = {}
            if uploaded or removed:
                fields["attachments"] = [
                    attachment for name, attachment in existing.items()
                    if name not in uploaded and name not in removed
                ] + await _board_attachments(uploaded)
            result = await self.bot.publishing.edit_message(message, content=None, embeds=embeds, view=view, **fields)
            if not result:
                if isinstance(result.error, discord.NotFound):
                    self.cwl_board_registry.pop(clan_code, None)
                    await self._save_state()
                return False
        await self._save_cwl_board_message(clan_code, message, prep_control_tag, ranking_key, season_id)
        return True

    async def _sync_cwl_channel(
        self,
        clan_code: str,
        wars: list[dict[str, Any]],
    ) -> None:
        if not wars and clan_code not in self.cwl_board_registry and clan_code not in self.state["cwl_board_pending"]:
            return
        channel = await self._cwl_board_channel(clan_code)
        if channel is None:
            return
        lock = self._cwl_board_locks.setdefault(clan_code, asyncio.Lock())
        async with lock:
            if not wars:
                await self._clear_cwl_board_controls(clan_code, channel)
            elif oriented := _board_wars(clan_code, wars):
                await self._publish_cwl_board(clan_code, channel, oriented)
