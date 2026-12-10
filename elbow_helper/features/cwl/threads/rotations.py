"""Render and publish CWL lineup rotations in monthly rooms."""

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import sqlite3

import discord

from elbow_helper.configuration.clans import CLAN_NAMES
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.domain.numbers import non_negative_int
from elbow_helper.domain.player_tags import clash_profile_url, normalize_player_tag
from elbow_helper.infrastructure.discord.application_emojis import ApplicationEmojiCatalog, get_application_emoji_provider
from elbow_helper.infrastructure.discord.thread_discovery import fetch_thread

from ..record import clan_side, complete_lineup
from ..stats.report import LEAGUES


LOGGER = logging.getLogger(__name__)
ROTATION_TITLE = "CWL Rotations"
ROTATION_EMOJIS = ("war_sword", "war_arrow_right", "war_arrow_left", "blank", "war_yellow_star", "Clock")


def _rotation_signature(embed: discord.Embed) -> str:
    fields = [
        (field.name, field.value.rpartition("<t:")[0] if field.name == "Updated" else field.value)
        for field in embed.fields
    ]
    content = (embed.title, embed.description, embed.author.name, embed.author.url,
               embed.author.icon_url, embed.thumbnail.url, fields)
    return sha256(json.dumps(content).encode()).hexdigest()


def _add_rotation_members(
    embed: discord.Embed, title: str, arrow: str, tags: list[str], lineup: dict[str, dict],
    stars: Counter[str], catalog: ApplicationEmojiCatalog,
) -> None:
    lines = []
    for tag in tags:
        member = lineup[tag]
        hall = catalog.get(f"th{member.get('townhallLevel')}")
        name = discord.utils.escape_markdown(str(member.get("name") or tag))
        star_word = "star" if stars[tag] == 1 else "stars"
        account = " ".join(filter(None, (catalog.get(arrow), hall, name)))
        score = " ".join(filter(None, (catalog.get("blank"), catalog.get("war_yellow_star"),
                                       f"`{stars[tag]}` {star_word} so far")))
        block = f"{account}\n{score}"
        if lines and len("\n".join((*lines, block, "\u200b"))) > 1024:
            embed.add_field(name=title, value="\n".join((*lines, "\u200b")), inline=False)
            lines.clear()
        lines.append(block)
    if lines:
        embed.add_field(name=title, value="\n".join((*lines, "\u200b")), inline=False)


def _rotation_parts(embed: discord.Embed) -> list[discord.Embed]:
    heading = embed.to_dict()
    heading.pop("fields", None)
    parts = [discord.Embed.from_dict(heading)]
    for field in embed.fields:
        part = parts[-1]
        if len(part) + len(field.name) + len(field.value) > 6000 or len(part.fields) == 25:
            part = discord.Embed.from_dict(heading)
            parts.append(part)
        part.add_field(name=field.name, value=field.value, inline=field.inline)
    return parts


