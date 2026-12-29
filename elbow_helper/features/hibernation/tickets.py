from __future__ import annotations

import io
import logging
import random
import re
from datetime import datetime, timezone

import chat_exporter
import discord
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.transcript_participants import transcript_participants
from elbow_helper.infrastructure.discord.membership_history import duration as time_span, membership_history_fields
from elbow_helper.infrastructure.discord.embeds import build_reopened_ticket_embed, build_status_embed
from elbow_helper.infrastructure.discord.thread_discovery import fetch_thread
from elbow_helper.infrastructure.discord.views import TranscriptLinkPromptView

from elbow_helper.configuration.channels import HIBERNATION_FALLBACK, OVERSEEING_TERRACE, RECRUITMENT_TICKET_CATEGORY, TICKETS_LOG
from elbow_helper.configuration.roles import CORE, LEAD, RECRUITERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.configuration.tickets import TICKET_REACTIVATION, recruitment_prefix

from .config import (
    HIBERNATION_CLAN_NAMES,
    FALLBACK_THREAD_ARCHIVE_DURATIONS,
    FALLBACK_THREAD_NAME_LIMIT,
    FALLBACK_THREAD_PREFIX,
    LOG_THUMBNAILS,
)
from .state import (
    LOG_THUMBNAIL_KEY,
    extract_owner_id_from_topic,
    get_fallback_info_message_id,
    get_fallback_thread_entry,
    remove_fallback_thread_entry,
    set_fallback_thread_entry,
)

LOGGER = logging.getLogger(__name__)


