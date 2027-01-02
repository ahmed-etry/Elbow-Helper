"""CWL signup reminders, roster announcement, and briefs."""

from __future__ import annotations

import asyncio

import json
import logging
import sqlite3
from datetime import datetime
from datetime import timedelta
from datetime import timezone as dt_timezone
from typing import Any
from typing import List
from typing import Optional

import discord
from elbow_helper.infrastructure.discord.application_emojis import loading_status
from discord import app_commands
from discord.ext import commands
from discord.ext import tasks
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import warn
from elbow_helper.infrastructure.discord.timezones import build_timezone_choices

from elbow_helper.configuration.channels import CLAN_CWL_INFO_CHANNELS
from elbow_helper.configuration.channels import CLAN_CWL_DISCUSSION_CHANNELS
from elbow_helper.configuration.channels import CWL_TRANSFERS
from elbow_helper.configuration.channels import CWL_SIGNUP
from elbow_helper.configuration.channels import EXTRA_WAR_SIGNUP, PORTAL_ROOM
from elbow_helper.configuration.clans import CLAN_CWL_ROLE_IDS
from elbow_helper.configuration.clans import CLAN_NAMES
from elbow_helper.configuration.roles import LEAD_CWL_ROLE_ID, NOT_IN_CWL_ROLE_ID
from elbow_helper.configuration.roles import LEAD
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.domain.cwl_season import scheduled_start
from elbow_helper.features.rosters.config import CWL_CLAN_ROSTER_IDS
from elbow_helper.infrastructure.time import resolve_timezone
from .helpers import wait_for_boot_complete
from .config import CWL_CLAN_TAGS
from .config import ROSTER_DEADLINE_MODES
from .config import SCHEDULER_STATE_FILE
from .helper_picks.selection import _pick_order
from .templates import CWL_BRIEF_ASSISTANCE
from .templates import CWL_BRIEF_DETAILS
from .templates import CWL_BRIEF_HELPERS
from .templates import CWL_BRIEF_NO_HELPERS
from .templates import CWL_BRIEF_ROTATIONS
from .templates import CWL_BRIEF_WAR_PLAN
from .templates import FIRST_REMINDER
from .templates import ROSTER_DELAYED_DEADLINE_SECTION
from .templates import ROSTER_SINGLE_DEADLINE_SECTION
from .templates import ROSTER_TEMPLATE
from .templates import SECOND_REMINDER_TEMPLATE
from .templates import SIGNUP_STATEMENT
from elbow_helper.infrastructure.persistence.documents import read_document as read_json, document_exists
from elbow_helper.infrastructure.persistence.documents import write_document as write_json_atomic


LOGGER = logging.getLogger(__name__)
timezone = dt_timezone
PENDING_ROSTER_HUB_LINK = "{CWL_TRANSFER_HUB_LINK}"
FIRST_BRIEF_SEASON = "2027-01"
CWL_RULES_TITLE = "Rules about attacking in CWL"
SIGNUP_ANNOUNCEMENT_GRACE = timedelta(minutes=10)


def render_cwl_brief(season, code, board_url, roster_url, rotations, helper_accounts):
    discussion = f"<#{CLAN_CWL_DISCUSSION_CHANNELS[code]}>"
    roster = f"[roster]({roster_url})" if roster_url else "roster"
    helpers = [
        f"<@{member_id}> ({', '.join(discord.utils.escape_markdown(name) for name in accounts)})"
        for member_id, accounts in helper_accounts.items()
    ]
    helper_section = ""
    assistance = CWL_BRIEF_NO_HELPERS
    if helpers:
        if len(helpers) == 1:
            line = f"Our helper this month is {helpers[0]}"
        else:
            line = f"Our helpers this month are {', '.join(helpers[:-1])} and {helpers[-1]}"
        helper_section = CWL_BRIEF_HELPERS.format(helper_line=line)
        assistance = CWL_BRIEF_ASSISTANCE
    war_plan = CWL_BRIEF_WAR_PLAN.format(
        month=f"{scheduled_start(season):%B}",
        cwl_role=f"<@&{CLAN_CWL_ROLE_IDS[code]}>",
        board_url=board_url,
    )
    details = CWL_BRIEF_DETAILS.format(
        rotations=CWL_BRIEF_ROTATIONS.format(roster=roster) if rotations else "",
        lead_role=f"<@&{LEAD_CWL_ROLE_ID}>",
        helpers=helper_section,
        assistance=assistance.format(discussion=discussion),
        transfers=f"<#{CWL_TRANSFERS}>",
    )
    return war_plan, details


