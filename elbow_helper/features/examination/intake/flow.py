"""Guide applicants through promotion questions and reminders."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import discord

from elbow_helper.domain.town_halls import TOWN_HALL_LEVELS

from .logic import (
    PROMO_SOURCES,
    _now_iso,
    apply_completed_route,
    default_case_fields,
    is_valid_route,
    requires_exam,
    route_summary,
)
from .route_changes import PromotionRouteChangeMixin
from .view import PromoIntakeView, PromoRouteChangeView


class ExaminationPromoIntakeMixin(PromotionRouteChangeMixin):
    def _ensure_promo_intake_defaults(self, case: Dict[str, Any]) -> Dict[str, Any]:
        for key, value in default_case_fields().items():
            case.setdefault(key, value)
        return case

    def _promo_case_for_interaction(self, interaction: discord.Interaction) -> Optional[Dict[str, Any]]:
        if interaction.channel_id is None:
            return None
        case = self._get_case(interaction.channel_id)
        if not case or case.get("type") != "clan_promo":
            return None
        self._ensure_promo_intake_defaults(case)
        if interaction.message and case.get("intake_message_id") and interaction.message.id != case.get("intake_message_id"):
            return None
        return case

    @staticmethod
    def _promo_is_opener(interaction: discord.Interaction, case: Dict[str, Any]) -> bool:
        return bool(case.get("opener_id")) and interaction.user.id == case.get("opener_id")

    def _touch_promo_case(self, case: Dict[str, Any]) -> None:
        now_iso = _now_iso()
        case["intake_started_at"] = case.get("intake_started_at") or now_iso
        case["intake_last_interaction_at"] = now_iso

    def _promo_intro_text(self) -> str:
        return (
            "I'll ask a few questions about your promotion, then send the request "
            "to the right team. Select **Continue** when you're ready."
        )

    def _promo_from_text(self) -> str:
        return "Which clan are you currently in?"

    def _promo_to_text(self) -> str:
        return "Which clan do you want to promote to?"

    def _promo_th_text(self) -> str:
        return "Choose your Town Hall level below. I couldn't read it from the ticket."

    def _promo_confirmation_text(self, case: Dict[str, Any]) -> str:
        from_clan = case.get("from_clan") or "Unknown"
        to_clan = case.get("to_clan") or "Unknown"
        th_level = case.get("th_level") or "?"
        return f"Confirm your promotion from **{from_clan}** to **{to_clan}** at **TH{th_level}**."

    def _promo_exam_handoff_text(self) -> str:
        return "This promotion requires an exam. Add your availability next so an examiner can find a time with you."

    def _promo_no_exam_handoff_text(self) -> str:
        return "Your request will go to leadership for review."

    def _promo_reminder_text(self, opener_mention: str) -> str:
        return (
            f"{opener_mention} your promotion request still needs one more step. "
            "Return to the ticket to continue."
        )

    def _build_promo_intake_content(
        self,
        case: Dict[str, Any],
    ) -> str:
        state = str(case.get("intake_state") or "pending")
        if state == "pending":
            return self._promo_intro_text()
        if state == "th_recovery":
            return self._promo_th_text()
        if state == "selecting_from":
            return self._promo_from_text()
        if state == "selecting_to":
            return self._promo_to_text()
        if state == "confirming":
            return self._promo_confirmation_text(case)
        if state == "complete":
            if case.get("exam_required"):
                return self._promo_exam_handoff_text()
            return self._promo_no_exam_handoff_text()
        return self._promo_intro_text()

    def _build_promo_intake_view(self, case: Dict[str, Any]) -> discord.ui.View:
        if case.get("intake_state") == "complete":
            return PromoRouteChangeView(self)
        return PromoIntakeView(self, case=case)

    async def _delete_promo_reminder_message(
        self,
        channel: discord.TextChannel,
        case: Dict[str, Any],
    ) -> None:
        reminder_id = case.get("intake_reminder_message_id")
        if not reminder_id:
            return
        case["intake_reminder_message_id"] = None
        self._save()
        try:
            msg = await channel.fetch_message(reminder_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        try:
            await msg.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    async def _render_promo_intake_message(
        self,
        channel: discord.TextChannel,
        case: Dict[str, Any],
    ) -> Optional[discord.Message]:
        content = self._build_promo_intake_content(case)
        view = self._build_promo_intake_view(case)
        message_id = case.get("intake_message_id")
        if message_id:
            try:
                msg = await channel.fetch_message(message_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                msg = None
            if msg is not None:
                result = await self.bot.publishing.edit_message(msg, content=content, embed=None, view=view)
                return msg if result else None
        msg = await channel.send(content=content, view=view)
        case["intake_message_id"] = msg.id
        self._save()
        return msg

    async def _ensure_promo_intake_message(
        self,
        channel: discord.TextChannel,
        case: Dict[str, Any],
    ) -> None:
        self._ensure_promo_intake_defaults(case)
        if not case.get("intake_started_at"):
            case["intake_started_at"] = _now_iso()
        if not case.get("intake_last_interaction_at"):
            case["intake_last_interaction_at"] = case["intake_started_at"]
        self._save()
        await self._render_promo_intake_message(channel, case)

    async def _update_promo_intake_message(self, channel_id: int) -> None:
        case = self._get_case(channel_id)
        if not case or case.get("type") != "clan_promo":
            return
        self._ensure_promo_intake_defaults(case)
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        await self._render_promo_intake_message(channel, case)

    async def _edit_promo_interaction_message(
        self,
        interaction: discord.Interaction,
        case: Dict[str, Any],
    ) -> None:
        content = self._build_promo_intake_content(case)
        view = self._build_promo_intake_view(case)
        await interaction.response.edit_message(content=content, embed=None, view=view)

    async def _handle_promo_start(self, interaction: discord.Interaction) -> None:
        case = self._promo_case_for_interaction(interaction)
        if not case or not self._promo_is_opener(interaction, case):
            await interaction.response.send_message("Only the applicant can complete these steps.", ephemeral=True)
            return
        if str(case.get("intake_state") or "pending") != "pending":
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.defer()
            return
        await self._delete_promo_reminder_message(channel, case)
        self._touch_promo_case(case)
        case["intake_state"] = "selecting_from"
        self._save()
        await self._edit_promo_interaction_message(interaction, case)

    async def _handle_promo_th_select(self, interaction: discord.Interaction, value: str) -> None:
        case = self._promo_case_for_interaction(interaction)
        if not case or not self._promo_is_opener(interaction, case):
            await interaction.response.send_message("Only the applicant can complete these steps.", ephemeral=True)
            return
        if case.get("intake_state") != "th_recovery":
            await interaction.response.defer()
            return
        try:
            th_level = int(value)
        except (TypeError, ValueError):
            await interaction.response.defer()
            return
        if th_level not in range(10, max(TOWN_HALL_LEVELS) + 1):
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.defer()
            return
        await self._delete_promo_reminder_message(channel, case)
        case["th_level"] = th_level
        case["th_level_source"] = "wizard"
        case["intake_state"] = "confirming"
        self._touch_promo_case(case)
        self._save()
        await self._edit_promo_interaction_message(interaction, case)

    async def _handle_promo_from_select(self, interaction: discord.Interaction, value: str) -> None:
        case = self._promo_case_for_interaction(interaction)
        if not case or not self._promo_is_opener(interaction, case):
            await interaction.response.send_message("Only the applicant can complete these steps.", ephemeral=True)
            return
        if case.get("intake_state") != "selecting_from":
            await interaction.response.defer()
            return
        from_clan = str(value or "").upper()
        if from_clan not in PROMO_SOURCES:
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.defer()
            return
        await self._delete_promo_reminder_message(channel, case)
        case["from_clan"] = from_clan
        case["to_clan"] = None
        case["route_summary"] = None
        case["exam_required"] = None
        case["intake_state"] = "selecting_to"
        self._touch_promo_case(case)
        self._save()
        await self._edit_promo_interaction_message(interaction, case)

    async def _handle_promo_to_select(self, interaction: discord.Interaction, value: str) -> None:
        case = self._promo_case_for_interaction(interaction)
        if not case or not self._promo_is_opener(interaction, case):
            await interaction.response.send_message("Only the applicant can complete these steps.", ephemeral=True)
            return
        if case.get("intake_state") != "selecting_to":
            await interaction.response.defer()
            return
        from_clan = str(case.get("from_clan") or "").upper()
        to_clan = str(value or "").upper()
        if not is_valid_route(from_clan, to_clan):
            await interaction.response.defer()
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.defer()
            return
        await self._delete_promo_reminder_message(channel, case)
        apply_completed_route(case, from_clan, to_clan)
        case["intake_state"] = "th_recovery" if not case.get("th_level") else "confirming"
        self._touch_promo_case(case)
        self._save()
        await self._edit_promo_interaction_message(interaction, case)

    async def _handle_promo_back(self, interaction: discord.Interaction) -> None:
        case = self._promo_case_for_interaction(interaction)
        if not case or not self._promo_is_opener(interaction, case):
            await interaction.response.send_message("Only the applicant can complete these steps.", ephemeral=True)
            return
        state = str(case.get("intake_state") or "")
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.defer()
            return
        await self._delete_promo_reminder_message(channel, case)
        if state == "selecting_to":
            case["intake_state"] = "selecting_from"
        elif state == "confirming":
            case["intake_state"] = "th_recovery" if case.get("th_level_source") == "wizard" else "selecting_to"
        elif state == "th_recovery":
            case["intake_state"] = "selecting_to"
        else:
            await interaction.response.defer()
            return
        self._touch_promo_case(case)
        self._save()
        await self._edit_promo_interaction_message(interaction, case)

    async def _handle_promo_confirm(self, interaction: discord.Interaction) -> None:
        case = self._promo_case_for_interaction(interaction)
        if not case or not self._promo_is_opener(interaction, case):
            await interaction.response.send_message("Only the applicant can complete these steps.", ephemeral=True)
            return
        if case.get("intake_state") != "confirming":
            await interaction.response.defer()
            return
        from_clan = str(case.get("from_clan") or "").upper()
        to_clan = str(case.get("to_clan") or "").upper()
        if not is_valid_route(from_clan, to_clan):
            await interaction.response.send_message("That promotion is no longer available. Go back and choose again.", ephemeral=True)
            return
        case["route_summary"] = route_summary(from_clan, to_clan)
        case["exam_required"] = requires_exam(from_clan, to_clan)
        case["intake_state"] = "complete"
        case["intake_completed_at"] = _now_iso()
        self._touch_promo_case(case)
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.defer()
            return
        await self._delete_promo_reminder_message(channel, case)
        self._save()
        await interaction.response.edit_message(
            content=self._build_promo_intake_content(case),
            embed=None,
            view=None,
        )
        await self.route_ticket(channel, "clan_promo")
        updated_case = self._get_case(channel.id)
        if updated_case and updated_case.get("exam_required") is False:
            await self._update_promo_intake_message(channel.id)

    async def _maybe_send_promo_intake_reminder(
        self,
        case: Dict[str, Any],
        ticket_channel: discord.TextChannel,
        *,
        now: datetime,
    ) -> None:
        if case.get("type") != "clan_promo":
            return
        state = str(case.get("intake_state") or "pending")
        if state == "complete":
            return
        last_interaction = case.get("intake_last_interaction_at") or case.get("intake_started_at")
        if not last_interaction:
            return
        try:
            last_dt = datetime.fromisoformat(str(last_interaction))
        except ValueError:
            return
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        else:
            last_dt = last_dt.astimezone(timezone.utc)
        age = now - last_dt
        reminder_count = int(case.get("intake_reminder_count") or 0)
        if reminder_count == 0 and age < timedelta(minutes=30):
            return
        if reminder_count == 1 and age < timedelta(hours=12):
            return
        if reminder_count >= 2:
            return
        await self._delete_promo_reminder_message(ticket_channel, case)
        opener = ticket_channel.guild.get_member(case.get("opener_id")) if ticket_channel.guild else None
        opener_mention = opener.mention if opener else "there"
        reminder = await ticket_channel.send(content=self._promo_reminder_text(opener_mention))
        case["intake_reminder_message_id"] = reminder.id
        case["intake_last_reminder_at"] = _now_iso()
        case["intake_reminder_count"] = reminder_count + 1
        self._save()