class HibernationTicketMixin:
    @staticmethod
    def can_manage_reactivation_ticket(member: discord.Member) -> bool:
        return any(role.id in (RECRUITERS | LEAD | CORE) for role in member.roles)

    async def reactivation_reopen_state(self, guild: discord.Guild,
                                        channel: discord.abc.GuildChannel) -> discord.Member | None:
        """Resolve the owner of a reactivation ticket."""
        return await self._resolve_ticket_owner_from_topic(guild, channel)

    async def reopen_reactivation_ticket(self, guild: discord.Guild,
                                         channel: discord.abc.GuildChannel,
                                         actor: discord.Member, *, via="button") -> tuple[discord.Member | None, bool]:
        """Restore the owner's messaging access for the panel and agent."""
        owner = await self.reactivation_reopen_state(guild, channel)
        if owner is None:
            LOGGER.warning("Could not resolve ticket owner from topic for channel %s during reopen.",
                           getattr(channel, "id", 0))
            return None, False
        try:
            await channel.set_permissions(
                owner, send_messages=True,
                reason=f"Hibernation ticket reopened by {actor}",
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            LOGGER.warning("Could not unlock ticket %s for owner %s", channel.id, owner.id)
            return owner, False
        await self.bot.get_cog("SupportActions").ticket_state.transition(
            channel.id, "open", actor_id=actor.id, via=via,
        )
        return owner, True

    @staticmethod
    def _build_transcript_link_view() -> discord.ui.View:
        return TranscriptLinkPromptView("hibernation_transcript_link")

    @staticmethod
    def _build_hibernation_notice_message(user: discord.Member) -> str:
        return (
            f"Hey {user.mention}, you may have been removed from your clan in-game after "
            "at least two weeks of inactivity.\n\n"
            "You've been moved into hibernation, and your member badge has been removed "
            "until you return. Previous rank roles, such as Elder, won't be restored "
            "automatically.\n\n"
            "When you're ready to return, press the button below. This will restore your "
            "member badge and open a short follow-up ticket to help you rejoin the clan "
            "family. If the button stops working, you can use `/reactivate` in the server."
        )

    @staticmethod
    def _build_fallback_info_embed() -> discord.Embed:
        embed = discord.Embed(
            title="Return from Hibernation",
            description=(
                "If you're currently hibernating, this channel is here to help when you're ready to return.\n\n"
                "**Private Thread**\n"
                "\n"
                "If your hibernation notice couldn't be sent by DM, you'll find it here "
                "with instructions for returning.\n\n"
                "**How to Return**\n"
                "\n"
                "• Open your private thread from the channel list or sidebar and use the button inside.\n\n"
                "• You can also use `/reactivate` at any time, even if you don't have a thread."
            ),
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        return embed

    @staticmethod
    def _fallback_thread_name_for_member(user: discord.Member) -> str:
        display_name = (user.nick or user.display_name or user.name).strip() or str(user.id)
        return f"{FALLBACK_THREAD_PREFIX}{display_name}"[:FALLBACK_THREAD_NAME_LIMIT]

    @staticmethod
    def _fallback_thread_reason(user: discord.Member) -> str:
        return f"Hibernation notice for {user} ({user.id})"

    async def _send_hibernation_fallback_failure(
        self,
        guild: discord.Guild,
        user: discord.Member,
        reason: str,
    ) -> None:
        log_channel = guild.get_channel(OVERSEEING_TERRACE)
        if not isinstance(log_channel, discord.TextChannel):
            LOGGER.warning("Overseeing terrace %s not found for fallback failure", OVERSEEING_TERRACE)
            return

        embed = discord.Embed(
            title="Hibernation Notice Couldn't Be Delivered",
            description=reason,
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        embed.add_field(name="Member", value=f"{user.mention} ({user.display_name})", inline=False)
        embed.set_footer(text="Hibernation")
        try:
            await log_channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning("Failed sending fallback failure log for member %s", user.id)

    async def ensure_fallback_info_message(self, guild: discord.Guild) -> discord.Message | None:
        fallback_channel = guild.get_channel(HIBERNATION_FALLBACK)
        if not isinstance(fallback_channel, discord.TextChannel):
            LOGGER.warning("Fallback channel %s not found for info message", HIBERNATION_FALLBACK)
            return None

        data = self.hibernation_state.snapshot()
        message_id = get_fallback_info_message_id(data)
        embed = self._build_fallback_info_embed()
        if isinstance(message_id, int):
            try:
                message = await fallback_channel.fetch_message(message_id)
                result = await self.bot.publishing.edit_message(message, embed=embed, view=None)
                if result:
                    return message
                if not isinstance(result.error, discord.NotFound):
                    return None
            except discord.NotFound:
                pass
            except discord.HTTPException:
                LOGGER.warning("Failed fetching fallback info message %s", message_id)
                return None
            await self.hibernation_state.save_fallback_info(None)

        try:
            message = await fallback_channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning("Failed posting fallback info message in channel %s", HIBERNATION_FALLBACK)
            return None

        await self.hibernation_state.save_fallback_info(message.id)
        return message

    async def _resolve_or_create_fallback_thread(
        self,
        user: discord.Member,
    ) -> discord.Thread | None:
        guild = user.guild
        await self.ensure_fallback_info_message(guild)
        data = self.hibernation_state.snapshot()
        existing = get_fallback_thread_entry(data, user.id)
        if existing is not None:
            thread_id = existing.get("thread_id")
            if isinstance(thread_id, int):
                thread = await fetch_thread(self.bot, thread_id)
                if thread is not None:
                    if thread.archived:
                        renaming = thread.name != self._fallback_thread_name_for_member(user)
                        try:
                            await thread.edit(
                                name=self._fallback_thread_name_for_member(user),
                                archived=False,
                                locked=False,
                                reason=self._fallback_thread_reason(user),
                            )
                        except (discord.Forbidden, discord.HTTPException) as exc:
                            await self._send_hibernation_fallback_failure(
                                guild,
                                user,
                                f"Couldn't reopen the private hibernation thread <#{thread.id}>: {exc}",
                            )
                            return None
                        if renaming:
                            await self.bot.channel_renames.count(thread.id)
                    elif thread.name != self._fallback_thread_name_for_member(user):
                        try:
                            await thread.edit(
                                name=self._fallback_thread_name_for_member(user),
                                reason=self._fallback_thread_reason(user),
                            )
                        except (discord.Forbidden, discord.HTTPException):
                            LOGGER.warning("Failed renaming fallback thread %s for user %s", thread.id, user.id)
                        else:
                            await self.bot.channel_renames.count(thread.id)
                    try:
                        await thread.fetch_member(user.id)
                    except discord.NotFound:
                        try:
                            await thread.add_user(user)
                        except (discord.Forbidden, discord.HTTPException) as exc:
                            await self._send_hibernation_fallback_failure(
                                guild,
                                user,
                                f"Couldn't add the member back to the private hibernation thread <#{thread.id}>: {exc}",
                            )
                            return None
                    except (discord.Forbidden, discord.HTTPException) as exc:
                        await self._send_hibernation_fallback_failure(
                            guild,
                            user,
                            f"Couldn't check whether the member can access <#{thread.id}>: {exc}",
                        )
                        return None
                    return thread
            await self.hibernation_state.save_fallback_thread(user.id, None)

        fallback_channel = guild.get_channel(HIBERNATION_FALLBACK)
        if not isinstance(fallback_channel, discord.TextChannel):
            await self._send_hibernation_fallback_failure(
                guild,
                user,
                f"Hibernation notice channel <#{HIBERNATION_FALLBACK}> is missing or isn't a text channel.",
            )
            return None

        thread: discord.Thread | None = None
        last_error: Exception | None = None
        for duration in FALLBACK_THREAD_ARCHIVE_DURATIONS:
            try:
                thread = await fallback_channel.create_thread(
                    name=self._fallback_thread_name_for_member(user),
                    auto_archive_duration=duration,
                    type=discord.ChannelType.private_thread,
                    invitable=False,
                    reason=self._fallback_thread_reason(user),
                )
                break
            except (discord.Forbidden, discord.HTTPException) as exc:
                last_error = exc
                continue

        if thread is None:
            reason = f"Couldn't create a private hibernation thread in {fallback_channel.mention}."
            if last_error is not None:
                reason = f"{reason} Last error: {last_error}"
            await self._send_hibernation_fallback_failure(guild, user, reason)
            return None

        try:
            await thread.add_user(user)
        except (discord.Forbidden, discord.HTTPException) as exc:
            try:
                await thread.delete()
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.warning("Failed cleaning up fallback thread %s after add_user failure", thread.id)
            await self._send_hibernation_fallback_failure(
                guild,
                user,
                f"Created <#{thread.id}>, but couldn't add the member: {exc}",
            )
            return None

        set_fallback_thread_entry(
            data,
            user.id,
            {
                "user_id": user.id,
                "thread_id": thread.id,
                "last_notice_message_id": None,
            },
        )
        await self.hibernation_state.save_fallback_thread(user.id, get_fallback_thread_entry(data, user.id))
        return thread

    async def _post_hibernation_notice_in_fallback_thread(self, user: discord.Member) -> bool:
        thread = await self._resolve_or_create_fallback_thread(user)
        if thread is None:
            return False

        data = self.hibernation_state.snapshot()
        entry = get_fallback_thread_entry(data, user.id)
        if entry is None:
            entry = {
                "user_id": user.id,
                "thread_id": thread.id,
                "last_notice_message_id": None,
            }
            set_fallback_thread_entry(data, user.id, entry)

        previous_message_id = entry.get("last_notice_message_id")
        if isinstance(previous_message_id, int):
            try:
                previous_message = await thread.fetch_message(previous_message_id)
                await previous_message.delete()
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

        try:
            notice_message = await thread.send(
                self._build_hibernation_notice_message(user),
                view=self._build_reactivate_view(),
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            await self._send_hibernation_fallback_failure(
                user.guild,
                user,
                f"Couldn't post the hibernation notice in <#{thread.id}>: {exc}",
            )
            return False

        entry["user_id"] = user.id
        entry["thread_id"] = thread.id
        entry["last_notice_message_id"] = notice_message.id
        set_fallback_thread_entry(data, user.id, entry)
        await self.hibernation_state.save_fallback_thread(user.id, entry)
        return True

    async def _archive_fallback_thread_for_member(
        self,
        user_id: int,
        *,
        reason: str,
    ) -> None:
        data = self.hibernation_state.snapshot()
        entry = get_fallback_thread_entry(data, user_id)
        if entry is None:
            return
        thread_id = entry.get("thread_id")
        if not isinstance(thread_id, int):
            return

        thread = self.bot.get_channel(thread_id)
        if thread is None:
            try:
                thread = await self.bot.fetch_channel(thread_id)
            except discord.NotFound:
                return

        if thread.archived:
            return

        try:
            await thread.edit(archived=True, reason=reason)
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning("Failed archiving fallback thread %s for user %s", thread_id, user_id)
            raise

    async def _delete_fallback_thread_for_member(
        self,
        user_id: int,
    ) -> None:
        data = self.hibernation_state.snapshot()
        entry = remove_fallback_thread_entry(data, user_id)
        if entry is None:
            return

        thread_id = entry.get("thread_id")
        if isinstance(thread_id, int):
            thread = await fetch_thread(self.bot, thread_id)
            if thread is not None:
                try:
                    await thread.delete()
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.warning("Failed deleting fallback thread %s for user %s", thread_id, user_id)

        await self.hibernation_state.save_fallback_thread(user_id, None)

    async def _resolve_ticket_owner_from_topic(
        self,
        guild: discord.Guild,
        channel: discord.abc.GuildChannel,
    ) -> discord.Member | None:
        owner_id = extract_owner_id_from_topic(getattr(channel, "topic", None))
        if owner_id is None:
            return None
        member = guild.get_member(owner_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(owner_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None


    async def _application_emoji(self, name: str) -> str | None:
        if not callable(getattr(self.bot, "fetch_application_emojis", None)):
            return None
        catalog = await get_application_emoji_provider(self.bot).get(required_names=(name,))
        return catalog.get(name)

    def _log_thumbnail_file(self, embed: discord.Embed) -> tuple[str | None, discord.File | None]:
        """Pick a picture to send with the log post and show it as the embed's thumbnail."""
        directory = self.bot.paths.avatar_directory
        available = [name for name in LOG_THUMBNAILS if (directory / f"{name}.webp").is_file()]
        if not available:
            return None, None
        previous = self.hibernation_state.snapshot().get(LOG_THUMBNAIL_KEY)
        # A lone picture repeats rather than leaving the post without one.
        name = random.choice([item for item in available if item != previous] or available)
        filename = f"{name}.webp"
        try:
            picture = discord.File(directory / filename, filename=filename)
        except OSError as exc:
            LOGGER.warning("Thumbnail %s not attached: %s", filename, exc)
            return None, None
        embed.set_thumbnail(url=f"attachment://{filename}")
        return name, picture

    async def send_hibernation_log(
        self, guild: discord.Guild | None,
        actor: discord.Member | discord.User,
        user: discord.Member, stored_role_ids: list[int],
        snapshot_role_ids: list[int], unix_ts: int,
    ) -> None:
        if guild is None:
            raise RuntimeError("Hibernation guild is unavailable")
        log_channel = guild.get_channel(OVERSEEING_TERRACE)
        if log_channel is None:
            LOGGER.warning("Overseeing terrace %s not found", OVERSEEING_TERRACE)
            raise RuntimeError("Overseeing terrace is unavailable")

        embed = discord.Embed(
            title="Moved to Hibernation",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
        )
        embed.set_author(
            name=user.nick or user.display_name,
            icon_url=user.display_avatar.replace(size=64).url,
        )
        embed.add_field(name="Member", value=user.mention + "\n\u200b", inline=False)
        if user.joined_at is not None:
            now = datetime.now(timezone.utc).timestamp()
            embed.add_field(
                name="Time in Server",
                value=f"🏕️ {time_span(now - user.joined_at.timestamp())}",
                inline=False,
            )
        embed.add_field(
            name="Moved By",
            value=f"💤 {getattr(actor, 'nick', None) or actor.display_name}",
            inline=False,
        )
        embed.add_field(name="Date Moved", value=f"🗓️ <t:{unix_ts}:D>\n\u200b", inline=False)
        for name, value in await membership_history_fields(
            self.bot, guild, stored_role_ids, snapshot_role_ids,
        ):
            embed.add_field(name=name, value=value, inline=False)
        ticket_field = None
        if self.ticket_log_field is not None:
            ticket_field = await self.ticket_log_field(
                guild, user.id, await self._application_emoji("blank"),
            )
        if ticket_field:
            embed.add_field(name=ticket_field[0], value=ticket_field[1], inline=False)
        thumbnail, picture = self._log_thumbnail_file(embed)
        await log_channel.send(embed=embed, file=picture)
        if thumbnail:
            await self.hibernation_state.save_log_thumbnail(thumbnail)

    async def _send_hibernation_notice(self, user: discord.Member) -> None:
        message = self._build_hibernation_notice_message(user)
        try:
            await user.send(message, view=self._build_reactivate_view())
        except (discord.Forbidden, discord.HTTPException):
            if not await self._post_hibernation_notice_in_fallback_thread(user):
                raise RuntimeError("Hibernation notice could not be delivered")

    def prepare_reactivation_ticket(
        self, guild: discord.Guild,
        actor: discord.Member | discord.User,
        target: discord.Member,
        hibernation_info: dict[str, object],
        *, projected_roles=None,
    ) -> dict[str, object]:
        bot_member = guild.me or guild.get_member(self.bot.user.id if self.bot.user else 0)
        overwrites: dict[discord.abc.Snowflake, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            target: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }
        if bot_member is not None:
            overwrites[bot_member] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True,
            )
        visible_role_ids = []
        for role_id in sorted(RECRUITERS | CORE):
            role = guild.get_role(role_id)
            if role is not None:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True,
                )
                visible_role_ids.append(role_id)
        base_name = re.sub(r"[^\w-]", "", target.name.lower()) or str(target.id)
        category = guild.get_channel(RECRUITMENT_TICKET_CATEGORY)
        recruiter_mentions = " ".join(f"<@&{role_id}>" for role_id in sorted(RECRUITERS))
        welcome = (f"Welcome back, {target.mention}! {recruiter_mentions} "
                   "will help you get settled again soon.")
        rank_role_names = [
            guild.get_role(role_id).name
            for role_id in hibernation_info.get("rank_roles", [])
            if guild.get_role(role_id) is not None
        ]
        roles = projected_roles if projected_roles is not None else target.roles
        townhall_roles = [role.name for role in roles if role.name.startswith("TH")]
        clan_roles = [HIBERNATION_CLAN_NAMES[role.id] for role in roles
                      if role.id in HIBERNATION_CLAN_NAMES]
        embed = discord.Embed(
            title="Reactivation Notice",
            description="Welcome back! We'll get you sorted into the clan family shortly.",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        embed.add_field(name="Member", value=target.mention, inline=False)
        if actor.id != target.id:
            embed.add_field(name="Reactivated By", value=actor.mention, inline=False)
        embed.add_field(name="Town Hall Roles", value=", ".join(townhall_roles) or "*None*", inline=False)
        embed.add_field(name="Clan Roles", value=", ".join(clan_roles) or "*None*", inline=False)
        embed.add_field(name="Previous Ranks", value=", ".join(rank_role_names) or "*None*", inline=False)
        embed.add_field(name="Hibernating Since", value=str(hibernation_info["hibernation_date"]), inline=False)
        return {
            "name": recruitment_prefix(TICKET_REACTIVATION) + base_name, "category": category,
            "overwrites": overwrites, "visible_role_ids": tuple(visible_role_ids),
            "bot_member_id": bot_member.id if bot_member else None,
            "topic": target.mention, "welcome": welcome, "embed": embed,
        }

    async def _create_reactivation_ticket(
        self,
        guild: discord.Guild,
        actor: discord.Member | discord.User,
        target: discord.Member,
        hibernation_info: dict[str, object],
    ) -> discord.TextChannel:
        prepared = self.prepare_reactivation_ticket(
            guild, actor, target, hibernation_info,
        )
        progress = hibernation_info["reactivation_progress"]
        ticket_id = progress.get("ticket_channel_id")
        ticket_channel = None
        if ticket_id is not None:
            ticket_channel = guild.get_channel(ticket_id)
            if ticket_channel is None:
                try:
                    ticket_channel = await guild.fetch_channel(ticket_id)
                except discord.NotFound:
                    for key in ("ticket_channel_id", "welcome_sent", "ticket_registered", "controls_sent"):
                        progress.pop(key, None)
                    await self.hibernation_state.save_member(target.id, hibernation_info)
        if ticket_channel is None:
            ticket_channel = await guild.create_text_channel(
                name=prepared["name"],
                category=prepared["category"],
                overwrites=prepared["overwrites"],
                topic=prepared["topic"],
            )
            progress["ticket_channel_id"] = ticket_channel.id
            await self.hibernation_state.save_member(target.id, hibernation_info)
        if not progress.get("welcome_sent"):
            await ticket_channel.send(prepared["welcome"])
            progress["welcome_sent"] = True
            await self.hibernation_state.save_member(target.id, hibernation_info)

        if not progress.get("ticket_registered"):
            await self.bot.get_cog("SupportActions").ticket_state.register(ticket_channel.id, {
                "owner": target.id,
                "created_by": str(actor.id),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source": "reactivation",
            }, actor_id=actor.id, via=progress.get("via", "command"))
            progress["ticket_registered"] = True
            await self.hibernation_state.save_member(target.id, hibernation_info)

        if not progress.get("controls_sent"):
            await ticket_channel.send(
                embed=prepared["embed"], view=self._build_close_ticket_view(),
            )
            progress["controls_sent"] = True
            await self.hibernation_state.save_member(target.id, hibernation_info)
        return ticket_channel

    async def _close_reactivation_ticket(
        self, interaction: discord.Interaction, *, via="button",
    ) -> None:
        async def report(message: str) -> None:
            try:
                await interaction.followup.send(message, ephemeral=True)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOGGER.warning("Could not send followup in close_ticket for channel %s",
                               interaction.channel_id)
        await self.close_reactivation_ticket(interaction.guild, interaction.channel,
                                             interaction.user, report=report, via=via)

    async def close_reactivation_ticket(self, guild: discord.Guild | None,
                                        channel: discord.abc.GuildChannel | None,
                                        actor: discord.Member,
                                        *, report=None, via="button") -> tuple[bool, str | None]:
        """Close a reactivation ticket for its panel and the agent."""
        channel_id = getattr(channel, "id", 0)
        channel_name = getattr(channel, "name", "unknown-channel")
        last_issue: str | None = None

        async def safe_followup(message: str) -> None:
            nonlocal last_issue
            last_issue = message
            if report is not None:
                await report(message)

        if guild is None or channel is None:
            await safe_followup("This ticket channel is no longer available.")
            return False, last_issue
        try:
            await channel.send(
                embed=build_status_embed(
                    f"Ticket Closed by {actor.mention}",
                    discord.Color.gold(),
                )
            )
            transcript_status_message = await channel.send(
                embed=build_status_embed("Saving Transcript", discord.Color.gold())
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            LOGGER.warning("Could not post close status messages in ticket %s", channel_id)
            await safe_followup("I couldn't post the ticket close update. Try again in a moment.")
            return False, last_issue

        owner_member = await self._resolve_ticket_owner_from_topic(guild, channel)
        if owner_member is not None:
            try:
                await channel.set_permissions(
                    owner_member,
                    send_messages=False,
                    reason=f"Hibernation ticket closed by {actor}",
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOGGER.warning("Could not lock ticket %s for owner %s", channel_id, owner_member.id)
        else:
            LOGGER.warning("Could not resolve ticket owner from topic for channel %s during close.", channel_id)

        try:
            try:
                transcript = await chat_exporter.export(
                    channel,
                    tz_info="UTC",
                    military_time=True,
                    bot=self.bot,
                    raise_exceptions=True,
                )
            except Exception:
                LOGGER.exception("Transcript export failed for reactivation ticket %s", channel_id)
                transcript = None
            if transcript is None:
                try:
                    await transcript_status_message.edit(
                        embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                    )
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    LOGGER.warning("Could not update transcript status message in ticket %s", channel_id)
                await safe_followup("I couldn't generate the transcript. Try again in a moment.")
                return False, last_issue

            transcript_bytes = transcript.encode()
            max_upload_bytes = guild.filesize_limit if guild else 8 * 1024 * 1024
            transcript_file = None
            if len(transcript_bytes) <= max_upload_bytes:
                transcript_file = discord.File(io.BytesIO(transcript_bytes), filename=f"transcript-{channel_name}.html")
            else:
                LOGGER.warning(
                    "Transcript too large for upload in #%s (%s bytes > %s bytes)",
                    channel_name,
                    len(transcript_bytes),
                    max_upload_bytes,
                )

            log_channel = guild.get_channel(TICKETS_LOG)
            if log_channel is None:
                try:
                    await transcript_status_message.edit(
                        embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                    )
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    LOGGER.warning("Could not update transcript status message in ticket %s", channel_id)
                await safe_followup("The transcript log channel hasn't been set up.")
                return False, last_issue

            try:
                messages = [message async for message in channel.history(limit=1000)]
            except discord.NotFound:
                LOGGER.warning(
                    "Ticket channel %s was deleted before history fetch; continuing with 0 messages.",
                    channel_id,
                )
                messages = []

            top_users, participant_summary = transcript_participants(messages)

            channel_topic = getattr(channel, "topic", None)
            if channel_topic:
                ticket_owner = channel_topic
            elif top_users:
                ticket_owner = f"<@{top_users[0][0]}>"
            else:
                ticket_owner = "Unknown"

            detail_embed = discord.Embed(
                color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            )
            if owner_member is not None:
                detail_embed.set_author(
                    name=getattr(owner_member, "display_name", owner_member.name),
                    icon_url=owner_member.display_avatar.url,
                )
            else:
                detail_embed.set_author(name="Unknown Ticket Owner")

            detail_embed.add_field(name="Ticket Owner", value=ticket_owner, inline=True)
            detail_embed.add_field(name="Ticket Name", value=channel_name, inline=True)
            detail_embed.add_field(name="Messages", value=str(len(messages)), inline=True)

            detail_embed.add_field(
                name="Participants",
                value=participant_summary,
                inline=True,
            )
            detail_embed.set_footer(text="Ticket closed • Reactivation Ticket")

            if transcript_file is not None:
                await log_channel.send(
                    embed=detail_embed,
                    file=transcript_file,
                    view=self._build_transcript_link_view(),
                )
            else:
                await log_channel.send(embed=detail_embed)

        except (discord.Forbidden, discord.HTTPException, OSError, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Failed closing reactivation ticket %s", channel_id)
            try:
                await transcript_status_message.edit(
                    embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOGGER.warning("Could not update transcript status message in ticket %s", channel_id)
            await safe_followup("I couldn't save the transcript. Try again in a moment.")
            return False, last_issue

        transcript_saved_text = (
            f"Transcript saved to <#{TICKETS_LOG}>"
            if transcript_file is not None
            else f"Ticket log saved to <#{TICKETS_LOG}>"
        )
        try:
            await transcript_status_message.edit(
                embed=build_status_embed(transcript_saved_text, discord.Color.green())
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            LOGGER.warning(
                "Ticket channel %s became unavailable before transcript status could be updated.",
                channel_id,
            )

        confirm_embed = discord.Embed(
            description="```\nReactivation Ticket Controls\n```",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
        )
        try:
            await channel.send(embed=confirm_embed, view=self._build_close_ticket_confirm_view())
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            LOGGER.warning(
                "Ticket channel %s became unavailable before close controls could be posted.",
                channel_id,
            )
        await self.bot.get_cog("SupportActions").ticket_state.transition(
            channel.id, "closed", actor_id=actor.id, via=via,
        )
        return True, None

    async def _reopen_reactivation_ticket(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        channel = interaction.channel
        owner_member: discord.Member | None = None
        if guild is not None and channel is not None:
            owner_member, _ = await self.reopen_reactivation_ticket(guild, channel,
                                                                     interaction.user)

        embed = build_reopened_ticket_embed(
            owner_member, interaction.user, footer="Reactivation Ticket Controls",
        )
        await interaction.response.edit_message(embed=embed, view=None)

    def _build_close_ticket_view(self) -> discord.ui.View:
        from .views import CloseTicketView

        return CloseTicketView(self)

    def _build_close_ticket_confirm_view(self) -> discord.ui.View:
        from .views import CloseTicketConfirmView

        return CloseTicketConfirmView(self)

    def _build_reactivate_view(self) -> discord.ui.View:
        from .views import ReactivateView

        return ReactivateView(self)
