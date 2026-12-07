"""Confirmed action for a transfer queue's clear control."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.discord_actions.safety import resolve_member
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_TRANSFER_CLEAR_LINE, ACTION_TRANSFER_CLEAR_MEMBER, ACTION_TRANSFER_CLEAR_PING, ACTION_TRANSFER_CLEAR_LABEL


def transfer_management_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="clear_transfer_queue",
        description="Use the Transfers Done — Clear Queue button's action for an authorized requester to clear all pending requests for a clan.",
        parameters={"type": "object", "properties": {
            "clan_code": {"type": "string"},
        }, "required": ["clan_code"], "additionalProperties": False},
    ), prepare_clear_transfer_queue, AgentCapabilityEffect.COMMAND,
        ActionClass.IRREVERSIBLE,
        contract=CapabilityContract(
            entity_fields=(("clan_code", "clan"),),
            source_scope="request_context",
        ),
            ),)


async def prepare_clear_transfer_queue(context: AgentRequestContext,
                                       values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("ClanTransfers")
    clan_code = values["clan_code"]
    actor = SimpleNamespace(user=context.member)
    if workflow is None or not workflow._is_queue_manager(actor, clan_code):
        raise ActionRefused('That transfer queue is unavailable.')
    state = workflow.transfer_queue_clear_state(clan_code)
    if state is None:
        raise ActionRefused('That transfer queue is unavailable.')
    lines = [ACTION_TRANSFER_CLEAR_LINE.format(clan=clan_code)]
    lines.extend(ACTION_TRANSFER_CLEAR_MEMBER.format(member=f"<@{member_id}>")
                 for member_id in state["member_ids"])
    if state["ping_message_id"]:
        lines.append(ACTION_TRANSFER_CLEAR_PING.format(
            thread=f"<#{state['thread_id']}>",
        ))

    async def recheck() -> str | None:
        requester = await resolve_member(context.guild, context.member.id, fresh=True)
        if not workflow._is_queue_manager(SimpleNamespace(user=requester), clan_code):
            return "The requester can no longer clear that transfer queue."
        live = workflow.transfer_queue_clear_state(clan_code)
        if live is None:
            return "That transfer queue is no longer available."
        if live["member_ids"] != state["member_ids"]:
            return "The requests that would be removed from the transfer queue changed."
        if bool(live["ping_message_id"]) != bool(state["ping_message_id"]):
            return "Whether a transfer queue ping would be cleared changed."
        if live["ping_message_id"] and live["thread_id"] != state["thread_id"]:
            return "The transfer queue ping to clear is now in a different thread."
        return None

    async def run() -> ActionOutcome:
        text = await workflow.clear_transfer_queue(clan_code, actor_discord_id=context.member.id, via="agent")
        after = workflow.transfer_queue_clear_state(clan_code)
        if state["member_ids"] and after is not None and not after["member_ids"]:
            text = f"Cleared the {clan_code} transfer queue."
        return ActionOutcome("complete", "private", text=text)

    context.state.proposed_changes.append(PreparedAction(
        "clear_transfer_queue", {"clan_code": clan_code},
        ChangePreview(tuple(lines), recheck, summary=ACTION_TRANSFER_CLEAR_LABEL),
        run, action_class=ActionClass.IRREVERSIBLE,
    ))
    return {"status": "confirmation_required"}
