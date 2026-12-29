"""Ticket channel maintenance and reminder loops."""

from __future__ import annotations

import asyncio
import io
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import aiohttp
import chat_exporter
import discord
from discord.ext import commands, tasks
from elbow_helper.infrastructure.discord.channel_ordering import reorder_ticket_channels
from elbow_helper.infrastructure.discord.temporary_errors import is_temporary_discord_error
from elbow_helper.infrastructure.discord.transcript_participants import transcript_participants
from elbow_helper.infrastructure.discord.views import TranscriptLinkPromptView
from elbow_helper.configuration.channels import REC_ROOM
from elbow_helper.configuration.channels import RECRUITMENT_TICKET_CATEGORY
from elbow_helper.configuration.channels import TICKETS_LOG
from elbow_helper.configuration.roles import RECRUITERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX

from .config import REMINDER_HOURS
from .config import TICKET_BASE_PREFIX
from .config import TICKET_OPEN
from .config import TICKET_STATUS_ORDER
from .config import TICKET_TRIAL_ENDED


def _is_ticket_channel(channel: discord.TextChannel) -> bool:
    return channel.name[:1] in TICKET_STATUS_ORDER


def _ticket_sort_key(channel: discord.TextChannel) -> tuple[int, float]:
    return (TICKET_STATUS_ORDER.index(channel.name[0]), channel.created_at.timestamp())


