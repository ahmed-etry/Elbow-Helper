"""Collect family-record facts used by features and the agent through shared reads."""

import asyncio
from datetime import datetime
import logging
import traceback

import discord
from discord.ext import commands

from elbow_helper.domain.player_tags import encode_clash_tag
from elbow_helper.infrastructure.clash import ClashClient
from elbow_helper.data.store import FamilyStore, now_us
from elbow_helper.data.store.clans import collect_clans
from elbow_helper.data.store.people import observe_discord, observe_messages
from elbow_helper.data.store.players import collect_player, due_accounts, players_due
from elbow_helper.data.store.source_state import COLLECTORS as SOURCE_COLLECTORS
from elbow_helper.data.store.sources import due_sources
from .demand import ProfileDemand
from .wars import collect_pass, due_jobs
from .sources import collect_sources


LOGGER = logging.getLogger(__name__)
# Nine clan profiles x 96 polls = 864 logical GETs/day before
# shared Cache-Control reuse. Player profiles add 279 x 24 = 6,696 logical
# GETs/day at that population; outside linked accounts add 24 each.
CLAN_INTERVAL_SECONDS = 15 * 60
PLAYER_INTERVAL_SECONDS = 60 * 60
DISCORD_INTERVAL_SECONDS = 24 * 60 * 60
# Members' last messages are held in memory and saved together this often.
MESSAGE_SAVE_SECONDS = 5 * 60
SCHEDULE_CHECK_SECONDS = 30
# Stands for the whole collector in the failures it is known to have, next to its items.
RUN_KEY = ("collector", "")
LISTED_ITEMS = 5


def _described(failures) -> str:
    """Name a few failing items and how each fails; `failures` maps (kind, scope) to the reason."""
    named = [f"{kind} {scope}".strip() + f" ({how})" for (kind, scope), how in failures.items()]
    return ", ".join(named[:LISTED_ITEMS]) + (f", and {len(named) - LISTED_ITEMS} more" if len(named) > LISTED_ITEMS else "")


def _described_causes(causes, failures) -> str:
    """One traceback per distinct cause, with how many items had it.

    Items fail the same way together (an unreachable API fails every account), so a cause is the
    exception type, its message and the line that raised it, not each item's own traceback.
    """
    groups = {}
    for key, cause in causes:
        if key not in failures and RUN_KEY not in failures:
            continue
        raised_at = traceback.extract_tb(cause.__traceback__)[-1:]
        signature = (type(cause), str(cause), tuple((frame.filename, frame.lineno) for frame in raised_at))
        first, count = groups.get(signature, (cause, 0))
        groups[signature] = (first, count + 1)
    return "".join(
        "\n" + "".join(traceback.format_exception(first)).rstrip()
        + (f"\n(same failure for {count} items)" if count > 1 else "")
        for first, count in groups.values())


def _timestamp(value: datetime | None) -> int | None:
    return int(value.timestamp() * 1_000_000) if value is not None else None


def _member_row(member) -> dict:
    # Copy gateway metadata only. Never accept message objects or content.
    return {
        "id": member.id, "username": member.name, "display_name": member.display_name,
        "nick": member.nick, "bot": member.bot, "joined_at": _timestamp(member.joined_at),
        "roles": [role.id for role in member.roles if role.id != member.guild.id],
    }


