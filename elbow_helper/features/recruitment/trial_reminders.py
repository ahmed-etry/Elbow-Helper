"""Expired trial reminders, activity reports and follow-up cleanup."""

from __future__ import annotations

import asyncio
import io
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import discord
from discord.ext import tasks

from elbow_helper.configuration.channels import REC_ROOM
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.configuration.style import DEFAULT_THUMBNAIL_URL
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider

from .config import TRIAL_DAYS_DEFAULT
from .config import TRIAL_ENDED_THUMBNAIL
from .config import TRIAL_RESOLVED_REMINDER_RETENTION_HOURS
from .state import recruitment_event
from .state import reminder_case
from .state import trial_events
from .state import trial_started_at
from .views import PersistentEndTrialView


class TrialReminderMixin:
    async def _application_emoji(self, name: str) -> str | None:
        if not callable(getattr(self.bot, "fetch_application_emojis", None)):
            return None
        catalog = await get_application_emoji_provider(self.bot).get(required_names=(name,))
        return catalog.get(name)

    def _trial_ended_picture(self, embed: discord.Embed) -> discord.File | None:
        """Open the trial-ended picture to send with the reminder and show it as the embed's thumbnail."""
        try:
            picture = discord.File(self.bot.paths.avatar_directory / TRIAL_ENDED_THUMBNAIL,
                                   filename=TRIAL_ENDED_THUMBNAIL)
        except OSError as exc:
            self.logger.warning("Thumbnail %s not attached: %s", TRIAL_ENDED_THUMBNAIL, exc)
            return None
        embed.set_thumbnail(url=f"attachment://{TRIAL_ENDED_THUMBNAIL}")
        return picture

    def _build_trial_reminder_embed(
        self,
        ticket_channel_id: int,
        applicant_id: int,
        *,
        days: Optional[int] = None,
        resolved_by_id: Optional[int] = None,
        resolved_at_ts: Optional[int] = None,
        health_report: list[str] | tuple[str, ...] = (),
    ) -> discord.Embed:
        """Build the expired-trial reminder embed shown to recruiters."""
        is_resolved = bool(resolved_by_id and resolved_at_ts)
        embed = discord.Embed(
            title="Trial Ended",
            color=discord.Color(0x6BDC52) if is_resolved else discord.Color(DEFAULT_EMBED_COLOR_HEX),
        )
        guild = self.bot.get_guild(GUILD_ID)
        applicant_member = guild.get_member(applicant_id) if guild else None
        if applicant_member:
            embed.set_author(
                name=applicant_member.nick or applicant_member.display_name,
                icon_url=applicant_member.display_avatar.replace(size=64).url,
            )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        top_fields = [
            ("Applicant", f"<@{applicant_id}>\n\u200b"),
            ("Ticket", f"<#{ticket_channel_id}>"),
        ]
        if isinstance(days, int):
            top_fields.append(("Duration", f"📆 {days} day{'' if days == 1 else 's'}"))
        top_fields.extend(("Trial Activity", value) for value in health_report)
        name, value = top_fields[-1]
        top_fields[-1] = (name, value + "\n\u200b")
        for name, value in top_fields:
            embed.add_field(name=name, value=value, inline=False)
        if is_resolved:
            resolver_member = guild.get_member(resolved_by_id) if guild else None
            ended_by = (f"<@{resolved_by_id}>" if resolver_member is None
                        else resolver_member.nick or resolver_member.display_name)
            embed.add_field(name="Ended By", value=f"👤 {ended_by}", inline=False)
            embed.add_field(name="Date Ended", value=f"🗓️ <t:{resolved_at_ts}:D>\n\u200b", inline=False)
            embed.add_field(
                name="Status",
                value="Follow-up sent. Waiting for the applicant's reply.",
                inline=False,
            )
        else:
            embed.add_field(
                name="Action",
                value="Hit **End Trial** to send the follow-up.",
                inline=False,
            )
        return embed

    async def _get_trial_reminder_entry(self, ticket_channel_id: int) -> Optional[Dict[str, Any]]:
        """Load one trial reminder entry under lock."""
        async with self._reminder_lock:
            entry = self.recruitment_state.reminders().get(str(ticket_channel_id))
            return dict(entry) if isinstance(entry, dict) else None

    async def _mark_trial_reminder_resolved(
        self,
        *,
        ticket_channel_id: int,
        applicant_id: int,
        resolver_id: int,
        message: Optional[discord.Message] = None,
        via: str = "button",
    ) -> None:
        """Mark a trial reminder as resolved and keep the updated embed visible for 12 hours."""
        resolved_at_ts = int(datetime.now(timezone.utc).timestamp())
        async with self._reminder_lock:
            def edit(state):
                reminder = state["reminders"].get(str(ticket_channel_id))
                if not isinstance(reminder, dict) or reminder.get("resolved_at"):
                    return None
                reminder["resolved_at"] = resolved_at_ts
                reminder["resolved_by"] = resolver_id
                return (recruitment_event(
                    "trial_followup_resolved", ticket_channel_id, reminder_case(reminder),
                    applicant_id=reminder.get("applicant_id") or applicant_id,
                    actor_id=resolver_id, via=via),)
            if not await self.recruitment_state.change(edit):
                return

        if not message:
            return

        reminder = await self._get_trial_reminder_entry(ticket_channel_id) or {}
        resolved_embed = self._build_trial_reminder_embed(
            ticket_channel_id=ticket_channel_id,
            applicant_id=applicant_id,
            days=reminder.get("days"),
            resolved_by_id=resolver_id,
            resolved_at_ts=resolved_at_ts,
            health_report=reminder.get("health_report") or (),
        )
        picture = self._trial_ended_picture(resolved_embed) if resolver_id else None
        disabled_view = PersistentEndTrialView(ticket_channel_id, applicant_id)
        for item in disabled_view.children:
            item.disabled = True

        # Editing with attachments replaces the list, so the reminder's spreadsheets are passed back in.
        edit_kwargs = {"attachments": [*message.attachments, picture]} if picture else {}
        try:
            await message.edit(content=None, embed=resolved_embed, view=disabled_view, **edit_kwargs)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
            self.logger.warning(
                "Could not update resolved trial reminder message %s for ticket %s: %s",
                message.id,
                ticket_channel_id,
                e,
            )

    async def _delete_reminder_entry(self, ticket_channel_id: int) -> None:
        """Delete stored reminder entry for a ticket, if present."""
        async with self._reminder_lock:
            def edit(state):
                return None if state["reminders"].pop(str(ticket_channel_id), None) is None else ()
            await self.recruitment_state.change(edit)

    async def _delete_reminder_message(self, ticket_channel_id: int, reminder_info: Dict[str, Any]) -> None:
        """Delete a reminder message and clear its entry."""
        channel_id = reminder_info.get("channel_id")
        message_id = reminder_info.get("message_id")
        if not channel_id or not message_id:
            await self._delete_reminder_entry(ticket_channel_id)
            return
        channel = self.bot.get_channel(int(channel_id))
        if channel:
            try:
                msg = await channel.fetch_message(int(message_id))
                await msg.delete()
            except discord.NotFound:
                pass
            except (discord.Forbidden, discord.HTTPException) as e:
                self.logger.warning(
                    "Could not delete reminder message %s in channel %s: %s",
                    message_id,
                    channel_id,
                    e,
                )
                return
        await self._delete_reminder_entry(ticket_channel_id)

    async def _trial_health_reports(
        self, info: Dict[str, Any],
    ) -> tuple[list[str], list[tuple[str, bytes]]]:
        """Report lines for accounts with a Google Sheet, and workbooks for accounts without one."""
        applicant_id = info.get("applicant_id", 0)
        try:
            links = await asyncio.to_thread(self.account_links.get_links_for_user, applicant_id)
        except Exception:
            self.logger.exception("Could not load linked accounts for applicant %s", applicant_id)
            return [], []
        if not links:
            self.logger.info("No linked accounts for applicant %s; trial reminder has no health report", applicant_id)
            return [], []
        clan_health = self.bot.get_cog("ClanHealth")
        if clan_health is None:
            self.logger.warning("Trial health reports skipped: ClanHealth cog is not loaded")
            return [], []
        start_dt = datetime.fromisoformat(info["start"]).replace(tzinfo=timezone.utc)
        days = int(info.get("days", TRIAL_DAYS_DEFAULT))
        lines: list[str] = []
        files: list[tuple[str, bytes]] = []
        for link in links:
            player_tag = link.get("player_tag")
            try:
                export = await clan_health.trial_player_health_export(player_tag, start_dt, days)
                if export is None:
                    self.logger.info("No health data for account %s; trial reminder has no report for it", player_tag)
                    continue
                if export.google_link:
                    name = str(link.get("player_name_last_seen") or "").strip() or player_tag
                    lines.append(f"[{discord.utils.escape_markdown(name)}]({export.google_link})")
                elif export.workbook_data:
                    files.append((export.workbook_name, export.workbook_data))
            except Exception:
                self.logger.exception("Could not build trial health report for account %s", player_tag)
        return lines, files

    @staticmethod
    def _health_report_fields(lines: list[str], blank_emoji: str | None) -> list[str]:
        """Pack account lines into Trial Activity values, leaving room for the gap after the last field."""
        continuation = f"{blank_emoji} " if blank_emoji else ""
        fields: list[str] = []
        current = ""
        for index, line in enumerate(lines):
            entry = f"{'📊 ' if index == 0 else continuation}{line}"
            candidate = f"{current}\n{entry}" if current else entry
            if len(candidate) > 1022 and current:
                fields.append(current)
                current = entry
            else:
                current = candidate
        if current:
            fields.append(current)
        return fields

    @tasks.loop(minutes=60)
    async def check_expired_trials(self):
        """Hourly sweep to identify trials past their duration and notify staff."""
        now = datetime.now(timezone.utc)
        reminder_channel = self.bot.get_channel(REC_ROOM)
        if not reminder_channel:
            return

        expired: list[tuple[int, Dict[str, Any]]] = []
        async with self._trial_lock:
            trials = self.recruitment_state.trials()
            for ticket_id, info in list(trials.items()):
                try:
                    start_dt = datetime.fromisoformat(info["start"]).replace(tzinfo=timezone.utc)
                    days = int(info.get("days", TRIAL_DAYS_DEFAULT))
                    if now >= start_dt + timedelta(days=days):
                        expired.append((int(ticket_id), dict(info)))
                except (KeyError, TypeError, ValueError) as e:
                    self.logger.warning("Skipping invalid trial entry %s: %s", ticket_id, e)
                    continue

        for ticket_id, info in expired:
            try:
                # Health data is built before any lock is taken; reminders that already exist skip it.
                health_fields: list[str] = []
                health_files: list[tuple[str, bytes]] = []
                if not isinstance(self.recruitment_state.reminders().get(str(ticket_id)), dict):
                    health_lines, health_files = await self._trial_health_reports(info)
                    health_fields = self._health_report_fields(
                        health_lines, await self._application_emoji("blank"),
                    )
                async with self._trial_lock:
                    trial_key = str(ticket_id)
                    if self.recruitment_state.trials().get(trial_key) != info:
                        continue

                    ticket_channel = self.bot.get_channel(ticket_id)
                    if not ticket_channel:
                        try:
                            ticket_channel = await self.bot.fetch_channel(ticket_id)
                        except discord.NotFound:
                            # The ticket was deleted, so no reminder can point to it.
                            if await self._delete_tracking_message(info, ticket_channel_id=ticket_id):
                                def end_deleted(state):
                                    if state["trials"].get(trial_key) != info:
                                        return None
                                    state["trials"].pop(trial_key)
                                    return trial_events("trial_ended", ticket_id, info,
                                                        detail={"how": "expired"})
                                await self.recruitment_state.change(end_deleted)
                                self.logger.info("Expired trial ended because ticket %s was deleted", ticket_id)
                            continue
                        except (discord.Forbidden, discord.HTTPException):
                            self.logger.warning(
                                "Expired trial retained because ticket %s is unavailable",
                                ticket_id,
                            )
                            continue

                    applicant_id = info.get("applicant_id", 0)
                    async with self._reminder_lock:
                        reminder_entry = self.recruitment_state.reminders().get(trial_key)
                        if not isinstance(reminder_entry, dict):
                            reminder_embed = self._build_trial_reminder_embed(
                                ticket_id,
                                applicant_id,
                                days=int(info.get("days", TRIAL_DAYS_DEFAULT)),
                                health_report=health_fields,
                            )
                            if len(health_files) > 10:
                                self.logger.warning(
                                    "Trial reminder for ticket %s attaches only 10 of %s health workbooks",
                                    ticket_id, len(health_files),
                                )
                            files = [discord.File(io.BytesIO(data), filename=name)
                                     for name, data in health_files[:10]]
                            reminder_msg = await reminder_channel.send(
                                f"@here Trial period ended for {ticket_channel.mention}.",
                                embed=reminder_embed,
                                view=PersistentEndTrialView(ticket_id, applicant_id),
                                allowed_mentions=discord.AllowedMentions(everyone=True),
                                **({"files": files} if files else {}),
                            )
                            entry = {
                                "channel_id": reminder_channel.id,
                                "message_id": reminder_msg.id,
                                "applicant_id": applicant_id,
                                "created_at": int(datetime.now(timezone.utc).timestamp()),
                                "resolved_at": None,
                                "resolved_by": None,
                                # The follow-up belongs to the trial's case.
                                "_case_started_at": trial_started_at(info),
                                "days": int(info.get("days", TRIAL_DAYS_DEFAULT)),
                                "health_report": health_fields,
                            }
                            def add_reminder(state):
                                state["reminders"][trial_key] = entry
                                return ()
                            try:
                                await self.recruitment_state.change(add_reminder)
                            except (OSError, sqlite3.Error, TypeError, ValueError):
                                try:
                                    await reminder_msg.delete()
                                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                                    self.logger.warning(
                                        "Could not remove untracked trial reminder %s for ticket %s",
                                        reminder_msg.id,
                                        ticket_id,
                                    )
                                raise

                    tracking_removed = await self._delete_tracking_message(
                        info,
                        ticket_channel_id=ticket_id,
                    )
                    if not tracking_removed:
                        self.logger.warning(
                            "Expired trial retained because tracking cleanup failed for ticket %s",
                            ticket_id,
                        )
                        continue

                    def end_trial(state):
                        if state["trials"].get(trial_key) != info:
                            return None
                        state["trials"].pop(trial_key)
                        return trial_events("trial_ended", ticket_id, info, detail={"how": "expired"})
                    await self.recruitment_state.change(end_trial)
            except Exception:
                # One trial's unexpected error must not stop the rest of the sweep.
                self.logger.exception("Could not finish expired trial %s", ticket_id)

    @check_expired_trials.before_loop
    async def before_check_expired_trials(self):
        await self.bot.wait_until_ready()

    @tasks.loop(minutes=30)
    async def cleanup_trial_reminders(self):
        """Delete resolved reminders after retention; keep unresolved reminders visible."""
        now_ts = int(datetime.now(timezone.utc).timestamp())
        async with self._reminder_lock:
            reminders = self.recruitment_state.reminders()
        if not reminders:
            return
        for ticket_id, info in reminders.items():
            if info.get("resolved_at") or self.bot.get_channel(int(ticket_id)) is not None:
                continue
            try:
                await self.bot.fetch_channel(int(ticket_id))
            except discord.NotFound:
                # A deleted ticket's reminder is done, as if its button had been pressed.
                await self._mark_trial_reminder_resolved(
                    ticket_channel_id=int(ticket_id), applicant_id=int(info.get("applicant_id") or 0),
                    resolver_id=None, via="schedule")
            except (discord.Forbidden, discord.HTTPException):
                continue
        async with self._reminder_lock:
            reminders = self.recruitment_state.reminders()
        to_delete = []
        for ticket_id, info in reminders.items():
            resolved_at = int(info.get("resolved_at", 0) or 0)
            if resolved_at and now_ts - resolved_at >= (TRIAL_RESOLVED_REMINDER_RETENTION_HOURS * 3600):
                to_delete.append((ticket_id, info))
        for ticket_id, info in to_delete:
            await self._delete_reminder_message(int(ticket_id), info)

    @cleanup_trial_reminders.before_loop
    async def before_cleanup_trial_reminders(self):
        await self.bot.wait_until_ready()