def _signup_reminder_times(
    opens_at: datetime,
    closes_at: datetime,
) -> tuple[datetime | None, datetime | None]:
    final = closes_at - timedelta(days=2)
    if final <= opens_at:
        return None, None
    first = opens_at + timedelta(days=7)
    return (first if first < final else None), final


class CwlAnnouncementMixin:
    @commands.Cog.listener("on_cwl_started")
    @commands.Cog.listener("on_cwl_seasons_checked")
    async def _refresh_cwl_briefs(self, *_moment):
        if self._cwl_brief_lock.locked():
            return
        async with self._cwl_brief_lock:
            for code, tag in CWL_CLAN_TAGS.items():
                seasons = self._season_state["seasons"]
                season = max((
                    key for key, state in seasons.items()
                    if key >= FIRST_BRIEF_SEASON and "started" in state
                    and self._season_groups.get(key, {}).get(tag, {}).get("found_at") is not None
                ), default=None)
                if season is None:
                    continue
                state = seasons[season].get("briefs", {}).get(code, {})
                if state.get("complete") or state.get("retired"):
                    continue
                try:
                    await self._publish_cwl_brief(season, code, state)
                except (OSError, RuntimeError, sqlite3.Error, discord.HTTPException):
                    LOGGER.exception("Could not post CWL brief or rules for %s in %s", code, season)

    async def _remember_cwl_brief(self, season, code, **fields):
        def remember(seasons):
            entry = seasons[season].setdefault("briefs", {}).setdefault(code, {})
            entry.update(fields)
            return True

        await self._edit_season_state(remember)

    def _brief_helper_accounts(self, code, state, roster_tags):
        members = state.get("members", {})
        result = {}
        for member_id in _pick_order(members, state).get(code, ()):
            picked_tag, picked_name = members[member_id][code]
            accounts = self._helper_accounts.for_member(int(member_id))
            result[member_id] = (
                picked_name,
                *(account.player_name for account in accounts
                  if account.player_tag in roster_tags and account.player_tag != picked_tag),
            )
        return result

    async def _prepare_monthly_brief(self, season, code, channel):
        board = self.cwl_board_registry.get(code, {})
        if board.get("channel") != channel.id or not board.get("message"):
            return None
        group = await self.cwl_groups.group(code)
        if not group or group["season_key"] != season or not group["wars"]:
            return None
        team_size = group["wars"][0]["war"]["team_size"]
        roster = await self.cwl_groups.reads.cohort(CWL_CLAN_TAGS[code], season=season)
        if not team_size or not roster or len(roster["player_tags"]) < team_size:
            return None
        try:
            board_message = await channel.fetch_message(board["message"])
        except discord.NotFound:
            return None
        rotations = len(roster["player_tags"]) > team_size
        roster_url = None
        if rotations:
            posts = await self.roster_queries.posts(CWL_CLAN_ROSTER_IDS[code])
            for post in reversed(posts):
                if post.channel_id != channel.id:
                    continue
                try:
                    roster_message = await channel.fetch_message(post.message_id)
                except discord.NotFound:
                    continue
                roster_url = roster_message.jump_url
                break
        picks = await self._current_helper_picks(channel.guild, season)
        helpers = await asyncio.to_thread(self._brief_helper_accounts, code, picks, set(roster["player_tags"]))
        return render_cwl_brief(season, code, board_message.jump_url, roster_url, rotations, helpers)

    async def _find_brief_part(self, channel, content, after, *, before=None):
        async for message in channel.history(after=discord.Object(id=after), before=before, limit=None):
            if message.author.id == self.bot.user.id and message.content == content:
                return message
        return None

    async def _publish_cwl_brief(self, season, code, state):
        channel = await self._season_channel(CLAN_CWL_INFO_CHANNELS[code])
        if channel is None or channel.guild.me is None:
            return
        if not channel.permissions_for(channel.guild.me).read_message_history:
            LOGGER.warning("Could not read CWL info channel history for %s", code)
            return
        if not state:
            sections = await self._prepare_monthly_brief(season, code, channel)
            if sections is None:
                return
            # Keep the original text so a retry can find each part even if picks change.
            chunks = [chunk for section in sections for chunk in self._chunk_content(section)]
            state = {"after": discord.utils.time_snowflake(self._utc_now()), "channel": channel.id,
                     "chunks": chunks, "message_ids": []}
            await self._remember_cwl_brief(season, code, **state)
        if state["channel"] != channel.id:
            return
        message_ids = list(state["message_ids"])
        chunks = state["chunks"]
        for index, content in enumerate(chunks[len(message_ids):], start=len(message_ids)):
            after = message_ids[-1] if message_ids else state["after"]
            message = await self._find_brief_part(channel, content, after)
            if message is None:
                mentions = discord.AllowedMentions.none()
                if index == 0:
                    mentions.roles = [discord.Object(id=CLAN_CWL_ROLE_IDS[code])]
                message = await channel.send(
                    content, allowed_mentions=mentions, suppress_embeds=True,
                    nonce=f"{state['after']}-{index}",
                )
            message_ids.append(message.id)
            await self._remember_cwl_brief(
                season, code, message_ids=message_ids, chunks=[] if len(message_ids) == len(chunks) else chunks,
            )
        rules_done = await self._repost_cwl_rules(season, code, channel, state, message_ids[-1])
        await self._remove_previous_cwl_briefs(season, code, channel, message_ids[0])
        if rules_done:
            await self._remember_cwl_brief(season, code, complete=True)

    async def _find_cwl_rules(self, channel, *, after=None):
        async for message in channel.history(after=after, limit=None, oldest_first=False):
            if message.author.id == self.bot.user.id and any(embed.title == CWL_RULES_TITLE for embed in message.embeds):
                return message
        return None

    async def _repost_cwl_rules(self, season, code, channel, state, last_brief_id):
        source_id = state.get("rules_source_id")
        if source_id is None:
            source = await self._find_cwl_rules(channel)
            if source is None:
                return False
            source_id = source.id
            await self._remember_cwl_brief(season, code, rules_source_id=source_id)
        if not state.get("rules_id"):
            after = discord.Object(id=max(source_id, last_brief_id))
            copy = await self._find_cwl_rules(channel, after=after)
            if copy is None:
                try:
                    source = await channel.fetch_message(source_id)
                except discord.NotFound:
                    await self._remember_cwl_brief(season, code, rules_source_id=None)
                    return False
                copy = await channel.send(
                    source.content, embeds=source.embeds, allowed_mentions=discord.AllowedMentions.none(),
                    suppress_embeds=source.flags.suppress_embeds, nonce=f"rules-{last_brief_id}",
                )
            await self._remember_cwl_brief(season, code, rules_id=copy.id)
        await self._delete_retired_messages(channel, (source_id,))
        return True

    async def _remove_previous_cwl_briefs(self, season, code, channel, first_brief_id):
        before = discord.Object(id=first_brief_id)
        for key, saved in self._season_state["seasons"].items():
            previous = saved.get("briefs", {}).get(code, {})
            if key < season and previous.get("channel") == channel.id and not previous.get("retired"):
                message_ids = list(previous["message_ids"])
                for content in previous["chunks"][len(message_ids):]:
                    after = message_ids[-1] if message_ids else previous["after"]
                    message = await self._find_brief_part(channel, content, after, before=before)
                    if message is None:
                        break
                    message_ids.append(message.id)
                await self._delete_retired_messages(channel, message_ids)
                await self._remember_cwl_brief(key, code, retired=True, message_ids=message_ids, chunks=[])

    async def resolve_roster_announcement_channel(self, client=None):
        client = client or self.bot
        channel = client.get_channel(CWL_TRANSFERS)
        if channel is None:
            try:
                channel = await client.fetch_channel(CWL_TRANSFERS)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None
        return channel

    def prepare_roster_announcement(
        self, *, mode: str, deadline: str, timezone_name: str,
        delayed_deadline: str | None = None, intro: str | None = None,
        require_hub: bool = False, now: datetime | None = None,
    ) -> dict[str, object]:
        now = now or datetime.now(dt_timezone.utc)
        deadline_day, deadline_hour, deadline_minute = self._parse_dd_hh_mm(deadline)
        if deadline_day is None:
            return {"issue": (
                "Enter the deadline as DD-HH:mm: the day of the month followed by 24-hour time. "
                "For example, 01-20:00 means the 1st at 20:00."
            )}
        delayed_day = delayed_hour = delayed_minute = None
        if mode == "preferred_delayed":
            if not delayed_deadline:
                return {"issue": "Enter the later deadline when some clans receive extra time."}
            delayed_day, delayed_hour, delayed_minute = self._parse_dd_hh_mm(delayed_deadline)
            if delayed_day is None:
                return {"issue": (
                    "Enter the later deadline as DD-HH:mm: the day of the month followed by "
                    "24-hour time. For example, 02-20:00 means the 2nd at 20:00."
                )}
        try:
            tz_info = resolve_timezone(timezone_name)
            if tz_info is None:
                return {"issue": "Choose a timezone from the list."}
            now_local = now.astimezone(tz_info)
            deadline_local = self._resolve_next_local_deadline(
                now_local, deadline_day, deadline_hour, deadline_minute,
            )
            delayed_local = None
            if mode == "preferred_delayed":
                delayed_local = self._resolve_next_local_deadline(
                    now_local, delayed_day, delayed_hour, delayed_minute,
                )
                if delayed_local < deadline_local:
                    return {"issue": "Delayed deadline must be the same as or after the main deadline."}
            deadline_ts = int(deadline_local.timestamp())
            delayed_ts = int(delayed_local.timestamp()) if delayed_local else None
        except (TypeError, ValueError, OverflowError):
            return {"issue": "Enter the time as `DD-HH:mm` and choose a timezone from the list."}
        deadline_text = f"<t:{deadline_ts}:F> (<t:{deadline_ts}:R>)"
        delayed_deadline_text = (
            f"<t:{delayed_ts}:F> (<t:{delayed_ts}:R>)" if delayed_ts is not None else None
        )
        hub_url = self._transfer_hub_url()
        if require_hub and hub_url is None:
            return {"issue": "The **CWL Rosters and Transfers** message isn't available."}
        intro_text = intro.strip() if intro else (
            "You may already have been pinged or invited in-game. If not, check where "
            "you’re playing now and whether you still need to move."
        )
        deadline_section = self._build_roster_deadline_section(
            mode, deadline_text, delayed_deadline_text,
        )
        content_template = ROSTER_TEMPLATE.format(
            intro_text=intro_text,
            deadline_section=deadline_section,
            hub_message_url=PENDING_ROSTER_HUB_LINK,
            war_clan_name=CLAN_NAMES["BEX"],
        )
        return {"issue": None, "content_template": content_template,
                "content_preview": content_template.replace(
                    PENDING_ROSTER_HUB_LINK, hub_url or PENDING_ROSTER_HUB_LINK,
                ),
                "hub_url": hub_url, "deadline_ts": deadline_ts,
                "delayed_ts": delayed_ts}

    async def roster_announcement_cycles(self, guild_id: int):
        return await self._current_cwl_roster_cycles(guild_id)

    async def roster_announcement_roster_names(self, cycles: dict[str, int]) -> tuple[str, ...]:
        rosters = self.bot.get_cog("Rosters")
        if rosters is None:
            raise ValueError("CWL rosters are unavailable")
        names = []
        for roster_id in sorted(cycles):
            roster = await rosters.get_roster(int(roster_id))
            if roster is None:
                raise ValueError("CWL roster is unavailable")
            names.append(roster.name)
        return tuple(names)

    def roster_announcement_released(self, cycles: dict[str, int]) -> bool:
        return self.transfer_state.get("released_roster_cycles") == cycles

    def roster_announcement_release_state(self) -> dict[str, int]:
        value = self.transfer_state.get("released_roster_cycles")
        return dict(value) if isinstance(value, dict) else {}

    async def post_roster_announcement(self, prepared: dict[str, object],
                                       channel) -> dict[str, object]:
        if not await self.ensure_transfer_hub():
            return {"issue": (
                "I couldn't update **CWL Rosters and Transfers**, so the announcement "
                "wasn't posted."
            ), "messages": ()}
        cycles = await self.roster_announcement_cycles(channel.guild.id)
        if cycles is None:
            return {"issue": "CWL rosters aren't available, so the announcement wasn't posted.",
                    "messages": ()}
        hub_url = self._transfer_hub_url()
        if hub_url is None:
            return {"issue": "The **CWL Rosters and Transfers** message isn't available.",
                    "messages": ()}
        content = prepared["content_template"].replace(PENDING_ROSTER_HUB_LINK, hub_url)
        sent_messages = await self._send_chunked(channel, content)
        if sent_messages:
            await self._react_with_detected_emojis(sent_messages[-1], content)
        async with self._transfer_hub_lock:
            released = await self._update_transfer_state(released_roster_cycles=dict(cycles))
        if released and await self.ensure_transfer_hub():
            message = "The roster announcement is live."
        else:
            message = (
                "The roster announcement is live, but **Where Am I Playing?** and "
                "**CWL Channels** couldn't be enabled."
            )
        return {"issue": None if released else message, "message": message,
                "messages": tuple(sent_messages), "content": content,
                "hub_url": hub_url, "cycles": cycles}

    def _load_scheduler_state(self) -> dict[str, Any]:
        try:
            if document_exists(SCHEDULER_STATE_FILE):
                data = read_json(SCHEDULER_STATE_FILE)
                if isinstance(data, dict):
                    return data
        except (OSError, json.JSONDecodeError, TypeError) as e:
            LOGGER.exception("Failed to load scheduler state: %s", e)
        return {}

    def _load_sent_keys(self) -> List[str]:
        data = self._load_scheduler_state()
        sent_keys = data.get("sent_keys", [])
        if not isinstance(sent_keys, list):
            return []
        return [key for key in sent_keys if isinstance(key, str)]

    def _save_scheduler_state(self):
        try:
            # Persist scheduler state so signup reminders survive restarts.
            write_json_atomic(
                SCHEDULER_STATE_FILE,
                {"sent_keys": sorted(self._sent_keys)},
                indent=2,
            )
        except (OSError, TypeError) as e:
            LOGGER.exception("Failed to save scheduler state: %s", e)

    async def tz_autocomplete(self, interaction: discord.Interaction, current: str):
        return build_timezone_choices(current)

    def _parse_dd_hh_mm(self, value: str) -> tuple[Optional[int], Optional[int], Optional[int]]:
        try:
            day_part, time_part = value.split("-")
            hour_part, minute_part = time_part.split(":")
            return int(day_part), int(hour_part), int(minute_part)
        except (AttributeError, TypeError, ValueError):
            return None, None, None

    def _resolve_next_local_deadline(
        self,
        now_local: datetime,
        day: int,
        hour: int,
        minute: int,
    ) -> datetime:
        year = now_local.year
        month = now_local.month
        for _ in range(24):
            try:
                candidate = datetime(year, month, day, hour, minute, tzinfo=now_local.tzinfo)
            except ValueError:
                if month == 12:
                    year += 1
                    month = 1
                else:
                    month += 1
                continue
            if candidate > now_local:
                return candidate
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1
        raise ValueError("Could not resolve a future deadline from DD-HH:mm")

    def _build_roster_deadline_section(
        self,
        deadline_mode: str,
        deadline_text: str,
        delayed_deadline_text: Optional[str] = None,
    ) -> str:
        if deadline_mode == "single":
            return ROSTER_SINGLE_DEADLINE_SECTION.format(deadline=deadline_text)
        if delayed_deadline_text is None:
            raise ValueError("Delayed deadline text is required for preferred_delayed mode.")
        return ROSTER_DELAYED_DEADLINE_SECTION.format(
            deadline=deadline_text,
            delayed_deadline=delayed_deadline_text,
        )

    async def _send_chunked_ephemeral_preview(
        self,
        interaction: discord.Interaction,
        content: str,
    ) -> None:
        for chunk in self._chunk_content(content):
            await interaction.followup.send(chunk, ephemeral=True)

    @tasks.loop(minutes=1)
    async def reminder_loop(self):
        await self.bot.wait_until_ready()
        try:
            # CWL signup timing follows the configured roster's live timing or schedule.
            # The loop runs every minute and fires each action once per roster cycle.
            now = datetime.now(dt_timezone.utc)
            await self._cleanup_expired_transfer_reminders(now)
            automation = await self.roster_automation.cwl_signup_window(now)

            async def resolve_channel(channel_id: int) -> Optional[discord.abc.Messageable]:
                channel = self.bot.get_channel(channel_id)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(channel_id)
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        return None
                return channel

            if automation is not None:
                roster, signup_window = automation
                signup_time_utc = signup_window.opens_at
                suffix = signup_window.cycle_key
                signup_channel_id = CWL_SIGNUP

                async def send_signup_event(
                    event_key: str,
                    sent_key: str,
                    target: datetime,
                    content: str,
                    *,
                    react: bool = False,
                ) -> None:
                    if now < target or (now - target) > timedelta(hours=24):
                        return
                    if sent_key in self._sent_keys:
                        await self.roster_automation.claim_event(
                            roster.id,
                            signup_window.cycle_key,
                            event_key,
                        )
                        return
                    channel = await resolve_channel(signup_channel_id)
                    if channel is None:
                        return
                    claimed = await self.roster_automation.claim_event(
                        roster.id,
                        signup_window.cycle_key,
                        event_key,
                    )
                    if not claimed:
                        self._sent_keys.add(sent_key)
                        await asyncio.to_thread(self._save_scheduler_state)
                        return
                    try:
                        content = content.format(
                            audience=f"<@&{NOT_IN_CWL_ROLE_ID}>",
                            joining=f"<@&{roster.role_id}>" if roster.role_id else "Joining CWL",
                            transfers=f"<#{CWL_TRANSFERS}>",
                            portal=f"<#{PORTAL_ROOM}>",
                            extra_wars=f"<#{EXTRA_WAR_SIGNUP}>",
                            deadline=discord.utils.format_dt(signup_window.closes_at, style="R"),
                        )
                        mentions = discord.AllowedMentions.none()
                        mentions.roles = [discord.Object(id=NOT_IN_CWL_ROLE_ID)]
                        message = await channel.send(content, allowed_mentions=mentions)
                    except Exception:
                        await self.roster_automation.release_event(
                            roster.id,
                            signup_window.cycle_key,
                            event_key,
                        )
                        raise
                    self._sent_keys.add(sent_key)
                    await asyncio.to_thread(self._save_scheduler_state)
                    if react:
                        await self._react_with_detected_emojis(message, content)

                signup_key = f"signup-{suffix}"
                await finish_on_cancel(send_signup_event(
                    "opening",
                    signup_key,
                    signup_time_utc + SIGNUP_ANNOUNCEMENT_GRACE,
                    SIGNUP_STATEMENT,
                    react=True,
                ))

                first_reminder_time, final_reminder_time = _signup_reminder_times(
                    signup_time_utc,
                    signup_window.closes_at,
                )
                first_key = f"reminder1-{suffix}"
                if first_reminder_time is not None:
                    await finish_on_cancel(send_signup_event(
                        "first_reminder",
                        first_key,
                        first_reminder_time,
                        FIRST_REMINDER,
                    ))
                final_key = f"reminder2-{suffix}"
                if final_reminder_time is not None:
                    await finish_on_cancel(send_signup_event(
                        "final_reminder",
                        final_key,
                        final_reminder_time,
                        SECOND_REMINDER_TEMPLATE,
                    ))

        except Exception as e:
            LOGGER.exception("reminder loop iteration failed: %s", e)


    @reminder_loop.before_loop
    async def before_reminder_loop(self):
        await wait_for_boot_complete(self.bot)


    @app_commands.choices(deadline_mode=ROSTER_DEADLINE_MODES)
    @app_commands.describe(
        deadline_mode="Whether everyone shares one deadline or some clans receive extra time.",
        deadline="Main deadline in DD-HH:mm. Example: 01-20:00 means the 1st at 20:00.",
        timezone="Timezone to use for the deadline.",
        delayed_deadline="Later deadline in DD-HH:mm. Example: 02-20:00 means the 2nd at 20:00.",
        intro="Custom opening line for the roster announcement.",
        preview="Show the finished announcement without posting it.",
    )
    @app_commands.autocomplete(timezone=tz_autocomplete)
    async def roster_announcement(
        self,
        interaction: discord.Interaction,
        deadline_mode: app_commands.Choice[str],
        deadline: str,
        timezone: str,
        delayed_deadline: Optional[str] = None,
        intro: Optional[str] = None,
        preview: bool = False,
    ):
        if not self._has_any_role(interaction, set(LEAD)):
            await deny(interaction)
            return
        status_text = (
            "Building the roster announcement preview"
            if preview else "Posting roster announcement"
        )
        await interaction.response.send_message(
            await loading_status(interaction.client, status_text), ephemeral=True,
        )
        mode_value = deadline_mode.value
        LOGGER.info(
            "roster_announcement by %s mode=%s deadline=%s delayed=%s tz=%s preview=%s",
            interaction.user,
            mode_value,
            deadline,
            delayed_deadline,
            timezone,
            preview,
        )
        target_channel = None
        if not preview:
            target_channel = await self.resolve_roster_announcement_channel(interaction.client)
            if target_channel is None:
                await interaction.followup.send(
                    "The CWL roster channel hasn't been set up. Check the CWL setup.",
                    ephemeral=True,
                )
                return
        prepared = self.prepare_roster_announcement(
            mode=mode_value, deadline=deadline, timezone_name=timezone,
            delayed_deadline=delayed_deadline, intro=intro,
            require_hub=preview,
        )
        if prepared["issue"]:
            await warn(interaction, prepared["issue"])
            return
        if preview:
            await self._send_chunked_ephemeral_preview(
                interaction, prepared["content_preview"],
            )
            await interaction.followup.send(
                "Preview only. Nothing was posted.", ephemeral=True,
            )
            return
        try:
            result = await self.post_roster_announcement(prepared, target_channel)
            await interaction.followup.send(
                result["issue"] or result["message"], ephemeral=True,
            )
        except (discord.Forbidden, discord.HTTPException) as send_err:
            LOGGER.exception("failed to send roster announcement: %s", send_err)
            await interaction.followup.send(
                "I couldn't post the roster announcement. Try again in a moment.",
                ephemeral=True,
            )
