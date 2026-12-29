"""Change promotion routes and keep the controls on existing tickets current."""

from __future__ import annotations

import asyncio
import copy
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import discord

from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.infrastructure.discord.application_emojis import loading_status

from .logic import _now_iso, apply_completed_route, is_valid_route
from .view import PromoRouteChangeConfirmView, PromoRouteChangeView

PROMO_RECONCILE_MIN_INTERVAL_SECONDS = 15 * 60
PROMO_RECONCILE_EDIT_DELAY_SECONDS = 0.75
DEPRECATED_ROUTING_DELETE_DELAY = timedelta(hours=12)


def _message_custom_ids(message: discord.Message) -> set[str]:
    custom_ids: set[str] = set()
    for row in getattr(message, "components", []) or []:
        for component in getattr(row, "children", []) or []:
            custom_id = getattr(component, "custom_id", None)
            if custom_id:
                custom_ids.add(str(custom_id))
    return custom_ids


def _view_custom_ids(view: discord.ui.View | None) -> set[str]:
    if view is None:
        return set()
    return {
        str(child.custom_id)
        for child in view.children
        if getattr(child, "custom_id", None)
    }


async def _sleep_after_reconcile_edit() -> None:
    await asyncio.sleep(PROMO_RECONCILE_EDIT_DELAY_SECONDS)


