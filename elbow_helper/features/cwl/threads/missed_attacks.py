"""Find and deliver CWL missed-attack alerts from saved wars."""

from datetime import datetime, timezone
import logging
import sqlite3

import discord

from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS, CLAN_NAMES
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.domain.cwl_season import SECOND
from elbow_helper.domain.player_tags import clash_profile_url
from elbow_helper.domain.wars import attacks_per_member
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.thread_discovery import fetch_thread
from elbow_helper.infrastructure.discord.war_boards import coc_time_to_datetime

from ..config import CWL_CLAN_TAGS
from ..record import clan_side, complete_lineup, league_wars
from ..stats.report import LEAGUES, ROUND_RESULT_ICONS, round_result


LOGGER = logging.getLogger(__name__)
MISSED_TITLE = "Missed Attacks"
# Actual send destinations of pending alerts saved before monthly rooms.
_LEGACY_MISSED_DESTINATIONS = {
    "BEH": 1412086029153734728,
    "BE4": 1412086493635154051,
    "BES": 1412086880585126071,
    "BE1": 1412087195854180612,
    "BEM": 1412087785409745087,
    "BEP": 1412088283755970723,
    "BEC": 1412088541801877606,
    "BEE": 1412088806450135142,
    "BEW": 1577477963773911061,
}


