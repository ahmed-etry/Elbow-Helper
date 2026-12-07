"""Confirmed leadership changes to a promotion route."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import discord
from elbow_helper.configuration.channels import EXAMINATION_ROOM
from elbow_helper.features.examination.intake.logic import PROMO_SOURCES, is_valid_route, valid_targets_for_source
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome, embed_text
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_PROMOTION_ROUTE_LINE, ACTION_FIELD_CHANGE, ACTION_PROMOTION_ROUTE_REVIEW, ACTION_PROMOTION_ROUTE_PROMPT, ACTION_PROMOTION_ROUTE_LABEL
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, check_view_access, resolve_channel


def promotion_route_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="read_promotion_review",
        description="Read an active promotion review's details or your availability overlap.",
        parameters={"type": "object", "properties": {
            "ticket_channel_id": {"type": "integer", "minimum": 1},
            "view": {"type": "string", "enum": ["details", "availability"]},
        }, "required": ["ticket_channel_id", "view"], "additionalProperties": False},
        usage_note="Requires an active routing review. For historical examination status use read_accessible_examination_cases, then read_examination_case_report.",
    ), read_promotion_review,
        contract=CapabilityContract(
            entity_fields=(("ticket_channel_id", "examination_ticket_channel"),),
            source_scope="channel_status",
            channel_fields=("ticket_channel_id",),
            result_channel_fields=("ticket_channel_id", "review_channel_id"),
            filter_fields=("view",),
        ),
            ),
        RegisteredAgentTool(AgentToolDefinition(
        name="change_promotion_route",
        description="Change the current clan and target for a promotion review.",
        parameters={"type": "object", "properties": {
            "ticket_channel_id": {"type": "integer", "minimum": 1},
            "from_clan": {"type": "string", "enum": list(PROMO_SOURCES)},
            "to_clan": {"type": "string", "enum": sorted({
                target for source in PROMO_SOURCES
                for target in valid_targets_for_source(source)})},
        }, "required": ["ticket_channel_id", "from_clan", "to_clan"],
            "additionalProperties": False},
    ), prepare_promotion_route, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("ticket_channel_id", "examination_ticket_channel"),),
            source_scope="request_context",
            channel_fields=("ticket_channel_id",),
            filter_fields=("from_clan", "to_clan"),
        ),
        ),)


async def read_promotion_review(context: AgentRequestContext,
                                values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("Examination")
    if workflow is None or not workflow.can_change_promotion_route(context.member):
        return {"error": "That promotion request isn't available."}
    case = workflow.promotion_route_snapshot(values["ticket_channel_id"])
    if case is None or not case.get("routing_message_id"):
        return {"error": "That promotion request isn't available."}
    ticket = await resolve_channel(context, values["ticket_channel_id"])
    review = await resolve_channel(context, EXAMINATION_ROOM)
    for channel in (ticket, review):
        check_view_access(channel, context.member, context.guild.me)
    try:
        embed = workflow.build_promotion_review_details(
            case, context.member, context.guild,
            overlap_only=values["view"] == "availability")
    except ValueError as exc:
        return {"error": str(exc)}
    await require_evidence_access(context)
    context.state.source_channels.update((ticket.id, review.id))
    return {"ticket_channel_id": ticket.id, "review_channel_id": review.id,
            "text": embed_text(embed)}


async def prepare_promotion_route(context: AgentRequestContext,
                                  values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("Examination")
    if workflow is None or not workflow.can_change_promotion_route(context.member):
        raise ActionRefused("That promotion request isn't available.")
    case = workflow.promotion_route_snapshot(values["ticket_channel_id"])
    if case is None:
        raise ActionRefused("That promotion request isn't available.")
    ticket = await resolve_channel(context, values["ticket_channel_id"])
    review = await resolve_channel(context, EXAMINATION_ROOM)
    if not isinstance(ticket, discord.TextChannel):
        raise ActionRefused("That promotion request isn't available.")
    for channel in (ticket, review):
        check_bot_post_access(channel, context.guild.me)
    from_clan, to_clan = values["from_clan"], values["to_clan"]
    if not is_valid_route(from_clan, to_clan):
        return {"status": "needs_input", "issue": "That promotion isn't available from the selected clan.",
                "valid_targets": valid_targets_for_source(from_clan)}
    if case.get("from_clan") == from_clan and case.get("to_clan") == to_clan:
        return {"status": "no_change"}
    lines = [ACTION_PROMOTION_ROUTE_LINE.format(
        channel=ticket.mention, from_clan=from_clan, to_clan=to_clan)]
    details = (ACTION_FIELD_CHANGE.format(
        field="Current clan", old=case.get("from_clan") or "Not set", new=from_clan),
        ACTION_FIELD_CHANGE.format(
            field="Promotion target", old=case.get("to_clan") or "Not set", new=to_clan))
    lines.append(ACTION_PROMOTION_ROUTE_REVIEW.format(channel=review.mention))
    if case.get("availability_prompt_id"):
        lines.append(ACTION_PROMOTION_ROUTE_PROMPT.format(
            channel=ticket.mention))

    routing_message_id = int(case.get("routing_message_id") or 0)

    async def recheck() -> str | None:
        nonlocal routing_message_id
        if not workflow.can_change_promotion_route(context.member):
            return "The requester can no longer change promotion routes."
        for channel in (ticket, review):
            check_bot_post_access(channel, context.guild.me)
        live = workflow.promotion_route_snapshot(ticket.id)
        if live is None:
            return "That promotion request no longer exists."
        if any(live.get(key) != case.get(key) for key in ("from_clan", "to_clan")):
            return "The promotion route on the card changed."
        if bool(live.get("availability_prompt_id")) != bool(case.get("availability_prompt_id")):
            return "Whether there is an availability prompt to retire changed."
        routing_message_id = int(live.get("routing_message_id") or 0)
        return None

    async def run() -> ActionOutcome:
        try:
            await workflow.change_promotion_route(
                ticket_channel_id=ticket.id,
                routing_message_id=routing_message_id,
                from_clan=from_clan, to_clan=to_clan,
                actor=context.member, via="agent",
            )
        except ValueError as error:
            raise ActionRefused(str(error)) from error
        return ActionOutcome("complete", "private", text=(
            f"Promotion request in {ticket.mention} changed to {from_clan} → {to_clan}."))

    context.state.proposed_changes.append(PreparedAction(
        "change_promotion_route", {"ticket_channel_id": ticket.id},
        ChangePreview(tuple(lines), recheck, summary=ACTION_PROMOTION_ROUTE_LABEL,
                      details=details, preview_only_sources=frozenset({ticket.id, review.id})),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
