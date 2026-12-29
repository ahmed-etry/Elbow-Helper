from __future__ import annotations

import io
import logging
from datetime import datetime, timezone

import chat_exporter
import discord
from elbow_helper.infrastructure.discord.transcript_participants import transcript_participants
from discord import app_commands
from elbow_helper.infrastructure.discord.embeds import build_reopened_ticket_embed, build_status_embed
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import fail
from elbow_helper.infrastructure.discord.interactions import warn
from elbow_helper.infrastructure.discord.views import TranscriptLinkPromptView

from elbow_helper.configuration.channels import (
    EXAMINATION_TICKET_CATEGORY,
    EXAM_TRANSCRIPTS,
    SUPPORT_TICKET_CATEGORY,
    SUPPORT_TRANSCRIPTS,
    TICKETS_LOG,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import EXAMINERS, LEAD, RECRUITERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX

from .intake import ticket_team
from .queries import parse_support_owner_id
from .views import SupportTicketCloseView

LOGGER = logging.getLogger(__name__)


class SupportCommandMixin:
    @staticmethod
    def can_manage_registered_ticket(member, channel, info):
        source = info.get("source", "reactivation")
        if source == "examination":
            allowed = LEAD | EXAMINERS
            if channel.category_id != EXAMINATION_TICKET_CATEGORY:
                return False
        elif source == "panel":
            if channel.category_id != SUPPORT_TICKET_CATEGORY:
                return False
            # The agent can target a ticket by ID outside the channel.
            support = ticket_team(info["kind"]).support
            if not any(role.id in support for role in member.roles):
                return False
            allowed = LEAD
        elif source == "recruitment":
            return False
        else:
            allowed = LEAD | RECRUITERS
        return any(role.id in allowed for role in member.roles)

    def support_reopen_state(self, guild: discord.Guild,
                             channel: discord.TextChannel) -> discord.Member | None:
        """Resolve the ticket owner for the panel and the agent."""
        ticket_info = self.ticket_state.registration(channel.id) or {}
        return self._resolve_support_ticket_owner(guild, channel, ticket_info)

    async def reopen_support_ticket(self, guild: discord.Guild,
                                    channel: discord.TextChannel,
                                    actor: discord.Member, *, via="button") -> tuple[discord.Member | None, bool]:
        """Restore a ticket owner's messaging access."""
        async with self.ticket_state.channel_lock(channel.id):
            return await self._reopen_support_ticket(guild, channel, actor, via=via)

    async def _reopen_support_ticket(self, guild, channel, actor, *, via):
        info = self.ticket_state.registration(channel.id)
        if (info is None or info.get("_closing")
                or info.get("source", "reactivation") in {"recruitment", "reactivation"}):
            return None, False
        if not self.can_manage_registered_ticket(actor, channel, info):
            return None, False
        owner = self.support_reopen_state(guild, channel)
        if owner is None:
            LOGGER.warning("Could not resolve support ticket owner for channel %s during reopen.", channel.id)
            return None, False
        if info.get("_status", "open") != "closed" and channel.overwrites_for(owner).send_messages is not False:
            return owner, False
        try:
            overwrite = channel.overwrites_for(owner)
            overwrite.send_messages = True
            await channel.set_permissions(
                owner, overwrite=overwrite,
                reason=f"Support ticket reopened by {actor}",
            )
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            LOGGER.warning("Could not unlock support ticket %s for owner %s", channel.id, owner.id)
            return owner, False
        await self.ticket_state.transition(channel.id, "open", actor_id=actor.id, via=via)
        return owner, True

    def prepare_support_close(self, guild: discord.Guild | None,
                              channel: discord.abc.GuildChannel | None,
                              actor: discord.Member) -> dict[str, object]:
        if guild is None or not isinstance(channel, discord.TextChannel):
            return {"issue": "Use this command inside a support ticket."}
        ticket_info = self.ticket_state.registration(channel.id)
        if ticket_info is None:
            return {"issue": "This channel is not a ticket created by Elbow Helper."}
        if not self.can_manage_registered_ticket(actor, channel, ticket_info):
            return {"issue": "You don't have permission to use these controls."}
        if ticket_info.get("_status", "open") != "open":
            return {"issue": "That isn't available any more. Open the list again."}
        owner = self._resolve_support_ticket_owner(guild, channel, ticket_info)
        source = str(ticket_info.get("source", "reactivation"))
        log_channel_id = {
            "examination": EXAM_TRANSCRIPTS, "open": SUPPORT_TRANSCRIPTS, "panel": SUPPORT_TRANSCRIPTS,
        }.get(source, TICKETS_LOG)
        return {"issue": None, "guild": guild, "channel": channel,
                "actor": actor, "ticket_info": ticket_info,
                "owner": owner, "source": source,
                "log_channel_id": log_channel_id,
                "log_channel": guild.get_channel(log_channel_id),
                "transcript_filename": f"transcript-{channel.name}.html"}

    def support_ticket_target_state(self, guild: discord.Guild,
                                    user: discord.Member, topic: str,
                                    actor: discord.Member) -> dict[str, object]:
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True),
        }
        bot_member = guild.me or guild.get_member(self.bot.user.id if self.bot.user else 0)
        if bot_member:
            overwrites[bot_member] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True,
            )
        visible_roles = []
        for role_id in LEAD:
            role = guild.get_role(role_id)
            if role:
                overwrites[role] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=True,
                )
                visible_roles.append(role.id)
        display_name = user.display_name or user.name
        return {
            "guild": guild, "user": user, "topic": topic, "actor": actor,
            "name": f"🎫｜support-{display_name}",
            "category": guild.get_channel(SUPPORT_TICKET_CATEGORY),
            "overwrites": overwrites, "visible_roles": visible_roles,
            "bot_member_id": bot_member.id if bot_member else None,
        }

    async def prepare_support_ticket(self, guild: discord.Guild,
                                     user: discord.Member, topic: str,
                                     actor: discord.Member) -> dict[str, object]:
        target = self.support_ticket_target_state(guild, user, topic, actor)
        display_name = user.display_name or user.name
        welcome_text = await self.welcome_messages.create(
            topic or "General assistance", display_name,
        )
        embed = discord.Embed(
            title="Support Ticket",
            description="A staff member will reply soon. You can share any helpful details in the meantime.",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_footer(text=f"Opened by {actor.display_name}",
                         icon_url=actor.display_avatar.url)
        return {**target, "welcome": welcome_text, "embed": embed}

    async def open_support_ticket(self, prepared: dict[str, object]):
        guild = prepared["guild"]
        user = prepared["user"]
        ticket_channel = None
        ticket_saved = False
        try:
            ticket_channel = await guild.create_text_channel(
                name=prepared["name"], category=prepared["category"],
                overwrites=prepared["overwrites"],
            )
            await ticket_channel.edit(topic=user.mention)
            await ticket_channel.send(
                content=f"{user.mention}\n{prepared['welcome']}\n",
                embed=prepared["embed"], view=SupportTicketCloseView(self),
            )
            await self.ticket_state.register(ticket_channel.id, {
                "owner": user.id, "topic": prepared["topic"],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source": "open",
            }, actor_id=prepared["actor"].id, via=prepared.get("via", "command"))
            ticket_saved = True
            return ticket_channel, f"Ticket created for {user.mention}: {ticket_channel.mention}"
        except Exception:
            if ticket_channel is not None and not ticket_saved:
                try:
                    await ticket_channel.delete()
                except discord.NotFound:
                    pass
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception(
                        "Failed to remove incomplete support ticket %s",
                        ticket_channel.id,
                    )
            raise

    def support_ticket_registration(self, channel_id: int):
        return self.ticket_state.registration(channel_id)

    @staticmethod
    def _build_transcript_link_view() -> discord.ui.View:
        return TranscriptLinkPromptView("support_transcript_link")

    @staticmethod
    def _extract_owner_id_from_topic(topic: str | None) -> int | None:
        return parse_support_owner_id(topic)

    def _resolve_support_ticket_owner(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        ticket_info: dict[str, object],
    ) -> discord.Member | None:
        owner_id = ticket_info.get("owner")
        if isinstance(owner_id, int):
            return guild.get_member(owner_id)
        topic_owner_id = self._extract_owner_id_from_topic(channel.topic)
        if topic_owner_id is not None:
            return guild.get_member(topic_owner_id)
        return None

    @app_commands.command(name="open", description="Open a support ticket for a member")
    @app_commands.describe(user="Member who needs support", topic="What the member needs help with.")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def open_ticket(self, interaction: discord.Interaction, user: discord.Member, topic: str):
        await interaction.response.defer(ephemeral=True)
        try:
            if not any(role.id in LEAD for role in interaction.user.roles):
                await deny(interaction)
                return

            guild = interaction.guild
            if not guild:
                await interaction.followup.send("Run this in the server, not in DMs.", ephemeral=True)
                return

            prepared = await self.prepare_support_ticket(
                guild, user, topic, interaction.user,
            )
            _, message = await self.open_support_ticket(prepared)
            await interaction.followup.send(message, ephemeral=True)
        except (discord.Forbidden, discord.HTTPException, OSError, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Failed to open ticket")
            try:
                await fail(interaction)
            except discord.HTTPException:
                LOGGER.exception("Failed to send open-ticket failure response")

    async def _handle_close_ticket(self, interaction: discord.Interaction) -> None:
        prepared = self.prepare_support_close(
            interaction.guild, interaction.channel, interaction.user,
        )
        prepared["via"] = "button" if getattr(interaction, "command", None) is None else "command"
        if prepared["issue"]:
            await warn(interaction, prepared["issue"])
            return
        if not interaction.response.is_done():
            await interaction.response.defer()

        if prepared["source"] == "reactivation":
            workflow = self.bot.get_cog("Hibernate")
            if workflow is None:
                await fail(interaction)
                return
            await workflow._close_reactivation_ticket(
                interaction, via=prepared["via"],
            )
            return

        async def safe_followup(message: str) -> None:
            try:
                await interaction.followup.send(message, ephemeral=True)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOGGER.warning(
                    "Could not send followup in support close flow for channel %s",
                    prepared["channel"].id,
                )

        await self.close_support_ticket(prepared, safe_followup)

    async def close_support_ticket(self, prepared: dict[str, object],
                                   report) -> dict[str, object]:
        async with self.ticket_state.channel_lock(prepared["channel"].id):
            current = self.prepare_support_close(prepared["guild"], prepared["channel"], prepared["actor"])
            if current["issue"] or current["source"] == "reactivation":
                issue = current["issue"] or "That isn't available any more. Open the list again."
                await report(issue)
                return {"status": "partial", "issue": issue}
            current["via"] = prepared.get("via", "command")
            owner = current["owner"]
            if owner is None:
                owner_id = current["ticket_info"].get("owner")
                if not isinstance(owner_id, int):
                    await report("That isn't available any more. Open the list again.")
                    return {"status": "partial", "issue": "That isn't available any more. Open the list again."}
                try:
                    owner = await current["guild"].fetch_member(owner_id)
                except discord.NotFound:
                    owner = None
                except discord.HTTPException:
                    await report("That isn't available any more. Open the list again.")
                    return {"status": "partial", "issue": "That isn't available any more. Open the list again."}
                current["owner"] = owner
            info = current["ticket_info"]
            closing = info.get("_closing")
            if closing is None:
                original = current["channel"].overwrites_for(owner) if owner else None
                pair = original.pair() if original is not None else None
                closing = {"owner": owner.id if owner else None,
                           "allow": pair[0].value if pair else None,
                           "deny": pair[1].value if pair else None,
                           "actor": current["actor"].id, "via": current["via"]}
                if not await self.ticket_state.set_closing(current["channel"].id, closing):
                    return {"status": "partial", "issue": "That isn't available any more. Open the list again."}
            try:
                if owner is not None and not info.get("_transcript"):
                    locked = current["channel"].overwrites_for(owner)
                    locked.send_messages = False
                    try:
                        await current["channel"].set_permissions(
                            owner, overwrite=locked, reason=f"Support ticket closed by {current['actor']}",
                        )
                    except discord.HTTPException:
                        issue = "That isn't available any more. Open the list again."
                        await report(issue)
                        return {"status": "partial", "issue": issue}
                if info.get("_transcript"):
                    return await self._finish_support_close(current, report, None, info["_transcript"])
                return await self._close_support_ticket(current, report)
            finally:
                info = self.ticket_state.registration(current["channel"].id)
                if info is not None and info.get("_closing") and not info.get("_transcript"):
                    await self._restore_interrupted_close(current["channel"], info["_closing"])

    async def _restore_interrupted_close(self, channel, closing):
        if closing.get("owner") is not None:
            overwrite = discord.PermissionOverwrite.from_pair(
                discord.Permissions(closing["allow"]), discord.Permissions(closing["deny"]),
            )
            try:
                owner = channel.guild.get_member(closing["owner"]) or await channel.guild.fetch_member(closing["owner"])
                await channel.set_permissions(owner, overwrite=overwrite, reason="Support ticket close did not finish")
            except discord.NotFound:
                pass
            except discord.HTTPException:
                LOGGER.exception("Could not restore access to support ticket %s", channel.id)
                return
        await self.ticket_state.set_closing(channel.id, None)

    async def recover_ticket_closures(self):
        for key, info in tuple(self.ticket_state.state.items()):
            closing = info.get("_closing")
            if not closing:
                continue
            channel = self.bot.get_channel(int(key))
            if not isinstance(channel, discord.TextChannel):
                continue
            async with self.ticket_state.channel_lock(channel.id):
                info = self.ticket_state.registration(channel.id)
                if not info or not info.get("_closing"):
                    continue
                if not info.get("_transcript"):
                    await self._restore_interrupted_close(channel, info["_closing"])
                    continue
                actor = channel.guild.get_member(closing["actor"]) or discord.Object(id=closing["actor"])
                prepared = {"guild": channel.guild, "channel": channel, "actor": actor, "via": closing["via"]}
                async def report(message):
                    LOGGER.warning("Support ticket %s recovery: %s", channel.id, message)
                await self._finish_support_close(prepared, report, None, info["_transcript"])

    async def _close_support_ticket(self, prepared: dict[str, object],
                                    report) -> dict[str, object]:
        guild = prepared["guild"]
        channel = prepared["channel"]
        transcript_status_message: discord.Message | None = None
        try:
            transcript_status_message = await channel.send(
                embed=build_status_embed("Saving Transcript", discord.Color.gold())
            )

            owner_member = prepared["owner"]
            try:
                transcript = await chat_exporter.export(channel, limit=None, tz_info="UTC", raise_exceptions=True)
            except Exception:
                LOGGER.exception("Transcript export failed for support ticket %s", channel.id)
                transcript = None
            if transcript is None:
                await transcript_status_message.edit(
                    embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                )
                await report("I couldn't generate the transcript for this ticket. Try again in a moment.")
                return {"status": "partial", "issue": "I couldn't generate the transcript for this ticket. Try again in a moment."}

            transcript_bytes = transcript.encode()
            max_upload_bytes = guild.filesize_limit if guild else 8 * 1024 * 1024
            if len(transcript_bytes) > max_upload_bytes:
                LOGGER.warning(
                    "Transcript too large to upload for #%s (%s bytes > %s bytes)",
                    channel.name,
                    len(transcript_bytes),
                    max_upload_bytes,
                )
                await transcript_status_message.edit(
                    embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                )
                issue = "I couldn't generate the transcript for this ticket. Try again in a moment."
                await report(issue)
                return {"status": "partial", "issue": issue}
            transcript_file = discord.File(io.BytesIO(transcript_bytes), filename=f"transcript-{channel.name}.html")

            try:
                messages = [msg async for msg in channel.history(limit=1000)]
            except discord.NotFound:
                LOGGER.warning(
                    "Support ticket channel %s was deleted before history fetch; continuing with 0 messages.",
                    channel.id,
                )
                messages = []

            _, participant_summary = transcript_participants(messages)

            owner_id = prepared["ticket_info"].get("owner")
            ticket_owner = owner_member.mention if owner_member else f"<@{owner_id}>"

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
            detail_embed.add_field(name="Ticket Name", value=channel.name, inline=True)
            detail_embed.add_field(name="Messages", value=str(len(messages)), inline=True)
            detail_embed.add_field(
                name="Participants",
                value=participant_summary,
                inline=True,
            )
            panel = prepared["ticket_info"].get("panel")
            if panel:
                detail_embed.add_field(name="Panel Name", value=panel, inline=True)
            ticket_type = "Promotion Ticket" if prepared["source"] == "examination" else "Support Ticket"
            detail_embed.set_footer(text=f"Ticket closed • {ticket_type}")

            log_channel_id = prepared["log_channel_id"]
            log_channel = guild.get_channel(log_channel_id)
            if log_channel is None:
                await transcript_status_message.edit(
                    embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                )
                await report("The transcript log channel hasn't been set up.")
                return {"status": "partial", "issue": "The transcript log channel hasn't been set up."}

            log_message = await log_channel.send(
                embed=detail_embed,
                file=transcript_file,
                view=self._build_transcript_link_view(),
            )
            saved = {"channel": log_channel_id, "message": log_message.id}
            if not await self.ticket_state.save_transcript(channel.id, log_channel_id, log_message.id):
                return {"status": "partial", "issue": "That isn't available any more. Open the list again."}
            return await self._finish_support_close(prepared, report, transcript_status_message, saved)

        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Failed during close flow for channel %s", channel.id)
            if transcript_status_message is not None:
                try:
                    await transcript_status_message.edit(
                        embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red())
                    )
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    LOGGER.warning(
                        "Could not update transcript status message for support ticket %s",
                        channel.id,
                    )
            await report("I couldn't save the transcript. Try again in a moment.")

        return {"status": "partial", "issue": "I couldn't save the transcript. Try again in a moment."}

    async def _finish_support_close(self, prepared, report, transcript_status_message, saved):
        channel, actor = prepared["channel"], prepared["actor"]
        log_channel_id = saved["channel"]
        try:
            await channel.send(
                embed=discord.Embed(
                    description="```\nSupport Ticket Controls\n```",
                    color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
                ),
                view=self.build_confirm_view(),
            )
            await self.ticket_state.transition(
                channel.id, "closed", actor_id=actor.id, via=prepared.get("via", "command"),
            )
            try:
                await channel.send(embed=build_status_embed(
                    f"Ticket Closed by <@{actor.id}>", discord.Color.gold(),
                ))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                LOGGER.warning("Could not post close notice for support ticket %s", channel.id)

            transcript_saved_text = f"Transcript saved to <#{log_channel_id}>"
            try:
                if transcript_status_message is not None:
                    await transcript_status_message.edit(
                        embed=build_status_embed(transcript_saved_text, discord.Color.green())
                    )
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
                LOGGER.exception(
                    "Transcript saved, but its status message could not be updated for support ticket %s",
                    channel.id,
                )
                await report(transcript_saved_text)

            return {"status": "complete", "log_channel_id": log_channel_id,
                    "log_message_id": saved["message"], "transcript_uploaded": True}
        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Failed during close flow for channel %s", channel.id)
            await report(f"Transcript saved to <#{log_channel_id}>\n"
                         f"https://discord.com/channels/{prepared['guild'].id}/{log_channel_id}/{saved['message']}")
            if transcript_status_message is not None:
                try:
                    await transcript_status_message.edit(
                        embed=build_status_embed(f"Transcript saved to <#{log_channel_id}>", discord.Color.green())
                    )
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    LOGGER.warning(
                        "Could not update transcript status message for support ticket %s",
                        channel.id,
                    )
            await report("That isn't available any more. Open the list again.")

        return {"status": "partial", "issue": "That isn't available any more. Open the list again."}

    async def _reopen_ticket(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        channel = interaction.channel
        owner_member: discord.Member | None = None
        restored = False
        if guild is not None and isinstance(channel, discord.TextChannel):
            owner_member, restored = await self.reopen_support_ticket(guild, channel, interaction.user)

        if not restored:
            await interaction.response.send_message("That ticket couldn't be reopened.", ephemeral=True)
            return

        embed = build_reopened_ticket_embed(
            owner_member, interaction.user, footer="Support Ticket Controls",
        )
        await interaction.response.edit_message(embed=embed, view=None)

    @app_commands.command(name="close", description="Close this ticket and save the transcript.")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def close(self, interaction: discord.Interaction):
        await self._handle_close_ticket(interaction)
