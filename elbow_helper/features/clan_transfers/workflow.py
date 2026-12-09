"""Account selection, request changes, and waiting posts."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import random

import discord

from elbow_helper.configuration.clans import CLAN_TAGS
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.data.links.table import LinkFacade
from elbow_helper.data.reads.core import MAX_SELECTORS
from elbow_helper.domain.player_tags import encode_clash_tag, normalize_player_tag
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE
from .config import CWL_SEASON_TRANSFER_CLANS, DESTINATIONS
from .state import expiry, request_event
from .views import WaitingView
from .wording import (
    CLASH_UNAVAILABLE, NO_ACCOUNTS, PING_INTERVAL, TransferPostTooLong, bold_name, request_reply,
    waiting_content, waiting_embed,
)


WAIT_ANIMATIONS = (
    "wait_goblin_watch.webp",
    "wait_goblin_cobwebs.webp",
    "wait_skeleton_tears.webp",
    "wait_goblin_fine.webp",
)


@dataclass(frozen=True)
class TransferAccount:
    player_tag: str
    player_name: str
    townhall: int
    clan_code: str = ""


@dataclass(frozen=True)
class TransferSelection:
    accounts: tuple[TransferAccount, ...] = ()
    choices: tuple[TransferAccount, ...] = ()
    reply: str = ""
    roster: ClanRoster | None = None
    submitted: bool = False


@dataclass(frozen=True)
class ClanRoster:
    members: frozenset[str]
    count: int
    name: str | None
    badge_url: str | None


class TransferWorkflow:
    @staticmethod
    def _now():
        return datetime.now(timezone.utc)

    def request_issue(self, code):
        if code not in DESTINATIONS:
            return "That transfer destination is unavailable."
        today = self._now().date()
        in_season = today.day <= 11 or (today + timedelta(days=2)).month != today.month
        if code in CWL_SEASON_TRANSFER_CLANS and not in_season:
            return f"Transfers to {code} open around CWL season."
        return None

    def cancel_issue(self, code, member_id):
        if code not in DESTINATIONS:
            return "That transfer destination is unavailable."
        at = self._now()
        if not any(row["user_id"] == member_id and expiry(row) > at for row in self.state["clans"][code]["pending"]):
            return f"You don't have a pending transfer request for {code}."
        return None

    async def _linked_accounts(self, member_id):
        links = await asyncio.to_thread(LinkFacade(self.bot.link_service).for_user, member_id)
        tags = [link["player_tag"] for link in links]
        profiles = {}
        for start in range(0, len(tags), MAX_SELECTORS):
            page = await self.bot.people_reads.account_summary(tags[start:start + MAX_SELECTORS])
            profiles.update((row["player_tag"], row) for row in page["rows"])
        codes = {tag: code for code, tag in CLAN_TAGS.items()}
        return tuple(
            TransferAccount(
                tag, profiles[tag]["player_name"] or link["player_name_last_seen"] or tag,
                profiles[tag]["townHallLevel"] or 0,
                codes.get((profiles[tag]["clan"] or {}).get("tag"), link["last_seen_clan_code"] or ""),
            ) for tag, link in zip(tags, links)
        )

    async def _fetch_roster(self, code, *, fresh=True):
        response = await self.bot.clash_client.get(
            f"/clans/{encode_clash_tag(CLAN_TAGS[code])}", fresh=fresh, attempts=1,
        )
        clan = response.payload_object if response.ok else None
        if clan is None or not isinstance(clan.get("memberList"), list) or type(clan.get("members")) is not int:
            self.logger.warning("Could not read Clash members for transfer destination %s", code)
            return None
        tags = frozenset(normalize_player_tag(member.get("tag")) for member in clan["memberList"]
                         if isinstance(member, dict))
        if None in tags or len(tags) != len(clan["memberList"]):
            self.logger.warning("Invalid Clash members for transfer destination %s", code)
            return None
        badges = clan.get("badgeUrls")
        badge_url = badges.get("small") if isinstance(badges, dict) else None
        return ClanRoster(tags, clan["members"], clan.get("name"), badge_url)

    async def select_accounts(self, code, member_id, requested=()):
        issue = self.request_issue(code)
        if issue:
            return TransferSelection(reply=issue)
        linked = await self._linked_accounts(member_id)
        roster = await self._fetch_roster(code)
        if not linked:
            return TransferSelection(reply=NO_ACCOUNTS)
        if roster is None:
            return TransferSelection(reply=CLASH_UNAVAILABLE)
        choices = tuple(account for account in linked if account.player_tag not in roster.members)
        if not choices:
            reply = (f"{bold_name(linked[0].player_name)} is already in {code}." if len(linked) == 1
                     else f"All your linked Clash accounts are already in {code}.")
            return TransferSelection(reply=reply)
        if not requested:
            if len(choices) > 1:
                return TransferSelection(choices=choices)
            return TransferSelection(accounts=choices, roster=roster)
        selected, already_in = {}, {}
        for value in requested:
            tag = normalize_player_tag(value)
            matches = [account for account in linked if account.player_tag == tag]
            if not matches:
                matches = [account for account in linked if account.player_name.casefold() == value.casefold()]
            if len(matches) != 1:
                return TransferSelection(choices=choices)
            account = matches[0]
            if account.player_tag in roster.members:
                already_in[account.player_tag] = account
            else:
                selected[account.player_tag] = account
        if not selected:
            return TransferSelection(reply="\n".join(
                f"{bold_name(account.player_name)} is already in {code}." for account in already_in.values()
            ))
        return TransferSelection(accounts=tuple(selected.values()), roster=roster)

    @staticmethod
    def _last_ping(clan):
        value = clan["last_ping_at"]
        return datetime.fromisoformat(value) if value else None

    @staticmethod
    def _ping_due(last_ping, at):
        return last_ping is None or at - last_ping >= PING_INTERVAL

    async def will_ping(self, code):
        return self._ping_due(self._last_ping(self.state["clans"][code]), self._now())

    async def request_transfer(self, code, member_id, *, requested=(), via="command", expected_ping=None):
        async with self.lock:
            selection = await self.select_accounts(code, member_id, requested)
            if not selection.accounts:
                return selection
            return await finish_on_cancel(self._request(
                code, member_id, selection, via=via, expected_ping=expected_ping,
            ))

    async def _request(self, code, member_id, selection, *, via, expected_ping):
        at = self._now()
        clan = self.state["clans"][code]
        accounts, roster = selection.accounts, selection.roster
        pending, events = self._reconcile(code, clan["pending"], roster, at)
        waiting = {row["player_tag"] for row in pending}
        added = []
        for account in accounts:
            if account.player_tag in waiting:
                continue
            created = at + timedelta(microseconds=len(added))
            entry = {
                "user_id": member_id, "player_tag": account.player_tag, "player_name": account.player_name,
                "townhall": account.townhall, "created_at": created.isoformat(),
            }
            added.append(entry)
            events.append(request_event("transfer_requested", code, entry, created, via=via, actor_id=member_id))

        last_ping = self._last_ping(clan)
        try:
            post = await self._get_post(clan)
            ping = expected_ping is not False and self._ping_due(last_ping, at)
            updates = await self._publish(code, post, pending + added, clan, roster=roster, ping=ping)
        except (discord.HTTPException, TransferPostTooLong):
            self.logger.exception("Could not publish transfer post for %s", code)
            return TransferSelection(reply=DEFAULT_FAILURE_MESSAGE)
        if ping:
            last_ping = at
            updates["last_ping_at"] = at.isoformat()

        removed = {(row["user_id"], row["created_at"]) for row in clan["pending"] if row not in pending}
        new_tags = {row["player_tag"] for row in added}
        moved_from = []

        def save(clans):
            dest = clans[code]
            dest["pending"] = [row for row in dest["pending"]
                               if (row["user_id"], row["created_at"]) not in removed] + added
            dest.update(updates)
            for other, state in clans.items():
                if other == code:
                    continue
                moved = [row for row in state["pending"] if row["player_tag"] in new_tags]
                if moved:
                    moved_from.append(other)
                    state["pending"] = [row for row in state["pending"] if row not in moved]
                    events.extend(request_event("transfer_cancelled", other, row, at, via=via, actor_id=member_id)
                                  for row in moved)
            return events

        await self.state_store.change(save)
        if ping and post is not None:
            try:
                await self._delete_post(post)
            except discord.HTTPException:
                self.logger.exception("Could not remove previous transfer post for %s", code)
        for other in moved_from:
            await self._refresh_post(other)
        reply_accounts = (tuple(account for account in accounts if account.player_tag in new_tags)
                          if added and not ping else accounts)
        return TransferSelection(
            reply=request_reply(code, reply_accounts, pinged=ping, last_ping=last_ping, added=bool(added)),
            submitted=True,
        )

    @staticmethod
    def _reconcile(code, pending, roster, at):
        waiting, events = [], []
        for row in pending:
            expires = expiry(row)
            if expires <= at:
                events.append(request_event("transfer_expired", code, row, expires))
            elif row["player_tag"] in roster.members:
                events.append(request_event("transfer_completed", code, row, at))
            else:
                waiting.append(row)
        return waiting, events

    async def cancel_transfer(self, code, member_id, *, via="command"):
        async with self.lock:
            issue = self.cancel_issue(code, member_id)
            if issue:
                return issue
            return await finish_on_cancel(self._cancel(code, member_id, via=via))

    async def _cancel(self, code, member_id, *, via):
        at = self._now()
        clan = self.state["clans"][code]
        pending = [row for row in clan["pending"] if row["user_id"] != member_id]
        try:
            updates = await self._publish(code, await self._get_post(clan), pending, clan)
        except (discord.HTTPException, TransferPostTooLong):
            self.logger.exception("Could not publish transfer cancellation for %s", code)
            return DEFAULT_FAILURE_MESSAGE

        def save(clans):
            clan = clans[code]
            removed = [row for row in clan["pending"] if row["user_id"] == member_id]
            clan["pending"] = [row for row in clan["pending"] if row["user_id"] != member_id]
            clan.update(updates)
            return [
                request_event("transfer_expired", code, row, expiry(row)) if expiry(row) <= at
                else request_event("transfer_cancelled", code, row, at, via=via, actor_id=member_id)
                for row in removed
            ]

        await self.state_store.change(save)
        return f"Cancelled your request for {code}."

    async def check_waiting(self):
        async with self.lock:
            for code, clan in self.state["clans"].items():
                # A post left with nobody waiting still has to come down.
                if not clan["pending"] and not clan["message_id"]:
                    continue
                roster = await self._fetch_roster(code, fresh=False)
                if roster is not None:
                    await finish_on_cancel(self._check_clan(code, roster))

    async def _check_clan(self, code, roster):
        at = self._now()

        def save(clans):
            clan = clans[code]
            clan["pending"], events = self._reconcile(code, clan["pending"], roster, at)
            return events

        if any(expiry(row) <= at or row["player_tag"] in roster.members
               for row in self.state["clans"][code]["pending"]):
            await self.state_store.change(save)
        await self._refresh_post(code, roster=roster)

    async def _channel(self, channel_id):
        return self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)

    async def _get_post(self, clan):
        if not clan["message_id"]:
            return None
        try:
            channel = await self._channel(clan["channel_id"])
            return await channel.fetch_message(clan["message_id"])
        except discord.NotFound:
            return None

    @staticmethod
    async def _delete_post(post):
        try:
            await post.delete()
        except discord.NotFound:
            pass

    async def _thumbnail_file(self, embed):
        directory = self.bot.paths.avatar_directory

        def available_animations():
            return [name for name in WAIT_ANIMATIONS if (directory / name).is_file()]

        available = await asyncio.to_thread(available_animations)
        if not available:
            return None
        alternatives = [name for name in available if name != self._last_wait_animation]
        name = random.choice(alternatives or available)
        self._last_wait_animation = name
        try:
            data = await asyncio.to_thread((directory / name).read_bytes)
        except OSError:
            return None
        embed.set_thumbnail(url=f"attachment://{name}")
        return discord.File(BytesIO(data), filename=name)

    async def _edit_post(self, post, content, embed):
        previous = post.embeds[0] if len(post.embeds) == 1 else None
        thumbnail_url = previous.thumbnail.url if previous is not None else None
        filename = (thumbnail_url or "").partition("?")[0].rsplit("/", 1)[-1]
        edit_options = {}
        if filename in WAIT_ANIMATIONS:
            embed.set_thumbnail(url=f"attachment://{filename}")
        else:
            picture = await self._thumbnail_file(embed)
            if picture is not None:
                edit_options["attachments"] = [picture]
        if previous is not None and previous.title == embed.title:
            if (post.content == content and previous.fields == embed.fields and previous.colour == embed.colour
                    and previous.author.name == embed.author.name and previous.author.url == embed.author.url
                    and previous.author.icon_url == embed.author.icon_url
                    and bool(thumbnail_url) == bool(embed.thumbnail.url) and not edit_options):
                return
        await post.edit(content=content, embed=embed, allowed_mentions=discord.AllowedMentions.none(), **edit_options)

    async def _publish(self, code, post, pending, clan, *, roster=None, ping=False):
        if not pending:
            if post is not None:
                await self._delete_post(post)
            return {
                "channel_id": None, "message_id": None, "member_count": None,
                "clan_name": None, "clan_badge_url": None, "post_accounts": None, "post_updated_at": None,
            }
        if roster is None and not clan.get("clan_name"):
            # An older saved post may need its first embed before the loop has read its roster.
            roster = await self._fetch_roster(code, fresh=False)
        count = roster.count if roster is not None else clan["member_count"]
        clan_name = roster.name if roster is not None else clan.get("clan_name")
        badge_url = roster.badge_url if roster is not None else clan.get("clan_badge_url")

        channel_id, role_id = DESTINATIONS[code]
        content = waiting_content(code, pending, role_id=role_id)
        townhalls = await self.townhall_emojis.get()
        catalog = await get_application_emoji_provider(self.bot).get(required_names=("Clock",))
        clock = catalog.get("Clock") or "🕒"
        now = int(self._now().timestamp())
        # Compare account data so refreshing an emoji or clan badge preserves the time.
        accounts = [(row["player_tag"], row["player_name"], row["townhall"]) for row in pending]
        account_digest = sha256(json.dumps(accounts).encode()).hexdigest()
        updates = {
            "channel_id": channel_id, "member_count": count, "clan_name": clan_name,
            "clan_badge_url": badge_url, "post_accounts": account_digest,
        }

        def embed_at(updated_at):
            return waiting_embed(code, pending, count=count, clan_name=clan_name, badge_url=badge_url,
                                 townhall_emojis=townhalls.levels, clock_emoji=clock, updated_at=updated_at)

        if post is not None and not ping:
            updated_at = clan.get("post_updated_at")
            if updated_at is None or count != clan["member_count"] or account_digest != clan.get("post_accounts"):
                updated_at = now
            try:
                await self._edit_post(post, content, embed_at(updated_at))
                return updates | {"message_id": post.id, "post_updated_at": updated_at}
            except discord.NotFound:
                pass
        mentions = discord.AllowedMentions.none()
        if ping:
            mentions.roles = [discord.Object(id=role_id)]
        channel = await self._channel(channel_id)
        embed = embed_at(now)
        picture = await self._thumbnail_file(embed)
        post = await channel.send(content, embed=embed, file=picture, view=WaitingView(code), allowed_mentions=mentions)
        return updates | {"message_id": post.id, "post_updated_at": now}

    async def _refresh_post(self, code, *, roster=None):
        clan = self.state["clans"][code]
        try:
            post = await self._get_post(clan)
            updates = await self._publish(code, post, clan["pending"], clan, roster=roster)
        except (discord.HTTPException, TransferPostTooLong):
            self.logger.exception("Could not refresh transfer post for %s", code)
            return
        if any(clan.get(key) != value for key, value in updates.items()):
            def save(clans):
                clans[code].update(updates)
                return []
            await self.state_store.change(save)

    async def refresh_after_deletion(self, member_id):
        async with self.lock:
            before = self.state["clans"]
            await self.state_store.refresh()
            for code, clan in before.items():
                if clan["pending"] != self.state["clans"][code]["pending"]:
                    await self._refresh_post(code)
