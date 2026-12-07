"""Confirmed end of a recruitment trial."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_TRIAL_END_LINE, ACTION_TRIAL_END_RENAME, ACTION_TRIAL_END_LABEL
from elbow_helper.agent.discord_actions.safety import check_member, check_bot_post_access, resolve_channel


def trial_end_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="end_recruitment_trial",
        description="Carry out the trial list's End Now or the trial-end reminder's action for an authorized requester to end tracking and post the follow-up.",
        parameters={"type": "object", "properties": {
            "ticket_channel_id": {"type": "integer", "minimum": 1},
            "applicant_id": {"type": "integer", "minimum": 1},
        }, "required": ["ticket_channel_id"], "additionalProperties": False},
    ), prepare_trial_end, AgentCapabilityEffect.COMMAND,
        ActionClass.IRREVERSIBLE,
        contract=CapabilityContract(entity_fields=(
                ("ticket_channel_id", "recruitment_ticket_channel"),
                ("applicant_id", "discord_member"),
            ), source_scope="request_context", channel_fields=("ticket_channel_id",)),
            ),)


async def prepare_trial_end(context: AgentRequestContext,
                            values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None or not workflow.can_end_trial(context.member):
        raise ActionRefused("That trial isn't available.")
    snapshot = await workflow.trial_end_snapshot(values["ticket_channel_id"])
    trial, reminder = snapshot["trial"], snapshot["reminder"]
    if not snapshot["channel_name"] or not trial and not reminder:
        raise ActionRefused("That trial isn't available.")
    if reminder and reminder.get("resolved_at"):
        return {"status": "no_change"}
    applicant_id = values.get("applicant_id") or (trial or {}).get("applicant_id") or (
        reminder or {}).get("applicant_id")
    if not applicant_id:
        return {"status": "needs_input", "issue": "Which applicant's trial should end?"}
    if trial and trial.get("applicant_id") and int(trial["applicant_id"]) != applicant_id:
        raise ActionRefused("That trial isn't available.")
    ticket = await resolve_channel(context, values["ticket_channel_id"])
    check_bot_post_access(ticket, context.guild.me)
    member = context.guild.get_member(applicant_id)
    if member is not None:
        check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    for entry in (trial, reminder):
        if not entry:
            continue
        channel_id = entry.get("tracking_channel_id") or entry.get("channel_id")
        if channel_id:
            channel = await resolve_channel(context, int(channel_id))
            check_bot_post_access(channel, context.guild.me)
    lines = [ACTION_TRIAL_END_LINE.format(member=f"<@{applicant_id}>",
                                          channel=ticket.mention)]
    if snapshot["new_name"] and snapshot["new_name"] != snapshot["channel_name"]:
        lines.append(ACTION_TRIAL_END_RENAME.format(
            old=snapshot["channel_name"], new=snapshot["new_name"]))
    details = (workflow.trial_end_followup_text(applicant_id),)

    resolve_reminder = reminder is not None

    async def recheck() -> str | None:
        nonlocal resolve_reminder
        if not workflow.can_end_trial(context.member):
            return "The requester can no longer end recruitment trials."
        check_bot_post_access(ticket, context.guild.me)
        if member is not None:
            check_member(member, context.guild.me, requester=context.member, guild=context.guild)
        live = await workflow.trial_end_snapshot(ticket.id)
        if not live["channel_name"]:
            return "The trial ticket no longer exists."
        if not live["trial"] and not live["reminder"]:
            return "That trial is no longer being tracked."
        if live["reminder"] and live["reminder"].get("resolved_at"):
            return "That trial reminder was already resolved."
        if any(live[key] != snapshot[key] for key in ("channel_name", "new_name")):
            return "The trial ticket rename would differ from the card."
        live_trial = live["trial"]
        if bool(live_trial) != bool(trial):
            return "The active trial record changed after the card was shown."
        live_reminder = live["reminder"]
        if any(int(entry["applicant_id"]) != applicant_id
               for entry in (live_trial, live_reminder) if entry and entry.get("applicant_id")):
            return "The applicant registered for this trial changed."
        for entry in (live_trial, live_reminder):
            channel_id = (entry.get("tracking_channel_id") or entry.get("channel_id")) if entry else None
            if channel_id:
                channel = await resolve_channel(context, int(channel_id))
                check_bot_post_access(channel, context.guild.me)
        resolve_reminder = live_reminder is not None
        return None

    async def run() -> ActionOutcome:
        result = await workflow.complete_trial_end(
            ticket.id, applicant_id, context.member,
            allow_missing=trial is None, resolve_reminder=resolve_reminder, via="agent")
        if not result.ended:
            raise ActionRefused(result.error or "That trial isn't available.")
        return ActionOutcome("complete", "private", text="\n".join(
            (f"Ended <@{applicant_id}>'s trial in {ticket.mention}.", *result.notices)))

    context.state.proposed_changes.append(PreparedAction(
        "end_recruitment_trial", {"ticket_channel_id": ticket.id,
                                  "applicant_id": applicant_id},
        ChangePreview(tuple(lines), recheck, summary=ACTION_TRIAL_END_LABEL, details=details,
                      message_body=slice(None)),
        run, action_class=ActionClass.IRREVERSIBLE,
    ))
    return {"status": "confirmation_required"}