class CwlMissedAttacksMixin:
    def _room_has_pending_missed(self, clan, season, thread_id):
        return any(isinstance(pending, dict) and pending.get("clan") == clan
                   and (pending.get("thread_ids") or pending.get("users"))
                   and (pending.get("season") in (None, season) or thread_id in pending.get("thread_ids", ()))
                   for pending in self.state["missed_pending"].values())

    async def _sync_missed_attacks(self, now):
        reads = self.cwl_groups.reads
        posted = self.state["missed_posted"]
        pending = self.state["missed_pending"]
        by_tag = {tag: code for code, tag in CWL_CLAN_TAGS.items()}
        poll_ts = int(now.timestamp())
        try:
            groups = await reads.ended_war_groups(by_tag, since=self.state["last_poll_ts"] * SECOND,
                                                 through=int(now.timestamp() * SECOND))
            discovered = {}
            wars = {}
            for group in groups:
                clan = by_tag[group["clan_tag"]]
                for war in league_wars(group):
                    key = f"{clan}:{war['_warTag']}"
                    end = coc_time_to_datetime(war.get("endTime"))
                    if key in posted or end is None:
                        continue
                    wars[key] = war
                    if key not in pending:
                        discovered[key] = {"clan": clan, "war_tag": war["_warTag"], "season": war["_season"],
                                           "round_number": war["_round"], "end_ts": int(end.timestamp()),
                                           "thread_ids": []}
            old_poll = self.state["last_poll_ts"]
            pending.update(discovered)
            self.state["last_poll_ts"] = poll_ts
            try:
                await self._save_state()
            except (OSError, TypeError, sqlite3.Error):
                for key in discovered:
                    pending.pop(key)
                self.state["last_poll_ts"] = old_poll
                raise
        except (OSError, RuntimeError, TypeError, sqlite3.Error):
            LOGGER.exception("Could not discover ended CWL wars")
            wars = {}

        for key, entry in tuple(pending.items()):
            if not isinstance(entry, dict):
                continue
            clan = entry.get("clan")
            tag = CWL_CLAN_TAGS.get(clan)
            if tag is None or not entry.get("war_tag"):
                continue
            try:
                if key not in posted:
                    war = wars.get(key)
                    if war is None:
                        group = await reads.recorded_war_group(tag, entry["war_tag"])
                        war = next((war for war in league_wars(group) if war["_state"] == "warEnded"), None) if group else None
                    if war is None or not await self._deliver_missed_war(clan, tag, key, war, entry):
                        continue
                previous = pending.pop(key)
                was_posted = key in posted
                posted[key] = True
                try:
                    await self._save_state()
                except (OSError, TypeError, sqlite3.Error):
                    pending[key] = previous
                    if not was_posted:
                        posted.pop(key)
                    raise
            except (OSError, RuntimeError, TypeError, sqlite3.Error, discord.HTTPException):
                LOGGER.exception("Could not deliver CWL missed attacks for %s", key)

    async def _deliver_missed_war(self, clan, tag, key, war, pending):
        registration = self._monthly_thread_entry(clan, war["_season"])
        thread_id = (int(registration[0]) if registration is not None
                     and registration[1].get("opener_message_id") else None)
        clan_url = clash_profile_url("Clan", tag)
        end = coc_time_to_datetime(war.get("endTime"))
        if end is None:
            return False
        end_ts = pending.get("end_ts") or int(end.timestamp())
        round_number = pending.get("round_number") or war["_round"]
        ended_at = f"<t:{end_ts}:R>"
        prior_ids = list(pending.get("thread_ids", ()))
        if isinstance(pending.get("users"), list):
            legacy = _LEGACY_MISSED_DESTINATIONS.get(clan)
            if legacy is not None and legacy not in prior_ids:
                prior_ids.append(legacy)
        # Older pending records did not always save the monthly destination before sending.
        if thread_id is not None and thread_id not in prior_ids and "thread_ids" not in pending:
            prior_ids.append(thread_id)
        for prior_id in prior_ids:
            try:
                previous = self.bot.get_channel(prior_id) or await self.bot.fetch_channel(prior_id)
                if await self._find_missed_alert(previous, clan_url, end_ts, round_number, pending.get("users")):
                    return await self._restore_missed_room_archive(prior_id)
            except discord.NotFound:
                continue
            except discord.Forbidden:
                if prior_id == thread_id:
                    raise
                LOGGER.warning("Could not read former CWL missed-attacks destination %s", prior_id)

        own = (war.get("_coverage") or {}).get("own")
        roster = complete_lineup(war, tag)
        if roster is None or own is not None and not (own["lineup_complete"] and own["attacks_complete"]):
            return False
        per = attacks_per_member(war)
        missed = [member for member in roster.values() if len(member.get("attacks") or ()) < per]
        if not missed:
            return True
        if thread_id is None:
            return False
        alert = await self._render_missed_alert(clan, tag, war, missed, round_number, ended_at)
        if alert is None:
            return False

        destinations = list(dict.fromkeys([*prior_ids, thread_id]))
        if pending.get("thread_ids") != destinations:
            deliveries = self.state["missed_pending"]
            deliveries[key] = {**pending, "thread_ids": destinations}
            try:
                await self._save_state()
            except (OSError, TypeError, sqlite3.Error):
                deliveries[key] = pending
                raise

        thread = await fetch_thread(self.bot, thread_id)
        if thread is None:
            return False
        if thread.archived:
            thread = await self._keep_season_thread_open(str(thread_id))
            if thread is None or thread.archived:
                return False
        try:
            content, embed, mentions = alert
            latest = self._latest_helper_signup()
            if latest is not None and latest > war["_season"]:
                mentions = discord.AllowedMentions.none()
            await thread.send(content=content, embed=embed, allowed_mentions=mentions)
        except discord.HTTPException:
            await self._restore_missed_room_archive(thread_id, thread)
            raise
        return await self._restore_missed_room_archive(thread_id, thread)

    async def _restore_missed_room_archive(self, thread_id, thread=None):
        entry = self.data["threads"].get(str(thread_id), {})
        if not entry.get("archived_at"):
            return True
        try:
            if thread is None:
                thread = await self.bot.fetch_channel(thread_id)
            if not thread.archived:
                return bool(await self.bot.publishing.edit_channel(thread, archived=True, reason="CWL ended"))
        except discord.NotFound:
            pass
        return True

    async def _find_missed_alert(self, channel, clan_url, end_ts, round_number, legacy_users):
        ended_at = f"<t:{end_ts}:R>"
        legacy_title = f"{MISSED_TITLE} - CWL Round {round_number} - Ended <t:{end_ts}:f>"
        legacy_description = "\n".join(map(str, legacy_users)) if isinstance(legacy_users, list) else None
        async for message in channel.history(limit=None, after=datetime.fromtimestamp(end_ts, timezone.utc)):
            if message.author.id != self.bot.user.id:
                continue
            for existing in message.embeds:
                if existing.title == MISSED_TITLE and existing.author.url == clan_url and any(
                    field.name == "Ended" and field.value.rsplit(" ", 1)[-1] == ended_at for field in existing.fields
                ):
                    return True
                if (existing.title == legacy_title and legacy_description is not None
                        and existing.description == legacy_description):
                    return True
        return False

    async def _render_missed_alert(self, clan, clan_tag, war, missed, round_number, ended_at):
        clan_url = clash_profile_url("Clan", clan_tag)
        own = clan_side(war, clan_tag)
        opponent = war["opponent"] if own is war["clan"] else war["clan"]
        result = round_result(own, opponent)
        if result is None or not opponent.get("name"):
            return None

        league = LEAGUES.get(war.get("_league"))
        result_emoji = ROUND_RESULT_ICONS[result]
        result_word = {"win": "Won", "lose": "Lost", "tie": "Tied"}[result]
        halls = {f"th{member.get('townhallLevel')}" for member in missed if member.get("townhallLevel")}
        required = ("Clock", result_emoji, *sorted(halls))
        if league:
            required += (league.emoji,)
        catalog = await get_application_emoji_provider(self.bot).get(required_names=required)

        opponent_name = discord.utils.escape_markdown(opponent["name"])
        round_line = f"Round {round_number} vs {opponent_name}"
        league_emoji = catalog.get(league.emoji) if league else None
        description = " ".join(filter(None, (league_emoji, round_line)))
        embed = discord.Embed(title=MISSED_TITLE, description=f"{description}\n\u200b",
                              color=DEFAULT_EMBED_COLOR_HEX)
        badges = own.get("badgeUrls") or {}
        badge = badges.get("large") or badges.get("medium") or badges.get("small")
        embed.set_author(name=own.get("name") or CLAN_NAMES[clan], url=clan_url, icon_url=badge)
        if badge:
            embed.set_thumbnail(url=badge)

        heading = "Player" if len(missed) == 1 else "Players"
        lines: list[str] = []
        for member in sorted(missed, key=lambda member: member.get("mapPosition") or 0):
            name = discord.utils.escape_markdown(member.get("name") or member["tag"], ignore_links=False)
            name = name.replace("[", "\\[").replace("]", "\\]")
            link = f"[{name}]({clash_profile_url('Player', member['tag'])})"
            line = " ".join(filter(None, (catalog.get(f"th{member.get('townhallLevel')}"), link)))
            if lines and len("\n".join((*lines, line, "\u200b"))) > 1024:
                embed.add_field(name=heading, value="\n".join(lines), inline=False)
                heading = "\u200b"
                lines.clear()
            lines.append(line)
        embed.add_field(name=heading, value="\n".join((*lines, "\u200b")), inline=False)
        score = f"{result_word} `{own['stars']}` to `{opponent['stars']}`"
        result_line = " ".join(filter(None, (catalog.get(result_emoji), score)))
        embed.add_field(name="Result", value=f"{result_line}\n\u200b", inline=False)
        embed.add_field(name="Ended", value=" ".join(filter(None, (catalog.get("Clock"), ended_at))), inline=False)

        role_id = CLAN_CWL_HELPER_ROLE_IDS.get(clan)
        attack_word = "attack" if len(missed) == 1 else "attacks"
        notification = f"Round {round_number} missed {attack_word}"
        content = f"<@&{role_id}> {notification}" if role_id else notification
        mentions = discord.AllowedMentions(
            everyone=False, users=False, roles=[discord.Object(id=role_id)] if role_id else False,
        )
        return content, embed, mentions