class PromotionRouteChangeMixin:
    def can_change_promotion_route(self, member: discord.Member) -> bool:
        return self._has_exam_permissions(member)

    def promotion_route_snapshot(self, ticket_channel_id: int) -> Dict[str, Any] | None:
        """Read a promotion case without exposing its mutable state."""
        case = self._get_case(ticket_channel_id)
        return copy.deepcopy(case) if case and case.get("type") == "clan_promo" else None

    async def change_promotion_route(
        self, *, ticket_channel_id: int, routing_message_id: int,
        from_clan: str, to_clan: str, actor: discord.Member, on_ready=None, via: str = "button",
    ) -> None:
        """Change a leadership promotion route for its panel and the agent."""
        case = self._get_case(ticket_channel_id)
        if not case or case.get("type") != "clan_promo":
            raise ValueError("This promotion request is no longer available.")
        if not self.can_change_promotion_route(actor):
            raise ValueError("You don't have permission to use this.")
        from_clan = str(from_clan or "").upper()
        to_clan = str(to_clan or "").upper()
        if not is_valid_route(from_clan, to_clan):
            raise ValueError("That promotion isn't available from the selected clan.")
        ticket_channel = self.bot.get_channel(ticket_channel_id)
        if not isinstance(ticket_channel, discord.TextChannel):
            raise ValueError("The ticket channel is no longer available.")
        routing_message = None
        routing_channel = await self._get_routing_channel()
        if routing_channel:
            try:
                routing_message = await routing_channel.fetch_message(int(routing_message_id))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException, TypeError, ValueError):
                routing_message = None
        if on_ready is not None:
            await on_ready()
        await self._retire_routing_message_for_route_change(
            case, ticket_channel, source_message=routing_message)
        await self._retire_availability_prompt_for_route_change(ticket_channel, case)
        apply_completed_route(case, from_clan, to_clan)
        case["intake_state"] = "complete"
        case["intake_completed_at"] = _now_iso()
        case["intake_last_interaction_at"] = _now_iso()
        self._reset_case_review_state(case, actor.id)
        case["route_change_via"] = via
        self._pending_ticket_retries.pop(ticket_channel.id, None)
        self._pending_ticket_notified.discard(ticket_channel.id)
        self._pending_ticket_failed.discard(ticket_channel.id)
        self._save()
        await self._render_promo_intake_message(ticket_channel, case)
        await self.route_ticket(ticket_channel, "clan_promo")
        updated_case = self._get_case(ticket_channel.id)
        if updated_case and updated_case.get("exam_required") is False:
            await self._update_promo_intake_message(ticket_channel.id)

    def _can_change_promo_route(self, interaction: discord.Interaction, case: Dict[str, Any]) -> bool:
        if not isinstance(interaction.user, discord.Member):
            return False
        opener_id = case.get("opener_id")
        if opener_id and interaction.user.id == opener_id:
            return True
        return self._has_exam_permissions(interaction.user)

    def _build_route_changed_embed(self, case: Dict[str, Any], ticket_channel: discord.TextChannel) -> discord.Embed:
        previous_route = case.get("route_summary")
        if not previous_route and case.get("from_clan") and case.get("to_clan"):
            previous_route = f"{case.get('from_clan')} -> {case.get('to_clan')}"
        embed = discord.Embed(
            title="Promotion Request Changed",
            description="The promotion request is being updated in the ticket, so this review is now closed.",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        embed.add_field(name="Ticket", value=ticket_channel.mention, inline=False)
        if case.get("opener_id"):
            embed.add_field(name="Applicant", value=f"<@{case['opener_id']}>", inline=False)
        embed.add_field(name="Previous Promotion", value=previous_route or "Not provided", inline=False)
        return embed

    def _schedule_deprecated_routing_message_delete(
        self,
        routing_message: discord.Message,
        ticket_channel: discord.TextChannel,
    ) -> None:
        queue = self.state.setdefault("deprecated_routing_messages", [])
        if not isinstance(queue, list):
            queue = []
            self.state["deprecated_routing_messages"] = queue

        message_id = int(routing_message.id)
        channel_id = int(routing_message.channel.id)
        queue[:] = [
            entry
            for entry in queue
            if not (
                isinstance(entry, dict)
                and entry.get("message_id") == message_id
                and entry.get("channel_id") == channel_id
            )
        ]
        queue.append(
            {
                "channel_id": channel_id,
                "message_id": message_id,
                "ticket_channel_id": int(ticket_channel.id),
                "delete_at": (datetime.now(timezone.utc) + DEPRECATED_ROUTING_DELETE_DELAY).isoformat(),
            }
        )
        self._save()

    async def _retire_routing_message_for_route_change(
        self,
        case: Dict[str, Any],
        ticket_channel: discord.TextChannel,
        *,
        source_message: Optional[discord.Message] = None,
    ) -> None:
        routing_message_id = case.get("routing_message_id")
        if not routing_message_id and source_message is None:
            return
        routing_message = source_message
        if routing_message is None:
            routing_channel = await self._get_routing_channel()
            if not routing_channel:
                return
            try:
                routing_message = await routing_channel.fetch_message(int(routing_message_id))
            except (TypeError, ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
                return
        result = await self.bot.publishing.edit_message(
            routing_message,
            content=None,
            embed=self._build_route_changed_embed(case, ticket_channel),
            view=None,
        )
        if result:
            self._schedule_deprecated_routing_message_delete(routing_message, ticket_channel)

    async def _retire_availability_prompt_for_route_change(
        self,
        channel: discord.TextChannel,
        case: Dict[str, Any],
    ) -> None:
        prompt_id = case.get("availability_prompt_id")
        case["availability_prompt_id"] = None
        case["availability"] = ""
        case["availability_windows"] = []
        case["availability_structured"] = None
        case["availability_draft"] = {}
        case["availability_set_at"] = None
        case["availability_set_by"] = None
        self._save()
        if not prompt_id:
            return
        try:
            msg = await channel.fetch_message(int(prompt_id))
        except (TypeError, ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        try:
            await msg.delete()
            return
        except discord.NotFound:
            return
        except (discord.Forbidden, discord.HTTPException):
            pass
        embed = discord.Embed(
            title="Closed",
            description="This step is no longer active.",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        await self.bot.publishing.edit_message(msg, content=None, embed=embed, view=None)

    def _reset_case_for_route_change(self, case: Dict[str, Any], user_id: int) -> None:
        case["from_clan"] = None
        case["to_clan"] = None
        case["route_summary"] = None
        case["exam_required"] = None
        case["intake_state"] = "selecting_from"
        case["intake_completed_at"] = None
        case["intake_last_interaction_at"] = _now_iso()
        self._reset_case_review_state(case, user_id)
        case["route_change_via"] = "button"

    def _reset_case_review_state(self, case: Dict[str, Any], user_id: int) -> None:
        case["routing_message_id"] = None
        case["routing_inflight"] = False
        case["pinged_ids"] = []
        case["pinged_role_ids"] = []
        case["stage"] = "pending"
        case["responded"] = False
        case["applicant_notified"] = False
        case["used_fallback"] = False
        case["field_refreshes"] = 0
        case["route_change_requested_at"] = _now_iso()
        case["route_change_requested_by"] = user_id

    async def _promo_route_change_context(
        self,
        interaction: discord.Interaction,
        case: Optional[Dict[str, Any]] = None,
    ) -> tuple[Dict[str, Any], discord.TextChannel] | None:
        if case is None:
            if interaction.channel_id is None:
                await interaction.response.send_message("This ticket is no longer available.", ephemeral=True)
                return None
            case = self._get_case(interaction.channel_id)
        if not case or case.get("type") != "clan_promo":
            await interaction.response.send_message("This promotion request is no longer available.", ephemeral=True)
            return None
        if not self._can_change_promo_route(interaction, case):
            await interaction.response.send_message("Only the applicant or leadership can change this promotion.", ephemeral=True)
            return None
        ticket_channel_id = case.get("ticket_channel_id") or interaction.channel_id
        ticket_channel = self.bot.get_channel(int(ticket_channel_id)) if ticket_channel_id else None
        if not isinstance(ticket_channel, discord.TextChannel):
            await interaction.response.send_message("The ticket channel is no longer available.", ephemeral=True)
            return None
        return case, ticket_channel

    async def _handle_promo_change_route(self, interaction: discord.Interaction) -> None:
        context = await self._promo_route_change_context(interaction)
        if context is None:
            return
        _, ticket_channel = context
        view = PromoRouteChangeConfirmView(
            self,
            invoker_id=interaction.user.id,
            ticket_channel_id=ticket_channel.id,
        )
        await interaction.response.send_message(
            "Reopen the promotion questions in the ticket and close this review?",
            view=view,
            ephemeral=True,
        )

    async def _execute_promo_change_route(
        self,
        interaction: discord.Interaction,
        *,
        case: Optional[Dict[str, Any]] = None,
    ) -> None:
        context = await self._promo_route_change_context(interaction, case)
        if context is None:
            return
        case, ticket_channel = context
        await interaction.response.defer(ephemeral=True)
        await self._retire_routing_message_for_route_change(case, ticket_channel)
        await self._retire_availability_prompt_for_route_change(ticket_channel, case)
        self._reset_case_for_route_change(case, interaction.user.id)
        self._pending_ticket_retries.pop(ticket_channel.id, None)
        self._pending_ticket_notified.discard(ticket_channel.id)
        self._pending_ticket_failed.discard(ticket_channel.id)
        self._save()

        await self._render_promo_intake_message(ticket_channel, case)
        await interaction.followup.send(
            "The promotion questions are open again in the ticket, and this review is closed.",
            ephemeral=True,
        )

    async def _execute_leadership_promo_route_change(
        self,
        interaction: discord.Interaction,
        *,
        ticket_channel_id: int,
        routing_message_id: int,
        from_clan: str,
        to_clan: str,
    ) -> None:
        if not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("You don't have permission to use this.", ephemeral=True)
            return
        async def ready() -> None:
            await interaction.response.edit_message(
                content=await loading_status(
                    interaction.client, "Updating the promotion request",
                ), view=None,
            )
        try:
            await self.change_promotion_route(
                ticket_channel_id=ticket_channel_id,
                routing_message_id=routing_message_id,
                from_clan=from_clan, to_clan=to_clan,
                actor=interaction.user, on_ready=ready,
            )
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.followup.send("Promotion request updated.", ephemeral=True)

    async def _reconcile_promo_route_controls(self) -> None:
        lock = getattr(self, "_promo_reconcile_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._promo_reconcile_lock = lock
        if lock.locked():
            return

        now = time.monotonic()
        last_ts = float(getattr(self, "_promo_reconcile_last_ts", 0.0) or 0.0)
        if last_ts and now - last_ts < PROMO_RECONCILE_MIN_INTERVAL_SECONDS:
            return
        self._promo_reconcile_last_ts = now

        async with lock:
            await self._reconcile_promo_route_controls_unlocked()

    async def _reconcile_promo_route_controls_unlocked(self) -> None:
        cases = self._get_cases()
        if not cases:
            return
        from ..availability.view import AvailabilityPromptView
        from ..routing.view import ExamRoutingView

        routing_channel = None
        for case in list(cases.values()):
            if not isinstance(case, dict) or case.get("type") != "clan_promo":
                continue
            ticket_channel_id = case.get("ticket_channel_id")
            ticket_channel = self.bot.get_channel(int(ticket_channel_id)) if ticket_channel_id else None
            if not isinstance(ticket_channel, discord.TextChannel):
                continue

            if case.get("intake_state") == "complete":
                intake_message_id = case.get("intake_message_id")
                if intake_message_id:
                    try:
                        msg = await ticket_channel.fetch_message(int(intake_message_id))
                        view = PromoRouteChangeView(self)
                        if _message_custom_ids(msg) != _view_custom_ids(view):
                            await self.bot.publishing.edit_message(msg, view=view)
                            await _sleep_after_reconcile_edit()
                    except (TypeError, ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass

            if case.get("exam_required") is True:
                prompt_id = case.get("availability_prompt_id")
                if prompt_id:
                    try:
                        opener = None
                        opener_id = case.get("opener_id")
                        if opener_id and ticket_channel.guild:
                            opener = ticket_channel.guild.get_member(opener_id)
                        msg = await ticket_channel.fetch_message(int(prompt_id))
                        title = msg.embeds[0].title if msg.embeds else ""
                        if title == "Availability Saved":
                            if _message_custom_ids(msg):
                                await self.bot.publishing.edit_message(msg,
                                    embed=self._build_availability_confirm_embed(case, opener),
                                    view=None,
                                )
                                await _sleep_after_reconcile_edit()
                        else:
                            view = AvailabilityPromptView(self, ticket_channel.id)
                            if _message_custom_ids(msg) != _view_custom_ids(view):
                                await self.bot.publishing.edit_message(msg,
                                    embed=self._build_availability_prompt_embed(case, opener),
                                    view=view,
                                )
                                await _sleep_after_reconcile_edit()
                    except (TypeError, ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass

            routing_message_id = case.get("routing_message_id")
            if routing_message_id:
                if routing_channel is None:
                    routing_channel = await self._get_routing_channel()
                if routing_channel:
                    try:
                        msg = await routing_channel.fetch_message(int(routing_message_id))
                        view = ExamRoutingView(
                            self,
                            ticket_type="clan_promo",
                            exam_required=case.get("exam_required", True),
                        )
                        if _message_custom_ids(msg) != _view_custom_ids(view):
                            await self.bot.publishing.edit_message(msg, view=view)
                            await _sleep_after_reconcile_edit()
                    except (TypeError, ValueError, discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass
