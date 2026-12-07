"""Confirmed Clan Castle status changes on CWL thread boards."""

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
        description="Use the CWL Status controls for an authorized requester to mark prep Clan Castles filled, partial or empty.",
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
    if workflow is None or not workflow.can_change_cc_status(context.member):
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    snapshot = await workflow.cc_status_snapshot(values["clan_code"])
    if snapshot is None or not snapshot["sticky_message_id"]:
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    if snapshot["status"] == values["status"]:
        return {"status": "no_change"}
    thread = await resolve_channel(context, snapshot["thread_id"])
    check_bot_post_access(thread, context.guild.me)
    lines = (ACTION_CC_STATUS_LINE.format(clan=values["clan_code"],
                                          round=snapshot["round"],
                                          season=snapshot["season"], new=values["status"]),
             ACTION_CC_STATUS_FIELD.format(old=snapshot["status"] or "empty"))

    sticky_message_id = snapshot["sticky_message_id"]

    async def recheck() -> str | None:
        nonlocal sticky_message_id
        if not workflow.can_change_cc_status(context.member):
            return "The requester can no longer change CWL Clan Castle status."
        check_bot_post_access(thread, context.guild.me)
        live = await workflow.cc_status_snapshot(values["clan_code"])
        if live is None or not live["sticky_message_id"]:
            return "The active CWL Clan Castle status board is no longer available."
        if live["thread_id"] != snapshot["thread_id"]:
            return "The active CWL status board moved to a different thread."
        if any(live[key] != snapshot[key] for key in ("war_tag", "round", "season")):
            return "The CWL preparation round on the card is no longer active."
        if live["status"] != snapshot["status"]:
            return "The Clan Castle status on the card changed."
        sticky_message_id = live["sticky_message_id"]
        return None

    async def run() -> ActionOutcome:
        ok, message = await workflow.set_cwl_cc_status(
            values["clan_code"], values["status"], context.member,
            thread.id, sticky_message_id)
        if not ok:
            raise ActionRefused(message)
        return ActionOutcome("complete", "private", text=(f"{values['clan_code']}'s day {snapshot['round']} Clan Castle status "
                                    f"for {snapshot['season']} is **{values['status']}**."),
                              after={"status": values["status"],
                                     "war_tag": snapshot["war_tag"]})

    context.state.proposed_changes.append(PreparedAction(
        "set_cwl_cc_status", {"clan_code": values["clan_code"]},
        ChangePreview(lines[:1], recheck, summary=ACTION_CC_STATUS_LABEL,
                      details=(lines[1],), preview_only_sources=frozenset({thread.id}),
                      before={"status": snapshot["status"] or "empty",
                              "war_tag": snapshot["war_tag"]}), run,
    ))
    return {"status": "confirmation_required"}


async def prepare_cc_status_undo(context: AgentRequestContext,
                                 log: Mapping[str, Any]) -> PreparedAction:
    workflow = context.bot.get_cog("CwlManagement")
    if workflow is None or not workflow.can_change_cc_status(context.member):
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    clan = log["targets"]["clan_code"]
    snapshot = await workflow.cc_status_snapshot(clan)
    if snapshot is None or snapshot["war_tag"] != log["after"]["war_tag"] or (
            snapshot["status"] != log["after"]["status"]):
        raise ActionRefused("That CWL Clan Castle status isn't available.")
    thread = await resolve_channel(context, snapshot["thread_id"])
    check_bot_post_access(thread, context.guild.me)
    prior = log["before"]["status"]
    lines = (ACTION_CC_STATUS_LINE.format(clan=clan, round=snapshot["round"],
                                          season=snapshot["season"], new=prior),
             ACTION_CC_STATUS_FIELD.format(old=snapshot["status"]))

    sticky_message_id = snapshot["sticky_message_id"]

    async def recheck() -> str | None:
        nonlocal sticky_message_id
        if not workflow.can_change_cc_status(context.member):
            return "The requester can no longer change CWL Clan Castle status."
        check_bot_post_access(thread, context.guild.me)
        live = await workflow.cc_status_snapshot(clan)
        if live is None or not live["sticky_message_id"]:
            return "The active CWL Clan Castle status board is no longer available."
        if live["thread_id"] != snapshot["thread_id"]:
            return "The active CWL status board moved to a different thread."
        if any(live[key] != snapshot[key] for key in ("war_tag", "round", "season")):
            return "The CWL preparation round on the card is no longer active."
        if live["status"] != snapshot["status"]:
            return "The Clan Castle status on the card changed."
        sticky_message_id = live["sticky_message_id"]
        return None

    async def run() -> ActionOutcome:
        ok, message = await workflow.set_cwl_cc_status(
            clan, prior, context.member, thread.id, snapshot["sticky_message_id"])
        if not ok:
            raise ActionRefused(message)
        return ActionOutcome("complete", "private", text=(f"{clan}'s day {snapshot['round']} Clan Castle status "
                                    f"for {snapshot['season']} is **{prior}**."),
                              after={"status": prior, "war_tag": snapshot["war_tag"]})

    return PreparedAction(
        "undo_cwl_cc_status", {"clan_code": clan},
        ChangePreview(lines[:1], recheck, summary=ACTION_CC_STATUS_LABEL,
                      details=(lines[1],), preview_only_sources=frozenset({thread.id}),
                      before=log["after"]), run,
    )


UNDO_HANDLERS = {
    'set_cwl_cc_status': prepare_cc_status_undo,
    'undo_cwl_cc_status': prepare_cc_status_undo,
}