class FamilyCollectors(commands.Cog):
    """Own schedules and gateway listeners; contain every collection failure."""

    def __init__(self, bot, store: FamilyStore, clash_client: ClashClient, clans):
        self.bot = bot
        self.store = store
        self.clash_client = clash_client
        self.clans = tuple(clans)
        self._tasks: list[asyncio.Task] = []
        self._discord_lock = asyncio.Lock()
        self._clan_lock = asyncio.Lock()
        self._player_lock = asyncio.Lock()
        self._war_lock = asyncio.Lock()
        self._source_locks = {name: asyncio.Lock() for name in SOURCE_COLLECTORS}
        # What each collector is known to be failing at: {collector: {(kind, scope): how}}.
        self._failing = {}
        self._causes = {}
        self._closing = False
        # Member ID to (time, channel ID) of their newest message not saved yet.
        self._messages = {}
        # Features ask here for player and clan profiles instead of calling Clash themselves.
        self.profiles = ProfileDemand(self)

    async def cog_load(self):
        try:
            await self.store.initialize()
        except Exception:
            # An unavailable database cannot truthfully hold a failed run.
            LOGGER.warning("Family record initialization failed; collectors will retry", exc_info=True)
        self._tasks = [
            asyncio.create_task(self._schedule("clans", CLAN_INTERVAL_SECONDS, self.collect_clans)),
            asyncio.create_task(self._schedule("players", PLAYER_INTERVAL_SECONDS, self.collect_players)),
            asyncio.create_task(self._schedule("wars", SCHEDULE_CHECK_SECONDS, self.collect_wars)),
            asyncio.create_task(self._schedule("discord", DISCORD_INTERVAL_SECONDS, self.scan_discord, startup=True)),
            asyncio.create_task(self._schedule("discord_messages", MESSAGE_SAVE_SECONDS, self.save_messages)),
        ]
        self._tasks.extend(asyncio.create_task(self._schedule(name, SCHEDULE_CHECK_SECONDS,
                            lambda name=name: collect_sources(self, name)))
                           for name in sorted(SOURCE_COLLECTORS))

    async def cog_unload(self):
        self._closing = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        await self.profiles.close()
        await self.save_messages()
        # Listener callbacks are dispatched as separate Discord tasks. Wait for
        # their in-flight transactions before allowing the client to close.
        async with self._discord_lock, self._clan_lock, self._player_lock, self._war_lock:
            for lock in self._source_locks.values():
                async with lock:
                    pass


    async def _schedule(self, name, seconds, collect, *, startup=False):
        await self.bot.boot_complete.wait()
        while not self._closing:
            try:
                due = (bool(await self.store.call(due_sources, name, self.clans, now_us())) if name in SOURCE_COLLECTORS else
                       bool(await self.store.call(due_jobs, self.clans, now_us())) if name == "wars" else
                       await self.store.call(players_due, now_us()) if name == "players"
                       else await self.store.due(name, seconds, now_us()))
                if startup or due:
                    startup = False
                    await collect()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.warning("Family %s scheduling failed; will retry", name, exc_info=True)
            await asyncio.sleep(SCHEDULE_CHECK_SECONDS)

    def _note(self, collector, run, specs, error, problems, causes=()):
        # A failure warns when it starts and the collector logs once when it ends; a run that fails the same
        # way again is only a debug line. A new item failing, or an item failing another way, warns again.
        # `problems` is None when nothing failed. Only items polled in this run can recover; a run that
        # ended in an error says nothing about its items.
        known = self._failing.setdefault(collector, {})
        current = {RUN_KEY: error} if error else {
            (kind, scope): f"HTTP {status}" if status not in (None, 200) else code or "unknown"
            for kind, scope, status, code in problems or ()}
        polled = set() if error else {RUN_KEY, *specs}
        recovered = {key: known.pop(key) for key in [key for key in known if key in polled and key not in current]}
        started = {key: how for key, how in current.items() if known.get(key) != how}
        details = _described_causes(causes, started or current)
        if started:
            LOGGER.warning("Family %s collection failing (run=%s): %s%s", collector, run, _described(started), details)
        elif current:
            LOGGER.debug("Family %s collection still failing (run=%s): %s%s", collector, run, _described(current), details)
        if recovered:
            LOGGER.info("Family %s collection recovered (run=%s): %s", collector, run, _described(recovered))
        known.update(current)

    async def _run(self, collector, scope_kind, specs, operation):
        run = None
        error = None
        cancelled = False
        report = None
        causes = []
        try:
            run = await self.store.begin_run(collector, scope_kind, specs, now_us())
            self._causes[run] = causes
            await operation(run)
        except asyncio.CancelledError:
            error = "interrupted"
            cancelled = True
        except Exception as cause:
            error = "collector_error"
            causes.append((RUN_KEY, cause))
        finally:
            if run is not None:
                try:
                    report = await self.store.finish(run, error=error)
                except Exception as cause:
                    error = "store_unavailable"
                    causes.append((RUN_KEY, cause))
            problems = None
            if error is None and report and (report["failed"] or self._failing.get(collector)):
                try:
                    problems = await self.store.call(FamilyStore.problems, run)
                except Exception as cause:
                    # The items cannot be named; the failure is still reported, as the collector's.
                    error = "item_failure"
                    causes.append((RUN_KEY, cause))
            self._causes.pop(run, None)
            if error or problems or self._failing.get(collector):
                self._note(collector, run, specs, error, problems, causes)
        if cancelled:
            raise asyncio.CancelledError
        return report

    async def collect_clans(self):
        async with self._clan_lock:
            if self._closing:
                return
            specs = [(kind, clan.tag) for clan in self.clans for kind in ("clan_profile", "clan_roster")]
            wrote = False

            async def operation(run):
                nonlocal wrote
                # Sequential clans bound fanout and stay within the shared
                # client cache/limiter. Each profile includes its memberList;
                # the two validation items share that one fetch's diagnostics.
                # A failed clan does not abort its siblings.
                responses = []
                for index, clan in enumerate(self.clans):
                    await self.store.requested(run, index * 2)
                    await self.store.requested(run, index * 2 + 1)
                    try:
                        responses.append(await self.clash_client.get(f"/clans/{encode_clash_tag(clan.tag)}"))
                    except Exception as cause:
                        self._causes[run].append((("clan_profile", clan.tag), cause))
                        responses.append(None)
                    self.profiles.observed("clan", clan.tag, responses[-1])
                await self.store.call(collect_clans, run, self.clans, responses, now_us())
                wrote = True

            report = await self._run("clans", "family_clans", specs, operation)
            # Features that follow the clan record refresh once it has changed.
            dispatch = getattr(self.bot, "dispatch", None)
            if wrote and callable(dispatch):
                dispatch("family_clans_collected")
            return report

    async def collect_players(self):
        async with self._player_lock:
            if self._closing:
                return
            try:
                accounts = await self.store.call(due_accounts, now_us())
            except Exception:
                LOGGER.warning("Family players account list unavailable; will retry", exc_info=True)
                return
            specs = [("player_profile", row["player_tag"]) for row in accounts]

            async def operation(run):
                # Sequential fetches share the application's cache and limiter.
                # Commit each profile separately, with no network transaction.
                for ordinal, row in enumerate(accounts):
                    await self.store.requested(run, ordinal)
                    try:
                        response = await self.clash_client.get(f"/players/{encode_clash_tag(row['player_tag'])}")
                    except Exception as cause:
                        self._causes[run].append((("player_profile", row["player_tag"]), cause))
                        response = None
                    self.profiles.observed("player", row["player_tag"], response)
                    await self.store.call(collect_player, run, ordinal, row["id"], row["player_tag"], response, now_us())

            return await self._run("players", "family_and_linked_accounts", specs, operation)

    async def collect_wars(self):
        async with self._war_lock:
            if self._closing:
                return
            jobs = await self.store.call(due_jobs, self.clans, now_us())
            if not jobs:
                return
            specs = [(row["source_kind"], row["scope_id"]) for row in jobs]

            async def operation(run):
                await collect_pass(self, run, jobs)

            report = await self._run("wars", "family_wars_and_leagues", specs, operation)
            # War features may follow the record; they judge each check's freshness themselves.
            dispatch = getattr(self.bot, "dispatch", None)
            if callable(dispatch):
                dispatch("family_wars_collected")
            return report

    async def scan_discord(self):
        async with self._discord_lock:
            if self._closing:
                return
            scope = str(self.bot.guild_id)

            async def operation(run):
                await self.store.requested(run, 0)
                guild = self.bot.get_guild(self.bot.guild_id)
                if guild is None:
                    raise RuntimeError("guild_unavailable")
                rows = []
                complete = False
                before = guild.member_count
                try:
                    async for member in guild.fetch_members(limit=None):
                        rows.append(_member_row(member))
                    complete = type(before) is int and before == guild.member_count == len(rows)
                except (discord.HTTPException, OSError, ValueError) as cause:
                    # Completed pages remain positive observations. Missing
                    # pages never turn a scan into evidence of departure.
                    complete = False
                    self._causes[run].append((("discord_scan", scope), cause))
                await self.store.call(observe_discord, run, rows, now_us(), complete=complete, scope=scope)

            return await self._run("discord", "guild", [("discord_scan", scope)], operation)

    async def _gateway(self, member, kind):
        if member.guild.id != self.bot.guild_id or self._closing:
            return
        async with self._discord_lock:
            if self._closing:
                return

            async def operation(run):
                await self.store.requested(run, 0)
                await self.store.call(
                    observe_discord, run, [] if kind == "leave" else [_member_row(member)], now_us(),
                    basis=f"gateway_{kind}", departed_id=member.id if kind == "leave" else None,
                    scope=str(self.bot.guild_id),
                )

            return await self._run("discord_event", "member", [(f"discord_{kind}", str(member.id))], operation)

    async def save_messages(self):
        """Save the held last-message times; a failed save keeps them for the next one."""
        async with self._discord_lock:
            if not self._messages:
                return None
            held, self._messages = self._messages, {}
            rows = [(member_id, at, channel_id) for member_id, (at, channel_id) in sorted(held.items())]

            async def operation(run):
                await self.store.requested(run, 0)
                await self.store.call(observe_messages, run, rows, now_us())

            report = None
            try:
                report = await self._run("discord_messages", "guild",
                                         [("discord_messages", str(self.bot.guild_id))], operation)
            finally:
                if report is None or report["status"] != "ok":
                    for member_id, value in held.items():
                        newer = self._messages.get(member_id)
                        if newer is None or newer[0] < value[0]:
                            self._messages[member_id] = value
            return report

    @commands.Cog.listener()
    async def on_message(self, message):
        # Who wrote, where and when; never the message, its text or attachments.
        guild = message.guild
        if guild is None or guild.id != self.bot.guild_id or message.author.bot:
            return
        at = _timestamp(message.created_at)
        held = self._messages.get(message.author.id)
        if at and (held is None or at >= held[0]):
            self._messages[message.author.id] = (at, message.channel.id)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self._gateway(member, "join")

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload):
        if payload.guild_id == self.bot.guild_id:
            # Raw removal also covers a member absent from the local cache.
            from types import SimpleNamespace
            await self._gateway(SimpleNamespace(id=payload.user.id, guild=SimpleNamespace(id=payload.guild_id)), "leave")

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        await self._gateway(after, "update")

    @commands.Cog.listener()
    async def on_user_update(self, before, after):
        guild = self.bot.get_guild(self.bot.guild_id)
        member = guild.get_member(after.id) if guild is not None else None
        if member is not None:
            await self._gateway(member, "update")
