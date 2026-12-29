"""Confirmed raffle ticket purchases from the hub control."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.actions.runner import ActionPreconditionChanged
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_RAFFLE_BUY_LINE, ACTION_RAFFLE_BUY_BALANCE, ACTION_RAFFLE_BUY_LABEL, ACTION_UNDO_CHANGED


def raffle_purchase_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="buy_raffle_ticket",
        description="Use the raffle hub's Buy Ticket action to buy this month's ticket for the requester with their own coins.",
        parameters={"type": "object", "properties": {}, "required": [],
                    "additionalProperties": False},
    ), prepare_raffle_purchase, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(entity_fields=(), source_scope="request_context"),
            ),)


async def prepare_raffle_purchase(context: AgentRequestContext,
                                  values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("Achievements")
    if workflow is None:
        raise ActionRefused('Raffle ticket purchases are unavailable.')
    before = await workflow.raffle_purchase_state(context.member.id)
    if before["issue"]:
        return {"status": "needs_input", "issue": before["issue"]}
    cost = before["cost"]
    coin_word = "coin" if cost == 1 else "coins"
    balance = before["balance"] - cost
    lines = (
        ACTION_RAFFLE_BUY_LINE.format(member=context.member.mention, cost=cost, coin_word=coin_word),
        ACTION_RAFFLE_BUY_BALANCE.format(new=balance, coin_word="coin" if balance == 1 else "coins"),
    )

    def check(live) -> str | None:
        if live["month_key"] != before["month_key"]:
            return "The raffle month rolled over."
        if live["cost"] != cost:
            return "The raffle ticket price changed."
        if live["balance"] != before["balance"]:
            return ACTION_UNDO_CHANGED
        return live["issue"]

    async def recheck() -> str | None:
        return check(await workflow.raffle_purchase_state(context.member.id))

    async def run() -> ActionOutcome:
        ok, message = await workflow.buy_raffle_ticket(context.member.id, check=check)
        if not ok:
            raise ActionPreconditionChanged(message)
        after = await workflow.raffle_purchase_state(context.member.id)
        return ActionOutcome("complete", "private", text=(
            f"Bought this month's raffle ticket for {context.member.mention} for {cost} {coin_word}."),
                              after={"balance": after["balance"],
                                     "has_ticket": True})

    context.state.proposed_changes.append(PreparedAction(
        "buy_raffle_ticket", {"member_id": context.member.id,
                              "month_key": before["month_key"]},
        ChangePreview(lines, recheck, summary=ACTION_RAFFLE_BUY_LABEL,
                      before={"balance": before["balance"],
                              "has_ticket": before["has_ticket"]}),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
