"""Active trial tracking, early completion and member departures."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import discord
from discord.ext import commands

from elbow_helper.configuration.channels import TRIAL_LIST
from elbow_helper.configuration.roles import CORE
from elbow_helper.configuration.roles import RECRUITERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.configuration.style import DEFAULT_THUMBNAIL_URL
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import fail
from elbow_helper.infrastructure.discord.renames import rename_notice as scheduled_rename_notice

from .config import TRIAL_TICKET_PREFIXES_END
from .config import TRIAL_TICKET_PREFIXES_START
from .helpers import new_ticket_name
from .state import trial_event
from .state import trial_events
from .state import trial_started_at
from .views import PersistentEndNowView


@dataclass(frozen=True, slots=True)
class TrialStartResult:
    started: bool
    ticket_renamed: bool = True
    rename_due: int | None = None


@dataclass(frozen=True, slots=True)
class TrialEndResult:
    ended: bool
    error: str | None = None
    notices: tuple[str, ...] = ()


class TrialMixin:
    @staticmethod
    def trial_end_followup_text(applicant_id: int) -> str:
        return (
            f"Hey <@{applicant_id}>, your trial has ended. Are you planning to stay with us? "
            "We'd also appreciate any feedback about how it went."
        )

    @staticmethod
    def can_end_trial(member: discord.Member) -> bool:
        return any(getattr(role, "id", None) in (CORE | RECRUITERS)
                   for role in getattr(member, "roles", ()))

    async def trial_end_snapshot(self, ticket_channel_id: int) -> dict[str, Any]:
        """Read the ticket, tracking post and reminder before ending a trial."""
        channel = self.bot.get_channel(ticket_channel_id)
        trial = self.recruitment_state.trials().get(str(ticket_channel_id))
        reminder = await self._get_trial_reminder_entry(ticket_channel_id)
        name = await self.bot.channel_renames.name(channel) if channel else None
        return {"channel_id": ticket_channel_id,
                "channel_name": name,
                "new_name": new_ticket_name(name, TRIAL_TICKET_PREFIXES_END)
                if channel else None,
                "trial": dict(trial) if isinstance(trial, dict) else None,
                "reminder": reminder}

    async def _rename_trial_ticket(self, channel: discord.TextChannel) -> TrialStartResult:
        new_name = new_ticket_name(
            await self.bot.channel_renames.name(channel), TRIAL_TICKET_PREFIXES_START)
        if not new_name:
            return TrialStartResult(started=True)
        try:
            return TrialStartResult(
                started=True,
                rename_due=await self.bot.channel_renames.rename(channel, new_name))
        except (discord.Forbidden, discord.HTTPException) as error:
            self.logger.warning(
                "Failed to rename channel %s (%s): %s",
                channel.name,
                channel.id,
                error,
            )
            return TrialStartResult(started=True, ticket_renamed=False)

    def _build_trial_tracking_embed(
        self,
        channel: discord.TextChannel,
        applicant_id: int,
        start_dt: datetime,
        end_dt: datetime,
    ) -> discord.Embed:
        """Build the per-trial tracking embed shown in the summary channel."""
        member = channel.guild.get_member(applicant_id) if channel.guild else None
        embed = discord.Embed(
            title="Active Trial",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        embed.add_field(
            name="Applicant",
            value=self._mention_with_nickname(member, applicant_id),
            inline=False,
        )
        embed.add_field(
            name="Ticket",
            value=channel.mention,
            inline=False,
        )
        embed.add_field(
            name="Clans",
            value=self._get_clan_role_mentions(member),
            inline=False,
        )
        embed.add_field(
            name="Ends",
            value=f"<t:{int(end_dt.timestamp())}:R>",
            inline=False,
        )
        embed.add_field(
            name="Started",
            value=f"<t:{int(start_dt.timestamp())}:R>",
            inline=False,
        )
        return embed

    async def _delete_tracking_message(
        self,
        trial_info: Dict[str, Any],
        *,
        ticket_channel_id: Optional[int] = None,
    ) -> bool:
        """Delete a trial's tracked message."""
        tracking_msg_id = trial_info.get("tracking_msg_id")
        tracking_channel_id = trial_info.get("tracking_channel_id")
        if not tracking_msg_id or not tracking_channel_id:
            return True

        applicant_id = trial_info.get("applicant_id")
        channel = self.bot.get_channel(int(tracking_channel_id))
        if not channel:
            try:
                channel = await self.bot.fetch_channel(int(tracking_channel_id))
            except discord.NotFound:
                return True
            except (discord.Forbidden, discord.HTTPException):
                return False
        if not isinstance(channel, discord.TextChannel):
            return False

        try:
            msg = await channel.fetch_message(int(tracking_msg_id))
            await msg.delete()
            return True
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException):
            return False

        # Recover when the stored message ID no longer resolves.
        try:
            async for msg in channel.history(limit=80, oldest_first=False):
                if not (msg.author and msg.author.bot and msg.embeds):
                    continue
                emb = msg.embeds[0]
                title = (emb.title or "").lower()
                if "active trial" not in title:
                    continue
                blob = " ".join(
                    [
                        emb.title or "",
                        emb.description or "",
                        " ".join(f"{f.name} {f.value}" for f in emb.fields),
                    ]
                ).lower()
                if ticket_channel_id and str(ticket_channel_id) in blob:
                    await msg.delete()
                    return True
                if not ticket_channel_id and applicant_id and str(applicant_id) in blob:
                    await msg.delete()
                    return True
        except (discord.Forbidden, discord.HTTPException):
            return False
        return True

    async def start_trial_for_accept(
        self,
        channel: discord.TextChannel,
        days: int,
        applicant_id: int,
        *,
        actor_id: int | None = None,
        via: str = "command",
    ) -> TrialStartResult:
        """Start a trial using the same behavior as /trial, but driven by /accept."""
        async with self._trial_lock:
            existing = self.recruitment_state.trials().get(str(channel.id))
            if isinstance(existing, dict):
                try:
                    existing_applicant_id = int(existing.get("applicant_id"))
                except (TypeError, ValueError):
                    existing_applicant_id = None
                if existing_applicant_id == applicant_id:
                    return await self._rename_trial_ticket(channel)
                self.logger.error(
                    "Trial start refused: ticket %s already tracks applicant %s",
                    channel.id,
                    existing_applicant_id,
                )
                return TrialStartResult(started=False)

            tracking_channel = self.bot.get_channel(TRIAL_LIST)
            if not tracking_channel:
                self.logger.error("Trial start failed: tracking channel not found")
                return TrialStartResult(started=False)

            start_dt = datetime.now(timezone.utc)
            trial_end = start_dt + timedelta(days=days)

            # Tracking embed carries trial metadata and actionable controls.
            tracking_embed = self._build_trial_tracking_embed(
                channel,
                applicant_id,
                start_dt,
                trial_end,
            )
            tracking_msg = await tracking_channel.send(
                embed=tracking_embed,
                view=PersistentEndNowView(channel.guild.id, channel.id, applicant_id),
            )

            # Persist trial state for loops and persistent views.
            trial_entry = {
                "start": start_dt.isoformat(),
                "days": days,
                "applicant_id": applicant_id,
                "tracking_msg_id": tracking_msg.id,
                "tracking_channel_id": tracking_channel.id,
            }
            def edit(state):
                state["trials"][str(channel.id)] = trial_entry
                return (trial_event("trial_started", channel.id, trial_entry, actor_id=actor_id, via=via,
                                    at=trial_started_at(trial_entry), detail={"days": days}),)
            try:
                await self.recruitment_state.change(edit)
            except (OSError, sqlite3.Error, TypeError, ValueError):
                try:
                    await tracking_msg.delete()
                except discord.NotFound:
                    pass
                except (discord.Forbidden, discord.HTTPException):
                    self.logger.warning(
                        "Could not remove untracked trial message %s for ticket %s",
                        tracking_msg.id,
                        channel.id,
                    )
                raise

            return await self._rename_trial_ticket(channel)

    async def end_trial_now(
        self,
        interaction: discord.Interaction,
        ticket_channel_id: int,
        applicant_id: int,
        allow_missing: bool = False,
        *,
        show_success_confirmation: bool = True,
        resolve_reminder: bool = False,
    ) -> bool:
        """End a trial early from the tracking message button."""
        if not self.can_end_trial(interaction.user):
            await deny(interaction)
            return False
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=show_success_confirmation)
        result = await self.complete_trial_end(
            ticket_channel_id, applicant_id, interaction.user,
            allow_missing=allow_missing, resolve_reminder=resolve_reminder,
            reminder_message=(interaction.message if resolve_reminder
                              and isinstance(interaction.message, discord.Message) else None),
            via="button",
        )
        if not result.ended:
            if result.error:
                await interaction.followup.send(result.error, ephemeral=True)
            else:
                await fail(interaction)
            return False
        confirmation_lines = ["Trial ended."] if show_success_confirmation else []
        confirmation_lines.extend(result.notices)
        if confirmation_lines:
            await interaction.followup.send("\n".join(confirmation_lines), ephemeral=True)
        return True

    async def complete_trial_end(
        self, ticket_channel_id: int, applicant_id: int,
        actor: discord.Member, *, allow_missing: bool = False,
        resolve_reminder: bool = False,
        reminder_message: discord.Message | None = None,
        via: str = "button",
    ) -> TrialEndResult:
        """End the trial and send its follow-up for the panel and agent."""
        if not self.can_end_trial(actor):
            return TrialEndResult(False, "You don't have permission to use this.")
        async with self._trial_lock:
            trial_key = str(ticket_channel_id)
            trial_info = self.recruitment_state.trials().get(trial_key)
            if not trial_info and not allow_missing:
                return TrialEndResult(False, "This ticket no longer has an active trial.")

            ticket_channel = self.bot.get_channel(ticket_channel_id)
            if not ticket_channel:
                return TrialEndResult(False, "The trial ticket is no longer available.")
            if not applicant_id:
                applicant_id = await self._resolve_applicant_id(ticket_channel)
                if not applicant_id:
                    return TrialEndResult(False, "The applicant for this ticket couldn't be identified.")

            if trial_info:
                tracking_removed = await self._delete_tracking_message(
                    trial_info,
                    ticket_channel_id=ticket_channel_id,
                )
                if not tracking_removed:
                    self.logger.warning(
                        "Trial end retained state because tracking cleanup failed for ticket %s",
                        ticket_channel_id,
                    )
                    return TrialEndResult(False)

            feedback_notice: Optional[str] = None
            try:
                await ticket_channel.send(self.trial_end_followup_text(applicant_id))
            except discord.Forbidden:
                feedback_notice = "The bot couldn't post the trial follow-up because it can't send messages in the ticket."
            except discord.HTTPException as e:
                self.logger.warning(
                    "Failed to send trial end prompt in channel %s (%s): %s",
                    ticket_channel.name,
                    ticket_channel.id,
                    e,
                )
                return TrialEndResult(False, "The bot couldn't post the trial follow-up in the ticket.")

            if trial_info:
                def edit(state):
                    current = state["trials"].pop(trial_key, None)
                    if current is None:
                        return None
                    return trial_events("trial_ended", ticket_channel_id, current, actor_id=actor.id,
                                        via=via, detail={"how": "early"})
                await self.recruitment_state.change(edit)
            if resolve_reminder:
                if reminder_message is None:
                    reminder = await self._get_trial_reminder_entry(ticket_channel_id)
                    if reminder and reminder.get("channel_id") and reminder.get("message_id"):
                        channel = self.bot.get_channel(int(reminder["channel_id"]))
                        if channel:
                            try:
                                reminder_message = await channel.fetch_message(int(reminder["message_id"]))
                            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                                reminder_message = None
                await self._mark_trial_reminder_resolved(
                    ticket_channel_id=ticket_channel_id,
                    applicant_id=applicant_id,
                    resolver_id=actor.id,
                    message=reminder_message,
                    via=via,
                )
            rename_notice: Optional[str] = None
            current_name = await self.bot.channel_renames.name(ticket_channel)
            new_name = new_ticket_name(current_name, TRIAL_TICKET_PREFIXES_END)
            if new_name and new_name != current_name:
                if len(new_name) > 100:
                    rename_notice = "The channel wasn't renamed because the new name exceeds Discord's 100-character limit."
                else:
                    try:
                        due_at = await self.bot.channel_renames.rename(ticket_channel, new_name)
                        if due_at:
                            rename_notice = scheduled_rename_notice(ticket_channel, due_at)
                    except discord.Forbidden:
                        rename_notice = "The channel wasn't renamed because the bot can't manage this channel."
                    except discord.HTTPException as e:
                        if e.code == 50035:
                            rename_notice = "Discord rejected the new channel name, so the channel wasn't renamed."
                        else:
                            rename_notice = "Discord couldn't rename the channel."
                        self.logger.warning(
                            "Failed to rename channel %s (%s): %s",
                            ticket_channel.name,
                            ticket_channel.id,
                            e,
                        )

            return TrialEndResult(True, notices=tuple(
                notice for notice in (rename_notice, feedback_notice) if notice))

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        """Remove active-trial tracking when its applicant leaves."""
        async with self._trial_lock:
            trials = self.recruitment_state.trials()
            matching: list[tuple[str, Dict[str, Any]]] = []
            for ticket_id, info in trials.items():
                if not isinstance(info, dict):
                    continue
                try:
                    applicant_id = int(info.get("applicant_id"))
                except (TypeError, ValueError):
                    continue
                if applicant_id == member.id:
                    matching.append((ticket_id, dict(info)))

        cleaned: list[tuple[str, Dict[str, Any]]] = []
        for ticket_id, info in matching:
            try:
                removed = await self._delete_tracking_message(
                    info,
                    ticket_channel_id=int(ticket_id),
                )
            except (OSError, RuntimeError, TypeError, ValueError):
                self.logger.exception(
                    "Trial cleanup failed for departed member %s ticket %s",
                    member.id,
                    ticket_id,
                )
                continue
            if removed:
                cleaned.append((ticket_id, info))
            else:
                self.logger.warning(
                    "Trial tracking cleanup incomplete for departed member %s ticket %s",
                    member.id,
                    ticket_id,
                )

        if not cleaned:
            return

        async with self._trial_lock:
            def edit(state):
                events, changed = [], False
                for ticket_id, original in cleaned:
                    if state["trials"].get(ticket_id) == original:
                        state["trials"].pop(ticket_id)
                        changed = True
                        events.extend(trial_events("trial_ended", ticket_id, original,
                                                   detail={"how": "applicant_left"}))
                return events if changed else None
            await self.recruitment_state.change(edit)
