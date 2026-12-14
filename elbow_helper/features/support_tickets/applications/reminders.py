"""Application invitations, reminders and follow-up lifecycle."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time

import discord

from elbow_helper.configuration.channels import (
    CO_ROOM_CHANNEL,
    SENATE_CHANNEL,
    SUPPORT_TICKET_CATEGORY,
    TOWN_SQUARE_CHANNEL,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import CO_LEADER_ROLE_ID, CORE
from elbow_helper.data.events import finish_on_cancel

from .access import (
    CASE_KINDS,
    DONE_STAGES,
    REVIEW_STAGES,
    SCOPES,
    _already_in_role,
    _can_post,
    _candidacy_ended,
    _home,
    _label,
    _needs_ticket,
    _owner_can_write,
)
from .invitations import (
    invitation_applicants,
    invitation_ids,
    invitation_text,
    save_invitation_ids,
    waiting_summaries,
)
from .presentation import BRAND, NO_MENTIONS, _embed, _field, _long, _notice, _wrap
from .roles import APPROVERS, CWL, _ids, helpers
from .views import IntroView, ListView, _application_dm_view, _application_notice_view

LOGGER = logging.getLogger(__name__)

DAY = 86400
ESCALATE_AFTER = 2 * DAY
ALERT_GAP = 5 * DAY
TICK_SECONDS = 300
INVITATION_FIELD = "Waiting for help"


class ApplicationReminderMixin:
    def _pinned_post(self, room: int) -> str:
        """Link an intro known to be pinned in this process, otherwise name it plainly."""
        urls = getattr(self, "_intro_post_urls", {})
        url = urls.get(room)
        return f"[pinned post]({url})" if url else "pinned post"

    async def _delete_notice(self, message_id: int) -> None:
        for room in SCOPES:
            channel = self.bot.get_channel(room)
            if channel is None:
                continue
            try:
                await channel.get_partial_message(message_id).delete()
                return
            except discord.NotFound:
                continue
            except discord.HTTPException:
                LOGGER.warning("Could not remove a notice in %s", room, exc_info=True)

    def _day7_targets(self, guild: discord.Guild, row: dict) -> list[int]:
        """Reach eligible Co-Leaders or Core, checking ticket access only for an open application."""
        room = guild.get_channel(CO_ROOM_CHANNEL)

        def eligible(role_ids):
            found = {
                member.id for role_id in role_ids if (role := guild.get_role(role_id)) is not None
                for member in role.members
                if not member.bot and member.id != row["applicant"] and _ids(member) & helpers(row["kind"])
                and room is not None and room.permissions_for(member).view_channel
                and self._seen(guild, member, row, "co")
            }
            return sorted(found)
        return eligible((CO_LEADER_ROLE_ID,)) or eligible(CORE)

    async def _sync_notice(self, row: dict, repost: bool = False) -> dict:
        spec = _notice(row)
        changed = False
        if row["notice"] and (spec is None or repost):
            await self._delete_notice(row["notice"])
            row, changed = {**row, "notice": 0}, True
        if spec is not None:
            room, text, roles, label = spec
            channel = self.bot.get_channel(room)
            if isinstance(channel, discord.TextChannel) and channel.guild.me and _can_post(channel, channel.guild.me):
                users = self._day7_targets(channel.guild, row) if repost and (
                    row["kind"] in CASE_KINDS and room == CO_ROOM_CHANNEL
                    and row["stage"] in ("open", "intern", "candidate") and row["reminded"]
                ) else []
                if repost and (roles or users):
                    queue = getattr(self, "_pending_invitation_pings", None)
                    if queue is None:
                        queue = self._pending_invitation_pings = {}
                    entry = queue.setdefault(room, {"roles": set(), "users": set()})
                    entry["roles"].update(roles)
                    entry["users"].update(users)
                if row["notice"]:
                    await self._delete_notice(row["notice"])
                    row, changed = {**row, "notice": 0}, True
        if changed:
            await self.development.save(row, expected_rev=row["rev"])
        await self._invitation_changed()
        return row

    async def _ensure_intro(
        self, room: int, embed: discord.Embed, view: discord.ui.View, old_titles: tuple[str, ...] = (),
    ) -> None:
        waiting = getattr(self, "_waiting_summaries", {}).get(room)
        if waiting:
            _field(embed, INVITATION_FIELD, waiting)
        channel = self.bot.get_channel(room)
        me = channel.guild.me if isinstance(channel, discord.TextChannel) else None
        if me is None or not _can_post(channel, me):
            return

        titles = {embed.title, *old_titles}

        def ours(message):
            return message.author.id == me.id and any(
                old.title in titles and old.author.name == BRAND for old in message.embeds
            )

        def shape(item):
            return item.title, item.description, [(field.name, field.value) for field in item.fields]
        cache = getattr(self, "_intro_posts", None)
        if cache is None:
            cache = self._intro_posts = {}
        found, pinned = cache.get(room), room in cache
        if found is None:
            async for message in channel.pins(limit=50):
                if ours(message):
                    found, pinned = message, True
                    break
        if found is None:
            async for message in channel.history(limit=50):
                if ours(message):
                    found = message
                    break
        if found is None:
            found = await channel.send(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
        elif shape(found.embeds[0]) != shape(embed):
            found = await found.edit(embed=embed, view=view)
        if not pinned:
            try:
                await found.pin()
                pinned = True
            except discord.HTTPException:
                LOGGER.warning("Could not pin the intro in %s", room, exc_info=True)
        urls = getattr(self, "_intro_post_urls", None)
        if urls is None:
            urls = self._intro_post_urls = {}
        if pinned:
            urls[room] = found.jump_url
        else:
            urls.pop(room, None)
        cache = getattr(self, "_intro_posts", None)
        if cache is None:
            cache = self._intro_posts = {}
        cache[room] = found

    async def _reconcile_invitations(self, *, refresh: bool = False) -> None:
        rows = await self.development.list()
        if not getattr(self, "_invitation_migrated", False):
            for row in rows:
                if not row.get("notice") or _notice(row) is None:
                    continue
                await self._delete_notice(row["notice"])
                updated = {**row, "notice": 0, "rev": row["rev"] + 1}
                await self.development.save(updated, expected_rev=row["rev"])
            self._invitation_migrated = True
            rows = await self.development.list()
        self._waiting_summaries = waiting_summaries(rows)
        room_messages = await invitation_ids(self.bot.workflow_events)
        original_room_messages = dict(room_messages)
        pings = getattr(self, "_pending_invitation_pings", {})
        cache = getattr(self, "_room_invitation_posts", None)
        if cache is None:
            cache = self._room_invitation_posts = {}
        labels = {
            TOWN_SQUARE_CHANNEL: "Internships",
            CO_ROOM_CHANNEL: "Applications",
            SENATE_CHANNEL: "Reviews",
        }
        for room, waiting in self._waiting_summaries.items():
            try:
                channel = self.bot.get_channel(room)
                if not isinstance(channel, discord.TextChannel):
                    continue
                message_id = room_messages.get(str(room))
                message = cache.get(room)
                if message is None and message_id:
                    try:
                        message = await channel.fetch_message(message_id)
                    except discord.NotFound:
                        room_messages.pop(str(room), None)
                if not waiting:
                    if message is not None:
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
                    room_messages.pop(str(room), None)
                    cache.pop(room, None)
                    pings.pop(room, None)
                    continue

                entry = pings.get(room, {"roles": set(), "users": set()})
                applicant_ids = invitation_applicants(rows, room)
                entry["users"].difference_update(applicant_ids)
                ping_users = entry["users"]
                if not entry["roles"] and not ping_users:
                    pings.pop(room, None)
                has_pings = bool(entry["roles"] or ping_users)
                mentions = " ".join([*(f"<@&{role}>" for role in sorted(entry["roles"])),
                                     *(f"<@{user}>" for user in sorted(ping_users))])
                waiting = invitation_text(rows, room, waiting, mentions)
                replace = message is None or has_pings
                if not replace and refresh and time.time() - discord.utils.snowflake_time(message.id).timestamp() >= DAY:
                    newer = [item async for item in channel.history(
                        limit=20, after=discord.Object(id=message.id), oldest_first=False,
                    )]
                    replace = replace or len(newer) >= 20

                if replace:
                    allowed = discord.AllowedMentions(
                        roles=[discord.Object(id=role) for role in entry["roles"]],
                        users=[discord.Object(id=user) for user in ping_users],
                    ) if has_pings else NO_MENTIONS
                    replacement = await channel.send(
                        (mentions + "\n" + waiting).strip(), view=ListView(self, labels[room]),
                        allowed_mentions=allowed,
                    )
                    pings.pop(room, None)
                    room_messages[str(room)] = replacement.id
                    cache[room] = replacement
                    if message is not None:
                        try:
                            await message.delete()
                        except discord.NotFound:
                            pass
                else:
                    content = message.content
                    first_line, separator, body = content.partition("\n")
                    if separator and re.fullmatch(r"<@&?\d+>(?: <@&?\d+>)*", first_line):
                        content = body
                    stale_summary = content != waiting
                    if stale_summary:
                        message = await message.edit(
                            content=waiting, view=ListView(self, labels[room]), allowed_mentions=NO_MENTIONS,
                        )
                    cache[room] = message
                    if room_messages.get(str(room)) != message.id:
                        room_messages[str(room)] = message.id
            except discord.HTTPException:
                LOGGER.warning("Could not update application invitations in %s", room, exc_info=True)
        if room_messages != original_room_messages:
            await save_invitation_ids(self.bot.workflow_events, room_messages)
        specs = getattr(self, "_intro_specs", {})
        for room, (embed, view, titles) in specs.items():
            try:
                await self._ensure_intro(room, copy.deepcopy(embed), view, titles)
            except discord.HTTPException:
                LOGGER.warning("Could not refresh the intro in %s", room, exc_info=True)

    async def _invitation_changed(self) -> None:
        if getattr(self, "_invitation_batch", False) or not getattr(self, "_intro_specs", None):
            return
        try:
            await self._reconcile_invitations()
        except discord.HTTPException:
            LOGGER.warning("Could not update application invitations", exc_info=True)

    async def dev_run(self) -> None:
        await self.bot.wait_until_ready()
        try:
            blank, clock = await self._icons()
        except discord.HTTPException:
            LOGGER.warning("Could not read the intro emojis", exc_info=True)
            blank, clock = None, None
        town = _embed("Town Square", "Share ideas and ask questions here.")
        _field(town, "Internships", _long(
            "🎓", "Already an Intern or Senior? Press **Internships** to check your progress or help with your specialisation.", blank,
        ))
        _field(town, "Roles", "💼 See what each specialisation does.")
        _field(town, "Structure", "🧬 See how leadership is organised.")
        reviews = _embed("Applications & Reviews", "Press **Applications** to see who needs help.")
        intro = _long("💬", "Talk to applicants about what they’d like to take on.", blank)
        _field(reviews, "Leadership", f"{intro}\n​")
        _field(reviews, "CWL Helpers", "🏅 Talk to applicants and help them get started.")
        _field(reviews, "Internship Reviews", "🎓 Approval requests for interns.")
        waiting = "Internship applications appear here after a week unclaimed."
        _field(reviews, "Still Waiting", _long(clock, waiting, blank) if clock else "\n".join(_wrap(waiting)))
        senate = _embed("Leadership Reviews", "Press **Reviews** to see who’s waiting for a decision.", crest=False)
        _field(senate, "Candidacy", _long("📋", "Check the responsibilities, roles and first check-in.", blank))
        _field(senate, "Appointment", _long("🔑", "Read the assessment and check the roles before confirming.", blank))
        self._intro_specs = {
            TOWN_SQUARE_CHANNEL: (town, IntroView(self), ("Internships",)),
            CO_ROOM_CHANNEL: (reviews, ListView(self, "Applications"), ("Leadership Applications", "Co Room")),
            SENATE_CHANNEL: (senate, ListView(self, "Reviews"), ()),
        }
        while True:
            try:
                rows = await self.development.list()
            except Exception:
                LOGGER.warning("Could not load follow-ups", exc_info=True)
                rows = []
            try:
                async with self._dev_lock:
                    self._invitation_batch = True
                    try:
                        for row in rows:
                            try:
                                current = await self._row(row["key"])
                                if current is not None:
                                    await self._tick(current, int(time.time()))
                            except Exception:
                                LOGGER.warning("Follow-up check failed for %s", row["key"], exc_info=True)
                    finally:
                        self._invitation_batch = False
                    try:
                        await self._reconcile_invitations(refresh=True)
                    except discord.HTTPException:
                        LOGGER.warning("Could not update application invitations", exc_info=True)
            except Exception:
                LOGGER.warning("Follow-up batch failed", exc_info=True)
            await asyncio.sleep(TICK_SECONDS)

    async def _member(self, guild: discord.Guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound:
            return None

    async def _handler_lost(self, guild: discord.Guild, row: dict) -> bool:
        """The handler left, lost the role, or can no longer read the ticket they were following."""
        handler = await self._member(guild, row["handler"])
        if handler is None or not _ids(handler) & (helpers(row["kind"]) | APPROVERS):
            return True
        return _needs_ticket(row) and self._open_ticket(guild, row, handler) is None

    async def _hand_back(self, row: dict, now: int) -> dict:
        """Relist the work, keeping an intern's role and agreed task for the next mentor."""
        if row["kind"] in CASE_KINDS:
            stage = "open" if row["stage"] == "claimed" else row["stage"]
            return await self._commit(
                row, True, stage=stage, handler=0, due=now + ESCALATE_AFTER, release_at=0, reminded=0,
            )
        stage = "open" if row["stage"] == "claimed" else "intern"
        return await self._commit(
            row, True, stage=stage, handler=0, due=now + ESCALATE_AFTER, release_at=0,
            reminded=0, assessment="", reason="",
        )

    async def _overdue(self, row: dict, now: int) -> None:
        # Preserve the date the mentor chose. Start the grace period when a reminder is delivered.
        release = row.get("release_at", 0)
        if release and now >= release:
            await self._hand_back(row, now)
            return
        if release and (row["reminded"] == 2 or now < release - DAY):
            return
        kind = row["kind"]
        if row["stage"] == "claimed":
            action = "If you're still talking, press **Remind me** to set a new date."
            outcome = "I'll put the application back up for someone else"
        elif row["stage"] == "candidate":
            action = "If they need more time, press **Extend candidacy**."
            outcome = "I'll ask someone else to follow up"
        else:
            action = "If you need more time, press **Extend internship**."
            outcome = "I’ll ask someone else to help"
        deadline = release or now + ALERT_GAP
        sent = await self._dm(
            row["handler"],
            f"Please check in with <@{row['applicant']}> about their {_label(kind)}. "
            f"{action} Without an update, {outcome} <t:{deadline}:R>.", row,
        )
        used_room_notice = False
        if not sent:
            row = await self._post_handler_reminder(
                row, deadline, 2 if release else 1,
            )
            if row is None:
                return
            used_room_notice = True
        # Start the hand-back window only after the handler has received a usable reminder.
        if not used_room_notice:
            await self._commit(row, release_at=deadline, reminded=2 if release else 1)

    async def _post_handler_reminder(self, row: dict, deadline: int, reminded: int) -> dict | None:
        """Post a private-to-the-handler entry point when their DM is closed."""
        guild = self.bot.get_guild(GUILD_ID)
        channel = self.bot.get_channel(_home(row["kind"]))
        if (
            guild is None or not isinstance(channel, discord.TextChannel) or channel.guild.me is None
            or not _can_post(channel, channel.guild.me) or _notice(row) is not None
        ):
            return None
        handler = guild.get_member(row["handler"])
        if handler is None:
            try:
                handler = await guild.fetch_member(row["handler"])
            except discord.NotFound:
                return None
        if not self._dm_application_visible(guild, handler, row):
            return None
        old_notice = row["notice"]
        try:
            message = await channel.send(
                f"<@{row['handler']}>, you have a check-in due. Press **Open application** to follow up.",
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=[discord.Object(id=row["handler"])], roles=False, replied_user=False,
                ),
                view=_application_notice_view(row["handler"]),
            )
            updated = {
                **row, "notice": message.id, "release_at": deadline, "reminded": reminded,
                "rev": row["rev"] + 1,
            }
            await self.development.save(updated, expected_rev=row["rev"])
        except (discord.HTTPException, ValueError):
            if "message" in locals():
                await self._delete_notice(message.id)
            LOGGER.info("Could not post a handler reminder in %s", channel.id, exc_info=True)
            return None
        if old_notice:
            await self._delete_notice(old_notice)
        return updated

    async def _tick(self, row: dict, now: int) -> None:
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        stage = row["stage"]
        if stage == "accepted":
            member = await self._member(guild, row["applicant"])
            if _already_in_role(CWL, member):
                await finish_on_cancel(self._notify_helper(row))
            else:
                await self._commit(row, stage="finished")
            return
        if stage in DONE_STAGES:
            if row["notice"]:
                await self._sync_notice(row)
            return
        ticket_required = _needs_ticket(row)
        channel = guild.get_channel(row["channel"]) if ticket_required else None
        if ticket_required and (
            not isinstance(channel, discord.TextChannel) or channel.category_id != SUPPORT_TICKET_CATEGORY
        ):
            await self._close(row)
            return
        member = await self._member(guild, row["applicant"])
        if member is None:
            await self._close(row)
            return
        if ticket_required and not _owner_can_write(channel, member):
            await self._close(row)
            return
        if row["kind"] in CASE_KINDS and (_already_in_role(row["kind"], member) or _candidacy_ended(row, member)):
            await self._commit(row, stage="finished", due=0, release_at=0, reminded=0)
            return
        if stage in ("claimed", "intern", "candidate") and row["handler"]:
            if await self._handler_lost(guild, row):
                await self._hand_back(row, now)
            elif not row["due"]:
                await self._commit(row, due=now + ESCALATE_AFTER, reminded=0, release_at=0)
            elif row["due"] <= now:
                await self._overdue(row, now)
            return
        if stage in REVIEW_STAGES and row["handler"] and await self._handler_lost(guild, row):
            row = await self._commit(row, handler=0)
        # Unclaimed applications, mentor searches and pending approvals each get two nudges.
        if row["reminded"] < 2:
            if not row["due"]:
                await self._commit(row, due=now + ESCALATE_AFTER)
                return
            if row["due"] <= now:
                await self._commit(
                    row, True, reminded=row["reminded"] + 1,
                    due=now + ALERT_GAP if row["reminded"] == 0 else 0,
                )
                return

    async def _dm(self, user_id: int, text: str, application: dict | None = None) -> bool:
        user = self.bot.get_user(user_id)
        try:
            user = user or await self.bot.fetch_user(user_id)
            await user.send(text, allowed_mentions=NO_MENTIONS,
                            view=_application_dm_view(application, user_id) if application else None)
            return True
        except discord.HTTPException:
            LOGGER.info("Could not message %s", user_id)
            return False

    async def dev_channel_gone(self, channel_id: int) -> None:
        async with self._dev_lock:
            row = await self._row(str(channel_id))
            if row is not None and _needs_ticket(row):
                await self._close(row)

    async def dev_member_gone(self, member_id: int) -> None:
        async with self._dev_lock:
            for row in await self.development.list():
                if row["applicant"] == member_id:
                    await self._close(row)
                elif row["handler"] == member_id:
                    await self._hand_back(row, int(time.time()))