class CwlRotationsMixin:
    async def _sync_rotation(
        self, clan_key: str, clan_tag: str, season: str, thread_id: int, wars: list[dict],
    ) -> None:
        now = datetime.now(timezone.utc)
        prep = min(
            (war for war in wars if war.get("_state") == "preparation"
             and war.get("_start_dt") and war["_start_dt"] > now),
            key=lambda war: war["_start_dt"], default=None,
        )
        if prep is None or prep.get("_snapshot_stale") or prep["_round"] <= 1:
            return
        round_number = prep["_round"]
        played = [war for war in wars if war["_round"] < round_number
                  and war.get("_state") in ("inWar", "warEnded")]
        previous = next((war for war in played if war["_round"] == round_number - 1), None)
        if previous is None:
            return
        for war in (prep, previous):
            own_coverage = (war.get("_coverage") or {}).get("own")
            if own_coverage is not None and not own_coverage["lineup_complete"]:
                return
        current = complete_lineup(prep, clan_tag)
        earlier = complete_lineup(previous, clan_tag)
        if current is None or earlier is None:
            return

        added = sorted(current.keys() - earlier.keys())
        removed = sorted(earlier.keys() - current.keys())
        key = f"{clan_key}:{season}:{round_number}"
        registry = self.state.setdefault("rotation_messages", {})
        affected = set(added) | set(removed)
        stars: Counter[str] = Counter()
        for war in played:
            for member in clan_side(war, clan_tag).get("members") or ():
                tag = normalize_player_tag(member.get("tag"))
                if tag is not None and tag in affected:
                    stars[tag] += sum(non_negative_int(hit.get("stars")) for hit in member.get("attacks") or ())

        own = clan_side(prep, clan_tag)
        opponent = prep["opponent"] if own is prep["clan"] else prep["clan"]
        if not opponent.get("name"):
            return
        league = LEAGUES.get(prep.get("_league"))
        halls = {
            f"th{hall}"
            for lineup, tags in ((current, added), (earlier, removed))
            for tag in tags
            if (hall := lineup[tag].get("townhallLevel"))
        }
        required = (*ROTATION_EMOJIS, *sorted(halls))
        if league:
            required += (league.emoji,)
        catalog = await get_application_emoji_provider(self.bot).get(required_names=required)
        opponent_name = discord.utils.escape_markdown(opponent["name"])
        round_line = f"Round {round_number} vs "
        description = " ".join(filter(None, (catalog.get("war_sword"), f"{round_line}{opponent_name}")))
        embed = discord.Embed(title=ROTATION_TITLE, description=f"{description}\n\u200b",
                              color=DEFAULT_EMBED_COLOR_HEX)
        badge = own.get("badgeUrls") or {}
        badge_url = badge.get("medium") or badge.get("large") or badge.get("small")
        url = clash_profile_url("Clan", clan_tag)
        embed.set_author(name=own.get("name") or CLAN_NAMES[clan_key], url=url, icon_url=badge_url)
        if badge_url:
            embed.set_thumbnail(url=badge_url)
        _add_rotation_members(embed, "Members Added", "war_arrow_right", added, current, stars, catalog)
        _add_rotation_members(embed, "Members Removed", "war_arrow_left", removed, earlier, stars, catalog)
        prep_end = prep["_start_dt"]
        prep_emoji = catalog.get(league.emoji) if league else None
        embed.add_field(name="Prep Ends", inline=False, value=" ".join(filter(
            None, (prep_emoji, discord.utils.format_dt(prep_end, "R")),
        )))
        embed.add_field(name="Updated", inline=False, value=" ".join(filter(
            None, (catalog.get("Clock"), discord.utils.format_dt(now, "R")),
        )))
        await self._deliver_rotation(thread_id, key, registry, _rotation_parts(embed), round_line, prep_end)

    async def _deliver_rotation(
        self, thread_id: int, key: str, registry: dict[str, dict], embeds: list[discord.Embed],
        round_line: str, prep_end: datetime,
    ) -> None:
        thread = await fetch_thread(self.bot, thread_id)
        if thread is None:
            return
        entry = registry.get(key)
        if not isinstance(entry, dict) or entry.get("thread_id") != thread_id:
            pending = {"thread_id": thread_id}
            registry[key] = pending
            try:
                await self._save_state()
            except (OSError, TypeError, sqlite3.Error):
                if entry is None:
                    registry.pop(key, None)
                else:
                    registry[key] = entry
                raise
            entry = pending

        try:
            ids = entry.get("message_ids") or ([entry["message_id"]] if entry.get("message_id") else [])
            if len(ids) != len(embeds) and entry.get("reconciled"):
                pending = {**entry, "reconciled": False}
                registry[key] = pending
                try:
                    await self._save_state()
                except (OSError, TypeError, sqlite3.Error):
                    registry[key] = entry
                    raise
                entry = pending
            messages = {}
            for message_id in ids:
                try:
                    messages[message_id] = await thread.fetch_message(message_id)
                except discord.NotFound:
                    continue
            if len(messages) < len(embeds) or not entry.get("reconciled"):
                if not thread.permissions_for(thread.guild.me).read_message_history:
                    return
                async for message in thread.history(limit=None, oldest_first=True):
                    if message.id in messages or message.author.id != self.bot.user.id:
                        continue
                    if any(
                        card.title == ROTATION_TITLE and card.author.url == embeds[0].author.url
                        and (card.description or "").partition("Round ")[2].startswith(round_line.removeprefix("Round "))
                        for card in message.embeds
                    ):
                        messages[message.id] = message
            if self._utc_now() >= prep_end:
                return
            existing = sorted(messages.values(), key=lambda message: message.id)
            signatures = [_rotation_signature(embed) for embed in embeds]
            unchanged = [
                any(_rotation_signature(card) == signature for card in message.embeds)
                for message, signature in zip(existing, signatures)
            ]
            changed = len(existing) != len(embeds) or not all(unchanged)
            delivered = []
            for index, embed in enumerate(embeds):
                if index == len(existing):
                    message = await thread.send(embed=embed, nonce=f"cwl-rot:{key}:{index}")
                    existing.append(message)
                else:
                    message = existing[index]
                    if not unchanged[index] or changed and any(field.name == "Updated" for field in embed.fields):
                        await message.edit(embed=embed)
                delivered.append(message.id)
            for message in existing[len(embeds):]:
                try:
                    await message.delete()
                except discord.NotFound:
                    pass
            saved = {"thread_id": thread_id, "message_ids": delivered, "reconciled": True}
            if saved != entry:
                registry[key] = saved
                try:
                    await self._save_state()
                except (OSError, TypeError, sqlite3.Error):
                    registry[key] = entry
                    raise
        except discord.HTTPException:
            LOGGER.exception("Failed to deliver CWL rotation for %s", key)
