from __future__ import annotations

import logging
from datetime import datetime, timezone

import discord
from discord import app_commands
from elbow_helper.infrastructure.discord.embeds import build_reopened_ticket_embed
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import fail
from elbow_helper.infrastructure.discord.interactions import warn

from elbow_helper.configuration.channels import (
    EXAMINATION_TICKET_CATEGORY,
    EXAM_TRANSCRIPTS,
    RECRUITMENT_TICKET_CATEGORY,
    SUPPORT_TICKET_CATEGORY,
    SUPPORT_TRANSCRIPTS,
    TICKETS_LOG,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import LEAD, PROMOTION_TICKET_MANAGERS, RECRUITERS, SUPPORT_TICKET_MANAGERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX

from .closure import TicketClosureMixin
from .config import SUPPORT_TICKET_PREFIX
from .intake import ticket_team
from .queries import parse_support_owner_id
from .views import SupportTicketCloseView

LOGGER = logging.getLogger(__name__)


class SupportCommandMixin(TicketClosureMixin):
    @staticmethod
    def can_manage_registered_ticket(member, channel, info):
        source = info.get("source", "reactivation")
        if source == "examination":
            allowed = PROMOTION_TICKET_MANAGERS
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
            if (channel.guild.id != GUILD_ID or channel.category_id != RECRUITMENT_TICKET_CATEGORY
                    or not isinstance(member, discord.Member)):
                return False
            allowed = LEAD | RECRUITERS
        else:
            allowed = SUPPORT_TICKET_MANAGERS
        return any(role.id in allowed for role in member.roles)

    def support_reopen_state(self, guild: discord.Guild,
                             channel: discord.TextChannel) -> discord.Member | None:
        """Resolve the ticket owner for the panel and the agent."""
        ticket_info = self.ticket_state.registration(channel.id) or {}
        return self._resolve_support_ticket_owner(guild, channel, ticket_info)

    async def reopen_support_ticket(
        self, guild: discord.Guild, channel: discord.TextChannel,
        actor: discord.Member, *, via="button", controls_id=None,
    ) -> tuple[discord.Member | None, bool]:
        """Restore a ticket owner's messaging access."""
        return await self.reopen_registered_ticket(guild, channel, actor, via=via, controls_id=controls_id)

    def prepare_support_close(self, guild: discord.Guild | None,
                              channel: discord.abc.GuildChannel | None,
                              actor: discord.Member | None) -> dict[str, object]:
        if guild is None or not isinstance(channel, discord.TextChannel):
            return {"issue": "Use this command inside a support ticket."}
        ticket_info = self.ticket_state.registration(channel.id)
        if ticket_info is None:
            return {"issue": "This channel is not a ticket created by Elbow Helper."}
        if (ticket_info.get("source") == "recruitment" or actor is None
                or not self.can_manage_registered_ticket(actor, channel, ticket_info)):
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
            "name": f"{SUPPORT_TICKET_PREFIX}{display_name}",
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

    async def _reopen_ticket(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        channel = interaction.channel
        owner_member: discord.Member | None = None
        restored = False
        if guild is not None and isinstance(channel, discord.TextChannel):
            owner_member, restored = await self.reopen_registered_ticket(
                guild, channel, interaction.user, via="button", controls_id=interaction.message.id,
            )

        if not restored:
            await interaction.response.send_message("That ticket couldn't be reopened.", ephemeral=True)
            return

        info = self.ticket_state.registration(channel.id) or {}
        embed = build_reopened_ticket_embed(
            owner_member, interaction.user, footer=self._controls_title(info.get("source")),
        )
        await interaction.response.edit_message(embeds=[*interaction.message.embeds[:-1], embed], view=None)

    @app_commands.command(name="close", description="Close this ticket and save the transcript.")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def close(self, interaction: discord.Interaction):
        await self._handle_close_ticket(interaction)
