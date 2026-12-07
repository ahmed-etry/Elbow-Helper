"""Confirmed CWL bonus review decisions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.infrastructure.ai import AgentToolDefinition
from elbow_helper.features.cwl.config import CWL_HQ_CHANNEL_ID

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome, embed_text
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_CWL_BONUS_REVIEW_STATUS, ACTION_CWL_BONUS_REVIEW_SOURCE, ACTION_CWL_BONUS_REVIEW_LABEL, ACTION_CWL_BONUS_REVIEW_POST


def cwl_bonus_review_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="review_cwl_bonus",
        description="Complete, skip or hold a clan's existing CWL bonus review.",
        parameters={"type": "object", "properties": {
            "clan_code": {"type": "string"},
            "mode": {"type": "string", "enum": ["review", "final"]},
            "month_key": {"type": "integer", "minimum": 1},
            "decision": {"type": "string", "enum": ["grant", "skip", "hold"]},
            "source": {"type": "string", "enum": ["scan", "link", "text"]},
            "source_text": {"type": "string"},
        }, "required": ["clan_code", "decision"], "additionalProperties": False},
    ), prepare_cwl_bonus_review, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("clan_code", "clan"),),
            source_scope="request_context",
            filter_fields=("mode", "month_key", "decision", "source", "source_text"),
        ),
            ),)


async def prepare_cwl_bonus_review(context: AgentRequestContext,
                                   values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("CwlManagement")
    if workflow is None:
        raise ActionRefused('That CWL bonus review is unavailable.')
    clan_code = values["clan_code"]
    mode = values.get("mode", "review")
    month_key = values.get("month_key") or workflow.bonus_current_month_key()
    state = workflow.bonus_review_state(clan_code, mode=mode, month_key=month_key)
    if state is None or state["closed"] or state["clan"].get("status") == "completed":
        raise ActionRefused('That CWL bonus review is unavailable.')
    decision = values["decision"]
    candidate = None
    source = values.get("source", "scan")
    source_text = values.get("source_text", "")
    if decision == "grant":
        candidate, issue = await workflow.prepare_bonus_review_candidate(
            clan_code, month_key=month_key, source=source, text=source_text)
        if candidate is None:
            raise ActionRefused(issue or 'That CWL bonus review is unavailable.')
    bonus = f"{clan_code}'s {mode} CWL bonus for {state['month_label']}"
    if candidate is not None:
        members = ", ".join(f"<@{member_id}>" for member_id in candidate.recipient_ids)
        line = f"🏆 Grant {bonus} to {members}"
    elif decision == "skip":
        line = f"🏆 Skip {bonus}"
    else:
        line = f"🏆 Put {bonus} on hold"
    lines = [line]
    details = [ACTION_CWL_BONUS_REVIEW_STATUS.format(
        old=state["clan"].get("status", "not started"), new=decision)]
    message_body = None
    if candidate is not None:
        lines.append(ACTION_CWL_BONUS_REVIEW_SOURCE.format(
            source=candidate.source_url or source))
        preview = workflow.bonus_review_preview(candidate)
        for field in preview.fields:
            if field.name == "Rewards":
                details.extend(line for line in str(field.value).splitlines() if line.strip())
        details.append(ACTION_CWL_BONUS_REVIEW_POST)
        message_body = slice(len(details), None)
        details.extend(candidate.source_text.split("\n"))

    async def recheck() -> str | None:
        live = workflow.bonus_review_state(clan_code, mode=mode, month_key=month_key)
        if live is None:
            return "That CWL bonus review no longer exists."
        if live["closed"]:
            return "That CWL bonus review is closed."
        if live["clan"].get("status") != state["clan"].get("status"):
            return "The clan's CWL bonus review status changed after the card was shown."
        if candidate is not None:
            source_kind = "link" if source == "scan" else source
            text = candidate.source_url if source == "scan" else source_text
            fresh, _ = await workflow.prepare_bonus_review_candidate(
                clan_code, month_key=month_key, source=source_kind, text=text)
            if fresh is None:
                return "The bonus post on the card is no longer available for that review."
            if (fresh.source_text, fresh.recipient_ids) != (candidate.source_text, candidate.recipient_ids):
                return "The bonus post or the rewards on the card changed."
        return None

    async def run() -> ActionOutcome:
        if decision == "grant":
            status, detail = await workflow.complete_bonus_review(
                state["board_key"], candidate, context.member)
            if status != "complete":
                raise ActionRefused(str(detail or 'That CWL bonus review is unavailable.'))
            result = workflow.bonus_review_result(candidate, detail, context.member)
            return ActionOutcome("complete", "private", text=f"Granted {bonus} to {members}.\n{embed_text(result)}")
        status = "skipped" if decision == "skip" else "on_hold"
        try:
            await workflow.set_bonus_review_status(
                state["board_key"], clan_code, status, context.member)
        except ValueError as error:
            raise ActionRefused(str(error)) from error
        text = f"Skipped {bonus}." if decision == "skip" else f"Put {bonus} on hold."
        return ActionOutcome("complete", "private", text=text)

    context.state.proposed_changes.append(PreparedAction(
        "review_cwl_bonus", {"clan_code": clan_code, "mode": mode,
                              "month_key": month_key, "decision": decision},
        ChangePreview((), recheck, summary=ACTION_CWL_BONUS_REVIEW_LABEL,
                      details=(*lines, *details), message_body=(
                          slice(len(lines) + message_body.start, None) if message_body else None),
                      detail_sources=frozenset({CWL_HQ_CHANNEL_ID})
                      | frozenset({candidate.source_channel_id} if candidate is not None
                                  and candidate.source_channel_id is not None else ())),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
