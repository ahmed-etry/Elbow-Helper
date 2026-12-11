"""Deliver one draft and one confirmed bonus post per clan and league season."""

import asyncio
from datetime import datetime, timezone
import logging

import discord
from discord.ext import commands

from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS, CLAN_CWL_ROLE_IDS, CLAN_TAGS
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.domain.cwl_season import SECOND
from elbow_helper.infrastructure.discord.thread_discovery import fetch_thread

from ..config import BONUS_THREADS, CWL_CLAN_TAGS
from ..record import league_wars
from ..stats.report import season_date
from .draft import bonus_count, draft_embed, draft_picks, draft_title, member_post, rank_accounts
from .draft_views import BonusDraftView


LOGGER = logging.getLogger(__name__)


def _role_mention(role_id):
    return discord.AllowedMentions(everyone=False, users=False, roles=[discord.Object(id=role_id)],
                                   replied_user=False)


class CwlBonusDraftMixin:
    def _bonus_draft(self, code, season):
        return self.data.get("bonus_drafts", {}).get(f"{season}:{code}")

    def bonus_draft_for_message(self, code, message):
        entry = self.data["threads"].get(str(message.channel.id), {})
        draft = self._bonus_draft(code, entry.get("season"))
        if draft and draft["thread_id"] == message.channel.id and draft.get("message_id") == message.id:
            return draft
        return None

    async def _save_bonus_draft(self, code, draft):
        async def save():
            async with self._thread_data_save_lock:
                drafts = {**self.data.get("bonus_drafts", {}), f"{draft['season']}:{code}": draft}
                if not await asyncio.to_thread(self.save_data, {**self.data, "bonus_drafts": drafts}):
                    raise OSError("Could not save CWL bonus draft state")
                self.data["bonus_drafts"] = drafts

        await finish_on_cancel(save())

    async def _bonus_owners(self, tags):
        links = await asyncio.to_thread(self.account_links.get_links_by_tags, tags)
        return {tag: link["discord_user_id"] for tag, link in links.items() if link and link.get("discord_user_id")}

    @commands.Cog.listener("on_cwl_started")
    @commands.Cog.listener("on_cwl_ended")
    @commands.Cog.listener("on_cwl_seasons_checked")
    async def _refresh_season_bonuses(self, *_moment):
        if self._bonus_season_lock.locked():
            return
        async with self._bonus_season_lock:
            for code in BONUS_THREADS:
                for season, state in sorted(self._season_state["seasons"].items()):
                    if "started" not in state:
                        continue
                    try:
                        async with self._bonus_draft_lock:
                            await self._sync_bonus_draft(code, season)
                    except (OSError, RuntimeError, discord.HTTPException):
                        LOGGER.exception("CWL bonus draft failed for %s in %s", code, season)

    @commands.Cog.listener("on_raw_message_delete")
    async def _bonus_draft_deleted(self, payload):
        self._verified_bonus_drafts.discard((payload.channel_id, payload.message_id))

    @commands.Cog.listener("on_ready")
    async def _check_bonus_drafts_on_ready(self):
        self._verified_bonus_drafts.clear()

    @commands.Cog.listener("on_raw_bulk_message_delete")
    async def _bonus_drafts_deleted(self, payload):
        self._verified_bonus_drafts.difference_update((payload.channel_id, mid) for mid in payload.message_ids)

    async def _sync_bonus_draft(self, code, season):
        draft = self._bonus_draft(code, season)
        if draft and draft.get("pending_post"):
            draft = await self._deliver_confirmed_bonuses(code, draft)
        if draft and draft.get("helper_roles_pending"):
            draft = await self._finish_bonus_helper_roles(code, draft)
        registration = self._monthly_thread_entry(code, season)
        if registration is None or not registration[1].get("opener_message_id"):
            return
        thread_id = int(registration[0])
        if draft is None:
            finals = self._season_groups.get(season, {}).get(CWL_CLAN_TAGS[code], {}).get("final_wars", {})
            if len(finals) != 1:
                return
            war_id, (ended_at, state) = next(iter(finals.items()))
            if state != "warEnded":
                return
            draft = await self._prepare_bonus_draft(code, season, war_id, thread_id, ended_at)
            if draft is None:
                return
            await self._save_bonus_draft(code, draft)
        elif draft["thread_id"] != thread_id:
            draft = {**draft, "thread_id": thread_id}
            draft.pop("message_id", None)
            draft.pop("shown_revision", None)
            await self._save_bonus_draft(code, draft)
        await self._show_bonus_draft(code, draft)

    async def _prepare_bonus_draft(self, code, season, war_id, thread_id, ended_at):
        tag = CWL_CLAN_TAGS[code]
        group = await self.cwl_groups.reads.bonus_group(tag, season, war_id)
        if not group or not group["league"] or not group["roster"]:
            return None
        wars = league_wars(group)
        if not wars or [war["_round"] for war in wars] != list(range(1, wars[0]["_total_rounds"] + 1)):
            return None
        for war in wars:
            coverage = war["_coverage"]
            if (war["state"] != "warEnded" or not coverage["own"]["lineup_complete"]
                    or not coverage["own"]["attacks_complete"] or not coverage["opponent"]["lineup_complete"]
                    or any(war[side].get(field) is None for side in ("clan", "opponent")
                           for field in ("stars", "destructionPercentage"))):
                return None
        accounts = rank_accounts(wars, group["roster"])
        owners = await self._bonus_owners([account["tag"] for account in accounts])
        count = bonus_count(wars, tag, group["league"])
        clan = {key: value for key, value in wars[-1]["clan"].items() if key in ("tag", "name", "badgeUrls")}
        helpers = self._season_state["seasons"][season].get("helpers_at_start", {}).get(code, ())
        return {"season": season, "ended_at": ended_at, "clan": clan, "thread_id": thread_id,
                "count": count, "accounts": accounts,
                "picks": draft_picks(accounts, owners, set(helpers), count),
                "revision": 0}

    async def _show_bonus_draft(self, code, draft):
        message_id = draft.get("message_id")
        same_revision = draft.get("shown_revision") == draft["revision"]
        if same_revision and (draft["thread_id"], message_id) in self._verified_bonus_drafts:
            return
        thread = await fetch_thread(self.bot, draft["thread_id"])
        if thread is None:
            raise RuntimeError("CWL monthly thread is unavailable")
        message = None
        if message_id:
            try:
                message = await thread.fetch_message(message_id)
            except discord.NotFound:
                self._verified_bonus_drafts.discard((thread.id, message_id))
            else:
                if same_revision:
                    self._verified_bonus_drafts.add((thread.id, message_id))
                    return
        if message is None and not thread.permissions_for(thread.guild.me).read_message_history:
            raise RuntimeError("CWL monthly thread history is unavailable")
        catalog = await self.cwl_cc_emojis.get(required_names=(
            "cwl_medal", "refresh", "GreenTick", *(f"th{account['townhall']}" for account in draft["accounts"]
                                                  if account["townhall"]),
        ))
        embed = draft_embed(code, draft, catalog)
        view = None if draft.get("post_id") else BonusDraftView(self, code, catalog, can_post=bool(draft["picks"]))
        if thread.archived:
            thread = await self._keep_season_thread_open(str(thread.id))
            if thread is None or thread.archived:
                raise RuntimeError("CWL monthly thread could not be opened")

        try:
            if message is None:
                role = CLAN_CWL_HELPER_ROLE_IDS[code]
                content = f"<@&{role}> {code}'s {season_date(draft['season']):%B} bonus draft is ready"
                ended = datetime.fromtimestamp(draft["ended_at"] / SECOND, timezone.utc)
                # The prior process may have sent the draft before saving its message ID.
                async for message in thread.history(after=ended, limit=None):
                    if (message.author.id == self.bot.user.id and message.content == content
                            and any(card.title == draft_title(draft["season"]) for card in message.embeds)):
                        break
                else:
                    latest = self._latest_helper_signup()
                    mentions = (discord.AllowedMentions.none() if message_id or latest and latest > draft["season"]
                                else _role_mention(role))
                    message = await thread.send(content, embed=embed, view=view, allowed_mentions=mentions,
                                                nonce=f"cwl-bd:{draft['season']}:{code}")
            else:
                message = await message.edit(embed=embed, view=view)
            await self._save_bonus_draft(code, {**draft, "message_id": message.id,
                                               "shown_revision": draft["revision"]})
            self._verified_bonus_drafts.add((thread.id, message.id))
        finally:
            entry = self.data["threads"].get(str(thread.id), {})
            if entry.get("archived_at"):
                await self.bot.publishing.edit_channel(thread, archived=True, reason="CWL ended")

    async def change_bonus_picks(self, code, season, before, picks):
        async with self._bonus_draft_lock:
            draft = self._bonus_draft(code, season)
            if draft is None or draft.get("pending_post") or draft.get("post_id") or draft["picks"] != before:
                return False
            if not picks or len(picks) > draft["count"] or not picks <= {a["tag"] for a in draft["accounts"]}:
                return False
            if set(before) != picks:
                draft = {**draft, "picks": sorted(picks), "revision": draft["revision"] + 1}
                await self._save_bonus_draft(code, draft)
            await self._show_bonus_draft(code, draft)
            return True

    async def bonus_post_preview(self, code, draft):
        pending = draft.get("pending_post")
        if pending:
            return pending
        other_tags = await self.cwl_groups.reads.other_bonus_roster_tags(
            CWL_CLAN_TAGS[code], CLAN_TAGS.values(), draft["season"],
        )
        owners = await self._bonus_owners(set(draft["picks"]) | set(other_tags))
        return member_post(code, draft, owners, {owners[tag] for tag in other_tags if tag in owners})

    async def post_cwl_bonuses(self, code, season, picks, content):
        async with self._bonus_draft_lock:
            draft = self._bonus_draft(code, season)
            if draft is None or draft["picks"] != picks:
                return False
            if draft.get("post_id"):
                return True
            pending = draft.get("pending_post")
            if pending is not None and pending != content:
                return False
            if pending is None:
                draft = {**draft, "pending_post": content}
                await self._save_bonus_draft(code, draft)

            draft = await self._deliver_confirmed_bonuses(code, draft)
            try:
                draft = await self._finish_bonus_helper_roles(code, draft)
                await self._show_bonus_draft(code, draft)
            except (OSError, RuntimeError, discord.HTTPException):
                LOGGER.exception("Could not close the CWL bonus draft for %s in %s", code, season)
            return True

    async def _deliver_confirmed_bonuses(self, code, draft):
        thread_id = BONUS_THREADS[code]
        thread = await fetch_thread(self.bot, thread_id)
        if thread is None:
            raise RuntimeError("CWL bonus thread is unavailable")
        if not thread.permissions_for(thread.guild.me).read_message_history:
            raise RuntimeError("CWL bonus thread history is unavailable")
        content = draft["pending_post"]
        after = (discord.utils.snowflake_time(draft["message_id"]) if draft.get("message_id") else
                 datetime.fromtimestamp(draft["ended_at"] / SECOND, timezone.utc))
        # Use Discord history across restarts and the nonce for overlapping HTTP requests.
        async for message in thread.history(after=after, limit=None):
            if message.author.id == self.bot.user.id and message.content == content:
                break
        else:
            if thread.archived:
                thread = await self._keep_season_thread_open(str(thread_id))
                if thread is None or thread.archived:
                    raise RuntimeError("CWL bonus thread could not be opened")
            message = await thread.send(content, allowed_mentions=_role_mention(CLAN_CWL_ROLE_IDS[code]),
                                        nonce=f"cwl-bp:{draft['season']}:{code}")
        draft = {**draft, "post_id": message.id, "revision": draft["revision"] + 1,
                 "helper_roles_pending": True}
        draft.pop("pending_post")
        await self._save_bonus_draft(code, draft)
        return draft

    async def _finish_bonus_helper_roles(self, code, draft):
        def reset_for_newer_season():
            latest = self._latest_helper_signup()
            return latest and latest > draft["season"] and self._helper_state(latest).get("roles_reset")

        if not reset_for_newer_season():
            guild = self.bot.get_guild(GUILD_ID)
            if guild is None:
                return draft
            lock = self._helper_role_locks[code]
            role_id = CLAN_CWL_HELPER_ROLE_IDS[code]
            async with lock:
                # Include any role add already in progress when the bonus was posted.
                already_reset = reset_for_newer_season()
            members = [] if already_reset else [member async for member in guild.fetch_members(limit=None)]
            if not already_reset and guild.member_count is not None and len(members) < guild.member_count:
                LOGGER.warning("Incomplete member list for CWL bonus helper role cleanup in %s", guild.id)
                return draft
            complete = True
            for member in members:
                role = member.get_role(role_id)
                if role is None:
                    continue
                async with lock:
                    if reset_for_newer_season():
                        complete = True
                        break
                    try:
                        await member.remove_roles(role, reason="Post Bonuses")
                    except discord.HTTPException:
                        LOGGER.exception("Could not remove CWL helper role %s from member %s", role_id, member.id)
                        complete = False
            if not complete and not reset_for_newer_season():
                return draft
        draft = dict(draft)
        draft.pop("helper_roles_pending")
        await self._save_bonus_draft(code, draft)
        return draft
