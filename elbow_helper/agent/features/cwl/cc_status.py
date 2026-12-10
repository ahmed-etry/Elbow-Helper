"""Confirmed Clan Castle status changes on CWL war boards."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.features.cwl.config import CWL_CLAN_TAGS
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_CC_STATUS_LINE, ACTION_CC_STATUS_FIELD, ACTION_CC_STATUS_LABEL
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, resolve_channel


def cwl_cc_status_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="set_cwl_cc_status",
        description="Mark a clan's prep-day Clan Castles filled, partial or empty on its CWL war board.",
        parameters={"type": "object", "properties": {
            "clan_code": {"type": "string", "enum": list(CWL_CLAN_TAGS)},
            "status": {"type": "string", "enum": ["filled", "partial", "empty"]},
        }, "required": ["clan_code", "status"], "additionalProperties": False},
    ), prepare_cc_status, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("clan_code", "clan"),),
            source_scope="request_context",
            filter_fields=("status",),
        ),
            ),)


async def prepare_cc_status(context: AgentRequestContext,
                            values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("CwlManagement")
    clan = values["clan_code"]
    if workflow is None or not workflow.can_change_cc_status(context.member, clan):
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    status = values["status"]
    snapshot = await workflow.cc_status_snapshot(clan)
    if snapshot is None:
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    if snapshot["status"] == status:
        return {"status": "no_change"}
    context.state.proposed_changes.append(await _prepare_change(
        context, workflow, clan, status, snapshot, capability="set_cwl_cc_status",
        before={"status": snapshot["status"], "war_tag": snapshot["war_tag"]},
    ))
    return {"status": "confirmation_required"}


async def prepare_cc_status_undo(context: AgentRequestContext,
                                 log: Mapping[str, Any]) -> PreparedAction:
    workflow = context.bot.get_cog("CwlManagement")
    clan = log["targets"]["clan_code"]
    if workflow is None or not workflow.can_change_cc_status(context.member, clan):
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    snapshot = await workflow.cc_status_snapshot(clan)
    if snapshot is None or snapshot["war_tag"] != log["after"]["war_tag"] or (
            snapshot["status"] != log["after"]["status"]):
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    return await _prepare_change(
        context, workflow, clan, log["before"]["status"], snapshot,
        capability="undo_cwl_cc_status", before=log["after"],
    )


async def _prepare_change(
    context: AgentRequestContext, workflow: Any, clan: str, status: str,
    snapshot: Mapping[str, Any], *, capability: str, before: Mapping[str, Any],
) -> PreparedAction:
    channel = await resolve_channel(context, snapshot["channel_id"])
    check_bot_post_access(channel, context.guild.me)
    line = ACTION_CC_STATUS_LINE.format(
        clan=clan, round=snapshot["round"], season=snapshot["season"], new=status,
    )
    detail = ACTION_CC_STATUS_FIELD.format(old=snapshot["status"])
    message_id = snapshot["message_id"]

    async def recheck() -> str | None:
        nonlocal message_id
        if not workflow.can_change_cc_status(context.member, clan):
            return "The requester can no longer change CWL Clan Castle status."
        check_bot_post_access(channel, context.guild.me)
        live = await workflow.cc_status_snapshot(clan)
        if live is None or live["channel_id"] != channel.id:
            return "The active CWL Clan Castle status board is no longer available."
        if any(live[key] != snapshot[key] for key in ("war_tag", "round", "season")):
            return "The CWL preparation round on the card is no longer active."
        if live["status"] != snapshot["status"]:
            return "The Clan Castle status on the card changed."
        message_id = live["message_id"]
        return None

    async def run() -> ActionOutcome:
        ok, message = await workflow.set_cwl_cc_status(
            clan, status, context.member, channel.id, message_id, snapshot["war_tag"],
            expected_status=snapshot["status"],
        )
        if not ok:
            raise ActionRefused(message)
        return ActionOutcome("complete", "private", text=(f"{clan}'s day {snapshot['round']} Clan Castle status "
                                    f"for {snapshot['season']} is **{status}**."),
                              after={"status": status, "war_tag": snapshot["war_tag"]})

    return PreparedAction(
        capability, {"clan_code": clan},
        ChangePreview((line,), recheck, summary=ACTION_CC_STATUS_LABEL,
                      details=(detail,), preview_only_sources=frozenset({channel.id}),
                      before=before), run,
    )


UNDO_HANDLERS = {
    'set_cwl_cc_status': prepare_cc_status_undo,
    'undo_cwl_cc_status': prepare_cc_status_undo,
}