class TicketMixin:
    async def _forget_native_review(self, channel_id: int) -> None:
        def forget(state):
            reviews = state.get("native_reviews", {})
            if str(channel_id) not in reviews:
                return None
            del reviews[str(channel_id)]
            return ()
        await self.recruitment_state.change(forget)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if str(channel.id) in self.recruitment_state.state.get("native_reviews", {}):
            await self._forget_native_review(channel.id)

    async def start_native_ticket(self, channel: discord.TextChannel, opener_message: discord.Message) -> None:
        if channel.category_id != RECRUITMENT_TICKET_CATEGORY or opener_message.channel.id != channel.id:
            raise ValueError("Invalid recruitment ticket opener")

        def claim(state):
            started = state.setdefault("native_reviews", {})
            key = str(channel.id)
            if key in started:
                return None
            started[key] = opener_message.id
            return ()

        if not await self.recruitment_state.change(claim):
            return
        try:
            await self._process_applicant_ticket(channel, opener_message)
        finally:
            await self.organize_tickets()

    def _build_inactive_ticket_reminder_embed(
        self,
        channel: discord.TextChannel,
        applicant_id: int,
        last_msg: discord.Message,
        now: datetime,
    ) -> discord.Embed:
        last_ts = int(last_msg.created_at.timestamp())
        embed = discord.Embed(
            title="Applicant Waiting for a Reply",
            description=f"{channel.mention} has been waiting {REMINDER_HOURS} hours for a recruiter reply.",
            color=discord.Color.orange(),
            timestamp=now,
        )
        embed.add_field(name="Ticket", value=channel.mention, inline=True)
        embed.add_field(name="Applicant", value=f"<@{applicant_id}>", inline=True)
        embed.add_field(name="Last Activity", value=f"<t:{last_ts}:R>", inline=True)
        embed.set_footer(text="A new reminder can be sent after the applicant replies again.")
        return embed


    @staticmethod
    def _build_inactive_ticket_reminder_view(last_msg: discord.Message) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Open Ticket", url=last_msg.jump_url))
        return view


    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        # Normalize new ticket names from opener mention and status prefix.
        if not isinstance(channel, discord.TextChannel):
            return
        if channel.category_id != RECRUITMENT_TICKET_CATEGORY:
            return
        if not channel.name.startswith("ticket-"):
            return
        await asyncio.sleep(15)
        try:
            messages = [msg async for msg in channel.history(limit=1, oldest_first=True)]
            if not messages:
                return
            first_msg = messages[0]
            first_line = first_msg.content.strip().splitlines()[0] if first_msg.content else ""
            first_word = first_line.split()[0] if first_line else None
            user_id_match = re.match(r"<@!?(\d+)>", first_word or "")
            if not user_id_match:
                return
            user_id = int(user_id_match.group(1))
            user = channel.guild.get_member(user_id)
            if not user:
                return
            base_name = re.sub(r"[^\w-]", "", user.name.lower())
            new_name = f"ticket-{base_name}"
            await self.bot.channel_renames.rename(channel, f"{TICKET_OPEN}{new_name}")
        except discord.NotFound:
            return  # The ticket was deleted.
        except discord.Forbidden:
            self.logger.warning("Missing permission to rename ticket channel %s (%s)", channel.name, channel.id)
        except discord.HTTPException as e:
            self.logger.warning("Discord API error while auto-renaming %s (%s): %s", channel.name, channel.id, e)
        except (TypeError, ValueError, RuntimeError) as e:
            self.logger.exception("Unexpected auto-rename error for channel %s (%s): %s", channel.name, channel.id, e)

        if getattr(channel, "category_id", None) == RECRUITMENT_TICKET_CATEGORY:
            self._start_applicant_ticket_processing(channel)


    @tasks.loop(minutes=15)
    async def organize_tickets(self):
        category = self.bot.get_channel(RECRUITMENT_TICKET_CATEGORY)
        if not isinstance(category, discord.CategoryChannel):
            await self._apply_ticket_order()
            return
        tickets = [channel for channel in category.text_channels if _is_ticket_channel(channel)]
        order = tuple(channel.id for channel in sorted(tickets, key=_ticket_sort_key))
        await self.bot.publishing.reorder(
            category.guild.id, (category.id, "text"), order, self._apply_ticket_order,
        )

    async def _apply_ticket_order(self):
        # Keep ticket ordering stable by status prefix then creation time.
        category = self.bot.get_channel(RECRUITMENT_TICKET_CATEGORY)
        if not isinstance(category, discord.CategoryChannel):
            self.logger.warning("Ticket category %s not found or invalid.", RECRUITMENT_TICKET_CATEGORY)
            return False
        return await reorder_ticket_channels(
            category,
            self.bot.user,
            is_ticket=_is_ticket_channel,
            sort_key=_ticket_sort_key,
            reason="Organize recruitment tickets",
            logger=self.logger,
            warn=self._warn_ticket_reorder_issue,
            clear=self._clear_ticket_reorder_issue,
        )


    @organize_tickets.before_loop
    async def before_organize_tickets(self):
        await self.bot.wait_until_ready()


    @tasks.loop(minutes=30)
    async def check_inactive_tickets(self):
        # Escalate once per applicant message when staff has not replied within the threshold.
        now = datetime.now(timezone.utc)
        reminder_channel = self.bot.get_channel(REC_ROOM)
        for guild in self.bot.guilds:
            for channel in guild.text_channels:
                if channel.category_id != RECRUITMENT_TICKET_CATEGORY:
                    continue
                name = await self.bot.channel_renames.name(channel)
                if not any(name.startswith(f"{status}{TICKET_BASE_PREFIX}")
                           for status in (TICKET_OPEN, TICKET_TRIAL_ENDED)):
                    continue
                try:
                    messages = [msg async for msg in channel.history(limit=20, oldest_first=False)]
                    if not messages:
                        continue
                    applicant_id = self._native_applicant_id(channel)
                    if applicant_id is None:
                        if self._native_registration(channel) is not None:
                            continue
                        first_msg = [msg async for msg in channel.history(limit=1, oldest_first=True)][0]
                        mention_match = re.match(r"^<@!?(?P<id>\d+)>", first_msg.content.strip())
                        if not mention_match:
                            continue
                        applicant_id = int(mention_match.group("id"))
                    last_msg = messages[0]
                    if last_msg.author.id != applicant_id:
                        continue
                    async with self._ticket_reminder_lock:
                        reminder_info = self.ticket_reminders.get(channel.id, {})
                        last_reminder = reminder_info.get("last_reminder_at")
                        reminded_applicant_message_id = reminder_info.get("last_applicant_message_id")
                    if reminded_applicant_message_id == last_msg.id:
                        continue
                    if reminded_applicant_message_id is None and last_reminder and last_msg.created_at <= last_reminder:
                        async with self._ticket_reminder_lock:
                            self.ticket_reminders[channel.id] = {
                                **self.ticket_reminders.get(channel.id, {}),
                                "last_applicant_message_id": last_msg.id,
                            }
                            await self.recruitment_state.save_ticket_activity(self.ticket_reminders)
                        continue
                    if last_reminder and (now - last_reminder) < timedelta(hours=REMINDER_HOURS):
                        continue
                    if (now - last_msg.created_at) >= timedelta(hours=REMINDER_HOURS):
                        mentions = " ".join(f"<@&{rid}>" for rid in RECRUITERS)
                        if not reminder_channel:
                            continue
                        embed = self._build_inactive_ticket_reminder_embed(
                            channel,
                            applicant_id,
                            last_msg,
                            now,
                        )
                        view = self._build_inactive_ticket_reminder_view(last_msg)
                        reminder_msg = await reminder_channel.send(
                            f"⏰ Recruitment follow-up needed\n{mentions}",
                            embed=embed,
                            view=view,
                        )
                        async with self._ticket_reminder_lock:
                            self.ticket_reminders[channel.id] = {
                                "last_reminder_at": now,
                                "message_id": reminder_msg.id,
                                "message_channel_id": reminder_channel.id,
                                "last_applicant_message_id": last_msg.id,
                            }
                            await self.recruitment_state.save_ticket_activity(self.ticket_reminders)
                except discord.Forbidden as e:
                    self.logger.warning("Discord error checking inactive ticket %s (%s): %s", channel.name, channel.id, e)
                except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                    if is_temporary_discord_error(e):
                        self._warn_recurring_issue(
                            "inactive_tickets:discord_network",
                            "Skipping inactive ticket sweep: Discord API unreachable while checking %s (%s): %s",
                            channel.name,
                            channel.id,
                            str(e).strip() or e.__class__.__name__,
                            cooldown_seconds=900.0,
                        )
                        return
                    if isinstance(e, discord.HTTPException):
                        self.logger.warning("Discord error checking inactive ticket %s (%s): %s", channel.name, channel.id, e)
                    else:
                        self.logger.exception("Unexpected error checking inactive ticket %s (%s): %s", channel.name, channel.id, e)
                except (TypeError, ValueError, RuntimeError, sqlite3.Error) as e:
                    self.logger.exception("Unexpected error checking inactive ticket %s (%s): %s", channel.name, channel.id, e)
        self._clear_recurring_issue("inactive_tickets:discord_network")


    @check_inactive_tickets.before_loop
    async def before_check_inactive_tickets(self):
        await self.bot.wait_until_ready()


    @tasks.loop(minutes=30)
    async def cleanup_old_ticket_reminders(self):
        # Keep failed deletions pending and retain active tickets' duplicate suppression.
        now = datetime.now(timezone.utc)
        async with self._ticket_reminder_lock:
            reminders = {key: dict(info) for key, info in self.ticket_reminders.items()}
        for channel_id, info in list(reminders.items()):
            last_at = info.get("last_reminder_at")
            if not last_at:
                continue
            if (now - last_at) < timedelta(hours=REMINDER_HOURS):
                continue
            ticket_deleted = False
            if self.bot.get_channel(int(channel_id)) is None:
                try:
                    await self.bot.fetch_channel(int(channel_id))
                except discord.NotFound:
                    ticket_deleted = True
                except (discord.Forbidden, discord.HTTPException):
                    self.logger.warning("Could not check stale recruitment ticket %s", channel_id)
                    continue
            message_id = info.get("message_id")
            message_channel_id = info.get("message_channel_id") or REC_ROOM
            if message_id:
                channel = self.bot.get_channel(message_channel_id)
                if channel is None:
                    try:
                        channel = await self.bot.fetch_channel(message_channel_id)
                    except discord.NotFound:
                        pass
                    except (discord.Forbidden, discord.HTTPException):
                        self.logger.warning("Could not fetch reminder channel %s", message_channel_id)
                        continue
                if channel:
                    try:
                        msg = await channel.fetch_message(int(message_id))
                        await msg.delete()
                    except discord.NotFound:
                        pass
                    except discord.Forbidden:
                        self.logger.warning(
                            "Missing permission to delete stale reminder message %s in channel %s",
                            message_id,
                            message_channel_id,
                        )
                        continue
                    except discord.HTTPException as e:
                        self.logger.warning(
                            "Discord API error deleting stale reminder message %s in channel %s: %s",
                            message_id,
                            message_channel_id,
                            e,
                        )
                        continue
                    except (TypeError, ValueError) as e:
                        self.logger.exception(
                            "Unexpected error deleting stale reminder message %s in channel %s: %s",
                            message_id,
                            message_channel_id,
                            e,
                        )
                        continue
            if not ticket_deleted and info.get("message_id") is None and info.get("message_channel_id") is None:
                continue
            async with self._ticket_reminder_lock:
                if self.ticket_reminders.get(channel_id) != info:
                    continue
                updated = dict(self.ticket_reminders)
                if ticket_deleted:
                    updated.pop(channel_id)
                else:
                    updated[channel_id] = {**info, "message_id": None, "message_channel_id": None}
                await self.recruitment_state.save_ticket_activity(updated)
                self.ticket_reminders = updated

    @cleanup_old_ticket_reminders.before_loop
    async def before_cleanup_old_ticket_reminders(self):
        await self.bot.wait_until_ready()


    @tasks.loop(minutes=15)
    async def close_finalized_tickets(self):
        """Save and delete each finalized ticket once its delay has passed."""
        now = int(time.time())
        for channel_id, entry in self._due_closures(now):
            try:
                await self._close_finalized_ticket(channel_id, entry)
            except Exception:
                self.logger.exception("Finalized ticket %s was not closed; it will be retried", channel_id)

    @close_finalized_tickets.before_loop
    async def before_close_finalized_tickets(self):
        await self.bot.wait_until_ready()

    def _due_closures(self, now: int) -> list[tuple[int, dict]]:
        due = []
        for key, entry in self.recruitment_state.closures().items():
            try:
                if int(entry["due_at"]) <= now:
                    due.append((int(key), dict(entry)))
            except (KeyError, TypeError, ValueError):
                self.logger.warning("Skipping invalid finalized ticket entry %s", key)
        return due

    async def _close_finalized_ticket(self, channel_id: int, entry: dict) -> None:
        async with self._ticket_closure_lock:
            current = self.recruitment_state.closures().get(str(channel_id))
            if current != entry:
                return
            await self._close_ticket_locked(channel_id, entry)

    async def close_native_ticket(self, channel: discord.TextChannel, owner_id: int, actor_id: int) -> bool:
        if channel.category_id != RECRUITMENT_TICKET_CATEGORY:
            raise ValueError("Invalid recruitment ticket")
        async with self._ticket_closure_lock:
            key = str(channel.id)

            def schedule(state):
                closures = state.setdefault("closures", {})
                entry = closures.get(key)
                if entry is None:
                    entry = {"applicant_id": owner_id}
                    closures[key] = entry
                elif int(entry["applicant_id"]) != owner_id:
                    raise ValueError("Ticket owner does not match scheduled closure")
                entry["due_at"] = int(time.time())
                return ()

            await self.recruitment_state.change(schedule)
            entry = self.recruitment_state.closures()[key]
            return await self._close_ticket_locked(channel.id, entry, actor_id=actor_id)

    async def _close_ticket_locked(self, channel_id: int, entry: dict, *, actor_id: int | None = None) -> bool:
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except discord.NotFound:
                await self._finish_closure(channel_id, entry)
                await self._forget_native_review(channel_id)
                return True
        if not isinstance(channel, discord.TextChannel) or channel.category_id != RECRUITMENT_TICKET_CATEGORY:
            self.logger.warning("Channel %s is no longer a recruitment ticket; cancelling closure", channel_id)
            await self._finish_closure(channel_id, entry)
            return False
        if entry.get("log_message_id") is None:
            log_message_id = await self._post_closure_transcript(channel, entry)
            if log_message_id is None:
                return False
            # Saved before the delete, so a failed delete retries without posting the transcript again.
            if not await self._update_closure(channel_id, entry, {"log_message_id": log_message_id}):
                return False
            entry = {**entry, "log_message_id": log_message_id}
        try:
            reason = f"Recruitment ticket closed by {actor_id}" if actor_id else "Trial finalized"
            await channel.delete(reason=reason)
        except discord.NotFound:
            pass
        await self._finish_closure(channel_id, entry)
        await self._forget_native_review(channel_id)
        return True

    async def _post_closure_transcript(self, channel: discord.TextChannel, entry: dict) -> int | None:
        """Post the transcript file to the ticket log; None means nothing was posted and the entry stays."""
        guild = channel.guild
        try:
            transcript = await chat_exporter.export(
                channel,
                tz_info="UTC",
                military_time=True,
                bot=self.bot,
                raise_exceptions=True,
            )
        except Exception:
            self.logger.exception("Transcript export failed for finalized ticket %s", channel.id)
            return None
        if not transcript:
            self.logger.warning("Transcript export was empty for finalized ticket %s", channel.id)
            return None
        transcript_bytes = transcript.encode()
        if len(transcript_bytes) > guild.filesize_limit:
            self.logger.warning(
                "Transcript for finalized ticket %s is too large to upload (%s bytes)",
                channel.id, len(transcript_bytes),
            )
            return None
        log_channel = guild.get_channel(TICKETS_LOG)
        if log_channel is None:
            self.logger.warning("Ticket log %s not found; finalized ticket %s kept", TICKETS_LOG, channel.id)
            return None

        messages = [message async for message in channel.history(limit=1000)]
        _, participant_summary = transcript_participants(messages)
        applicant_id = int(entry["applicant_id"])
        applicant = await self._closure_applicant(guild, applicant_id)
        embed = discord.Embed(color=discord.Color(DEFAULT_EMBED_COLOR_HEX))
        if applicant is not None:
            embed.set_author(name=applicant.display_name, icon_url=applicant.display_avatar.url)
        else:
            embed.set_author(name="Unknown Ticket Owner")
        embed.add_field(name="Ticket Owner", value=f"<@{applicant_id}>", inline=True)
        embed.add_field(name="Ticket Name", value=channel.name, inline=True)
        embed.add_field(name="Messages", value=str(len(messages)), inline=True)
        embed.add_field(name="Participants", value=participant_summary, inline=True)
        embed.set_footer(text="Ticket closed • Recruitment Ticket")
        transcript_file = discord.File(io.BytesIO(transcript_bytes), filename=f"transcript-{channel.name}.html")
        sent = await log_channel.send(
            embed=embed,
            file=transcript_file,
            view=TranscriptLinkPromptView("recruitment_transcript_link"),
        )
        return sent.id

    async def _closure_applicant(self, guild: discord.Guild, applicant_id: int):
        member = guild.get_member(applicant_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(applicant_id)
        except discord.NotFound:
            return None

    async def _update_closure(self, channel_id: int, entry: dict, values: dict) -> bool:
        """Update the entry only while it is still the one that was due; False means it was rescheduled."""
        key = str(channel_id)

        def edit(state):
            current = state.get("closures", {}).get(key)
            if not isinstance(current, dict) or current.get("due_at") != entry["due_at"]:
                return None
            current.update(values)
            return ()
        return await self.recruitment_state.change(edit)

    async def _finish_closure(self, channel_id: int, entry: dict) -> None:
        key = str(channel_id)

        def edit(state):
            closures = state.get("closures", {})
            current = closures.get(key)
            if not isinstance(current, dict) or current.get("due_at") != entry.get("due_at"):
                return None
            del closures[key]
            return ()
        await self.recruitment_state.change(edit)
