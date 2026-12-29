"""Recruitment slash commands and confirmation callbacks."""

from __future__ import annotations

import sqlite3
from typing import Optional

import discord
from discord import app_commands

from elbow_helper.configuration.roles import CORE
from elbow_helper.configuration.roles import LEAD
from elbow_helper.configuration.roles import RECRUITERS
from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import fail
from elbow_helper.infrastructure.discord.interactions import warn

from .acceptance import MAX_NICKNAME_LENGTH
from .config import TRIAL_DAYS_DEFAULT
from .decisions import RARE_STATEMENT_NAMES
from .views import AcceptConfirmationView
from .views import FinalizeConfirmationView

RARE_STATEMENT_CHOICES = [
    app_commands.Choice(name=name, value=template_key)
    for template_key, name in RARE_STATEMENT_NAMES.items()
]


class RecruitmentCommandMixin:
    async def complete_finalize_confirmation(
        self,
        interaction: discord.Interaction,
        payload: dict[str, object],
    ) -> None:
        guild = interaction.guild
        applicant_id = int(payload["applicant_id"])
        applicant = guild.get_member(applicant_id)
        if applicant is None:
            try:
                applicant = await guild.fetch_member(applicant_id)
            except discord.NotFound:
                await warn(interaction, "That applicant is no longer in the server.")
                return
        channel = self.bot.get_channel(int(payload["channel_id"]))
        try:
            prepared = await self.prepare_finalize(applicant, channel, guild)
            if prepared["issue"]:
                await warn(interaction, prepared["issue"])
                return
            confirmation = await self.post_finalize(prepared, actor_id=interaction.user.id)
            await interaction.followup.send(confirmation, ephemeral=True)
        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            self.logger.exception(
                "finalize confirmation failed: invoker=%s target=%s channel=%s",
                interaction.user.id,
                applicant_id,
                payload.get("channel_id"),
            )
            await fail(interaction)

    async def complete_accept_confirmation(
        self,
        interaction: discord.Interaction,
        payload: dict[str, object],
    ) -> None:
        user = interaction.guild.get_member(int(payload["user_id"])) if interaction.guild else None
        if not isinstance(user, discord.Member):
            await warn(interaction, "That applicant is no longer in the server.")
            return

        target_channel = self.bot.get_channel(int(payload["channel_id"])) if payload.get("channel_id") else interaction.channel
        if not isinstance(target_channel, discord.TextChannel):
            await warn(interaction, "Run this command in a server text channel.")
            return

        await self._perform_accept_flow(
            interaction,
            user=user,
            valid_clans=[str(code) for code in payload["valid_clans"]],
            nickname=str(payload["nickname"]),
            days=int(payload["days"]),
            target_channel=target_channel,
            additional_notes=str(payload["additional_notes"]) if payload.get("additional_notes") else None,
            player_tags=[str(tag) for tag in payload["player_tags"]],
        )

    async def _perform_accept_flow(
        self, interaction: discord.Interaction, *, user: discord.Member,
        valid_clans: list[str], nickname: str, days: int,
        target_channel: discord.TextChannel,
        additional_notes: str | None, player_tags: list[str],
    ) -> None:
        try:
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True)
        except (discord.InteractionResponded, discord.NotFound):
            pass
        try:
            result = await self.perform_accept(
                user=user, valid_clans=valid_clans, nickname=nickname,
                days=days, target_channel=target_channel,
                additional_notes=additional_notes, player_tags=player_tags,
                actor_id=interaction.user.id, via="button",
            )
            if result["issue"]:
                await warn(interaction, result["issue"])
            elif result["message"]:
                await warn(interaction, result["message"])
            if result.get("rename_notice"):
                await interaction.followup.send(result["rename_notice"], ephemeral=True)
        except (
            discord.Forbidden, discord.HTTPException, OSError,
            RuntimeError, TypeError, ValueError, sqlite3.Error,
        ):
            self.logger.exception(
                "accept_applicant failed: invoker=%s target=%s",
                interaction.user.id, user.id,
            )
            await fail(interaction)

    @app_commands.command(
        name="accept",
        description="Accept an applicant, link their accounts, and start their trial."
    )
    @app_commands.describe(
        applicant="Applicant to accept.",
        clans="Clan codes to offer.",
        nickname="Nickname to set when you accept them.",
        player_tags="Player tags to link.",
        days="Trial length in days.",
        channel="Applicant ticket to post in. Leave empty to use this channel.",
        additional_notes="Extra note to include in the acceptance message."
    )
    async def accept_applicant(
        self,
        interaction: discord.Interaction,
        applicant: discord.Member,
        clans: str,
        nickname: app_commands.Range[str, 1, MAX_NICKNAME_LENGTH],
        player_tags: str,
        days: int = TRIAL_DAYS_DEFAULT,
        channel: Optional[discord.TextChannel] = None,
        additional_notes: str = None
    ):
        """Accept an applicant, link their accounts, and start their trial."""

        if not any(role.id in (LEAD | RECRUITERS) for role in interaction.user.roles):
            await deny(interaction)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            prepared = await self.prepare_accept(
                user=applicant, clans=clans, nickname=nickname,
                player_tags=player_tags, days=days,
                channel=channel or interaction.channel,
                additional_notes=additional_notes,
            )
            for warning in prepared["warnings"]:
                await interaction.followup.send(warning, ephemeral=True)
            if prepared["issue"]:
                await warn(interaction, prepared["issue"])
                return
            view = AcceptConfirmationView(
                self,
                payload={
                    "user_id": applicant.id,
                    "valid_clans": list(prepared["valid_clans"]),
                    "nickname": nickname,
                    "player_tags": list(prepared["player_tags"]),
                    "days": days,
                    "channel_id": prepared["channel"].id,
                    "additional_notes": additional_notes,
                },
            )
            message = await interaction.followup.send(
                embed=prepared["embed"], view=view, ephemeral=True, wait=True,
            )
            view.bind_message(message)

        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            self.logger.exception(
                "accept_applicant failed: invoker=%s target=%s",
                interaction.user.id,
                applicant.id,
            )
            await fail(interaction)

    @app_commands.command(
        name="decline",
        description="Decline an applicant and send the decision."
    )
    @app_commands.describe(
        applicant="Applicant to decline.",
        channel="Applicant ticket to post in. Leave empty to use this channel.",
        additional_notes="Reason or extra note to include in the decline message."
    )
    async def decline_applicant(
        self,
        interaction: discord.Interaction,
        applicant: discord.Member,
        channel: Optional[discord.TextChannel] = None,
        additional_notes: str = None
    ):
        """Decline an applicant and send the decision."""

        if not any(role.id in (CORE | RECRUITERS) for role in interaction.user.roles):
            await deny(interaction)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            prepared = await self.prepare_decline(
                applicant, channel or interaction.channel, additional_notes,
            )
            if prepared["issue"]:
                await interaction.followup.send(prepared["issue"], ephemeral=True)
                return
            confirmation = await self.post_decline(prepared, actor_id=interaction.user.id)
            await interaction.followup.send(confirmation, ephemeral=True)

        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            self.logger.exception(
                "decline_applicant failed: invoker=%s target=%s channel=%s",
                interaction.user.id,
                applicant.id,
                getattr(channel or interaction.channel, "id", None),
            )
            await fail(interaction)

    @app_commands.command(
        name="checkup",
        description="Start the recruitment conversation with an applicant and include any remaining setup steps."
    )
    @app_commands.describe(
        applicant="Applicant to start the recruitment conversation with.",
        account_linked="Has the applicant linked all of their Clash accounts?",
        channel="Applicant ticket to post in. Leave empty to use this channel.",
        additional_notes="Extra note to include in the recruitment message."
    )
    async def send_checkup(
        self,
        interaction: discord.Interaction,
        applicant: discord.Member,
        account_linked: bool,
        channel: Optional[discord.TextChannel] = None,
        additional_notes: str = None
    ):
        """Send a checkup message to an applicant"""

        if not any(role.id in (CORE | RECRUITERS) for role in interaction.user.roles):
            await deny(interaction)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            prepared = self.prepare_checkup(
                applicant, account_linked, channel or interaction.channel,
                additional_notes,
            )
            if prepared["issue"]:
                await interaction.followup.send(prepared["issue"], ephemeral=True)
                return
            confirmation_msg = await self.post_checkup(prepared, actor_id=interaction.user.id)
            await interaction.followup.send(confirmation_msg, ephemeral=True)

        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            self.logger.exception(
                "send_checkup failed: invoker=%s target=%s channel=%s",
                interaction.user.id,
                applicant.id,
                getattr(channel or interaction.channel, "id", None),
            )
            await fail(interaction)

    @app_commands.command(
        name="finalize",
        description="End a recruit's trial and give them full member access."
    )
    @app_commands.describe(
        applicant="Recruit whose trial is ending.",
        channel="Trial ticket to update. Leave empty to use this channel.",
    )
    async def finalize_applicant(
        self,
        interaction: discord.Interaction,
        applicant: discord.Member,
        channel: Optional[discord.TextChannel] = None,
    ):
        """Finalize an applicant's trial and update channel status"""

        if not any(role.id in (CORE | RECRUITERS) for role in interaction.user.roles):
            await deny(interaction)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            prepared = await self.prepare_finalize(
                applicant, channel or interaction.channel,
                interaction.guild,
            )
            if prepared["issue"]:
                await interaction.followup.send(prepared["issue"], ephemeral=True)
                return
            view = FinalizeConfirmationView(
                self,
                payload={
                    "applicant_id": applicant.id,
                    "channel_id": prepared["channel"].id,
                },
            )
            message = await interaction.followup.send(
                embed=self._build_finalize_confirmation_embed(prepared), view=view, ephemeral=True, wait=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            view.bind_message(message)

        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            self.logger.exception(
                "finalize_applicant failed: invoker=%s target=%s channel=%s",
                interaction.user.id,
                applicant.id,
                getattr(channel or interaction.channel, "id", None),
            )
            await fail(interaction)

    @app_commands.command(
        name="recstatements",
        description="Send an Under 16 or Hyperactive message to an applicant."
    )
    @app_commands.describe(
        message="Recruitment message to send.",
        applicant="Applicant who should receive the message.",
        channel="Applicant ticket to post in. Leave empty to use this channel.",
        additional_notes="Extra note to add below the recruitment message."
    )
    @app_commands.choices(message=RARE_STATEMENT_CHOICES)
    async def recstatements(
        self,
        interaction: discord.Interaction,
        message: app_commands.Choice[str],
        applicant: discord.Member,
        channel: Optional[discord.TextChannel] = None,
        additional_notes: str = None
    ):
        """Send rarely used recruitment statements to applicants"""

        if not any(role.id in (CORE | RECRUITERS) for role in interaction.user.roles):
            await deny(interaction)
            return

        await interaction.response.defer(ephemeral=True)

        try:
            target_channel = channel or interaction.channel

            prepared = self.prepare_recstatement(
                message.value, applicant, target_channel, additional_notes,
            )
            if prepared["issue"]:
                if not isinstance(target_channel, discord.TextChannel):
                    await interaction.followup.send(prepared["issue"], ephemeral=True)
                else:
                    await warn(interaction, prepared["issue"])
                return
            confirmation_msg = await self.post_recstatement(prepared)
            await interaction.followup.send(confirmation_msg, ephemeral=True)

        except (discord.Forbidden, discord.HTTPException, RuntimeError, TypeError, ValueError):
            self.logger.exception(
                "recstatements failed: invoker=%s template=%s target=%s channel=%s",
                interaction.user.id,
                message.value,
                applicant.id,
                getattr(channel or interaction.channel, "id", None),
            )
            await fail(interaction)
