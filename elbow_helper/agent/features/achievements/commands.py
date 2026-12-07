"""Achievements commands."""

from __future__ import annotations
from collections.abc import Mapping
from typing import Any
from elbow_helper.configuration.channels import GENERAL_CHAT
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_ACHIEVEMENT_ANNOUNCE_LINE, ACTION_ACHIEVEMENT_AWARD_LABEL, ACTION_ACHIEVEMENT_AWARD_LINE, ACTION_ACHIEVEMENT_COIN_LINE, ACTION_ACHIEVEMENT_COIN_ADD, ACTION_ACHIEVEMENT_COIN_REMOVE, ACTION_ACHIEVEMENT_COIN_PLURAL, ACTION_ACHIEVEMENT_COIN_SINGULAR, ACTION_ACHIEVEMENT_REMOVE_LABEL, ACTION_ACHIEVEMENT_REMOVE_LINE, ACTION_COIN_GRANT_BALANCE, ACTION_COIN_GRANT_LABEL, ACTION_COIN_GRANT_LINE, ACTION_REASON_LINE, ACTION_TICKET_GRANT_LABEL, ACTION_TICKET_GRANT_LINE, ACTION_RAFFLE_REMOVE_LINE, ACTION_RAFFLE_REMOVE_LABEL
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter
from elbow_helper.agent.discord_actions.safety import find_member, resolve_member


def achievement_workflow(context: Any):
    workflow = context.bot.get_cog("Achievements")
    if workflow is None:
        raise ActionRefused("The raffle is unavailable")
    return workflow


async def _achievement_state(workflow: Any, member_id: int, query: str):
    try:
        state = await workflow.achievement_change_state(member_id, query)
    except ValueError as error:
        raise ActionRefused('More than one achievement matches that name.') from error
    if state is None:
        raise ActionRefused('No achievement matches that name.')
    return state


def _coin_line(action: str, count: int) -> str:
    return ACTION_ACHIEVEMENT_COIN_LINE.format(
        action=action, count=count,
        coin_word=(ACTION_ACHIEVEMENT_COIN_SINGULAR if count == 1
                   else ACTION_ACHIEVEMENT_COIN_PLURAL),
    )


async def prepare_achievement_award(context: Any,
                                    values: Mapping[str, Any]) -> ChangePreview:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        raise ActionRefused('That member is unavailable.')
    state = await _achievement_state(workflow, member.id, values["achievement"])
    if state["completed_date"] is not None:
        raise ActionRefused('That member already has that achievement.')
    silent = bool(values.get("silent", False))
    lines = [ACTION_ACHIEVEMENT_AWARD_LINE.format(
        achievement=state["name"], member=member.mention,
    )]
    if state["reward"]:
        lines.append(_coin_line(ACTION_ACHIEVEMENT_COIN_ADD, state["reward"]))
    announce = not silent and workflow.bot.get_channel(GENERAL_CHAT) is not None
    if announce:
        lines.append(ACTION_ACHIEVEMENT_ANNOUNCE_LINE.format(
            channel=f"<#{GENERAL_CHAT}>",
        ))

    async def recheck() -> str | None:
        await resolve_member(context.guild, member.id)
        live = await _achievement_state(workflow, member.id, values["achievement"])
        if live["id"] != state["id"]:
            return "The selected achievement now refers to a different award."
        if live["completed_date"] is not None:
            return "The member already has that achievement."
        if live["name"] != state["name"]:
            return "The achievement's name changed."
        if live["reward"] != state["reward"]:
            return "The achievement's coin reward changed."
        return None

    return ChangePreview(tuple(lines), recheck, summary=ACTION_ACHIEVEMENT_AWARD_LABEL,
                         before={"achievement": state})


async def run_achievement_award(context: Any,
                                values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        return ActionOutcome.unavailable()
    state = await _achievement_state(workflow, member.id, values["achievement"])
    success, _ = await workflow.manually_award_achievement(
        member.id, state["id"], context.member.display_name,
        bool(values.get("silent", False)),
    )
    if not success:
        return ActionOutcome.unavailable()
    after = await workflow.achievement_change_state(member.id, state["id"])
    if after is None or after["completed_date"] is None:
        raise OSError("Achievement award could not be verified")
    return ActionOutcome("complete", "private", text=f"{member.mention} earned **{state['name']}**.",
                          after={"achievement": after})


async def prepare_achievement_remove(context: Any,
                                     values: Mapping[str, Any]) -> ChangePreview:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        raise ActionRefused('That member is unavailable.')
    state = await _achievement_state(workflow, member.id, values["achievement"])
    if state["completed_date"] is None:
        raise ActionRefused('That member does not have that achievement.')
    lines = [ACTION_ACHIEVEMENT_REMOVE_LINE.format(
        achievement=state["name"], member=member.mention,
    )]
    if state["reward"] and state["reversal_due"]:
        lines.append(_coin_line(ACTION_ACHIEVEMENT_COIN_REMOVE, state["reward"]))

    async def recheck() -> str | None:
        await resolve_member(context.guild, member.id)
        live = await _achievement_state(workflow, member.id, values["achievement"])
        if live["id"] != state["id"]:
            return "The selected achievement now refers to a different award."
        if live["completed_date"] is None:
            return "The member no longer has that achievement."
        if live["completed_date"] != state["completed_date"]:
            return "The achievement was awarded again after the card was shown."
        if live["name"] != state["name"]:
            return "The achievement's name changed."
        old_deduction = state["reward"] if state["reversal_due"] else 0
        live_deduction = live["reward"] if live["reversal_due"] else 0
        if live_deduction != old_deduction:
            return "Removing the achievement would now deduct a different number of coins."
        return None

    return ChangePreview(tuple(lines), recheck, summary=ACTION_ACHIEVEMENT_REMOVE_LABEL,
                         before={"achievement": state})


async def run_achievement_remove(context: Any,
                                 values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        return ActionOutcome.unavailable()
    state = await _achievement_state(workflow, member.id, values["achievement"])
    success, _ = await workflow.manually_remove_achievement(
        member.id, state["id"], context.member.display_name,
    )
    if not success:
        return ActionOutcome.unavailable()
    after = await workflow.achievement_change_state(member.id, state["id"])
    if after is None or after["completed_date"] is not None:
        raise OSError("Achievement removal could not be verified")
    return ActionOutcome("complete", "private", text=f"Removed **{state['name']}** from {member.mention}.",
                          after={"achievement": after})


async def prepare_grant_coins(context: Any,
                              values: Mapping[str, Any]) -> ChangePreview:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        raise ActionRefused('That member is unavailable.')
    category = values["category"]
    amount = max(1, min(int(values["amount"]), 10))
    state = await workflow.manual_coin_grant_state(
        member, category, amount, context.member,
    )
    if state["issue"]:
        raise ActionRefused(state["issue"])

    async def recheck() -> str | None:
        current_member = await resolve_member(context.guild, member.id)
        actor = await resolve_member(context.guild, context.member.id)
        live = await workflow.manual_coin_grant_state(current_member, category, amount, actor)
        return live["issue"]

    return ChangePreview((
        ACTION_COIN_GRANT_LINE.format(
            count=amount,
            coin_word=(ACTION_ACHIEVEMENT_COIN_SINGULAR if amount == 1
                       else ACTION_ACHIEVEMENT_COIN_PLURAL),
            member=member.mention, category=category,
        ),
        ACTION_COIN_GRANT_BALANCE.format(
            old=state["balance"], new=state["balance"] + amount,
        ),
    ), recheck, summary=ACTION_COIN_GRANT_LABEL, before={"coin_state": state},
        details=(ACTION_REASON_LINE.format(reason=values["reason"]),))


async def run_grant_coins(context: Any,
                          values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    actor = await find_member(context.guild, context.member.id)
    if member is None or actor is None:
        return ActionOutcome.unavailable()
    category = values["category"]
    amount = max(1, min(int(values["amount"]), 10))
    before = await workflow.manual_coin_grant_state(
        member, category, amount, actor,
    )
    ok, _ = await workflow.grant_coins_to_member(
        member, category, amount, values["reason"], actor,
    )
    if not ok:
        return ActionOutcome.unavailable()
    after = await workflow.manual_coin_grant_state(
        member, category, amount, actor,
    )
    if after["balance"] != before["balance"] + amount:
        raise OSError("Coin grant could not be verified")
    return ActionOutcome("complete", "private", text=f"Gave {amount} {'coin' if amount == 1 else 'coins'} to {member.mention}.",
                          after={"coin_state": after})


async def prepare_grant_ticket(context: Any,
                               values: Mapping[str, Any]) -> ChangePreview:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        raise ActionRefused('That member is unavailable.')
    state = await workflow.ticket_grant_state(member.id)
    if state["issue"]:
        raise ActionRefused(state["issue"])

    async def recheck() -> str | None:
        await resolve_member(context.guild, member.id)
        live = await workflow.ticket_grant_state(member.id)
        if live["month_key"] != state["month_key"]:
            return "The raffle month rolled over."
        return live["issue"]

    return ChangePreview((
        ACTION_TICKET_GRANT_LINE.format(member=member.mention),
    ), recheck, summary=ACTION_TICKET_GRANT_LABEL,
        before={"ticket_state": state},
        details=(ACTION_REASON_LINE.format(reason=values["reason"]),))


async def run_grant_ticket(context: Any,
                           values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        return ActionOutcome.unavailable()
    ok, _ = await workflow.grant_raffle_ticket(member.id, values["reason"])
    if not ok:
        return ActionOutcome.unavailable()
    after = await workflow.ticket_grant_state(member.id)
    if not after["has_ticket"]:
        raise OSError("Ticket grant could not be verified")
    return ActionOutcome("complete", "private", text=f"{member.mention} has a raffle ticket for this month.",
                          after={"ticket_state": after})


async def prepare_raffle_remove(context: Any,
                                values: Mapping[str, Any]) -> ChangePreview:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        raise ActionRefused('That member is unavailable.')
    state = await workflow.raffle_member_ticket_state(member.id)
    if not state["has_ticket"]:
        raise ActionRefused('That member has no raffle ticket this month.')

    async def recheck() -> str | None:
        await resolve_member(context.guild, member.id)
        live = await workflow.raffle_member_ticket_state(member.id)
        if live["month_key"] != state["month_key"]:
            return "The raffle month rolled over."
        if not live["has_ticket"]:
            return "The member no longer has a ticket for that raffle."
        if (live["last_ticket_month"] == live["month_key"]) != (
            state["last_ticket_month"] == state["month_key"]
        ):
            return "Whether the ticket is marked as claimed this month changed."
        return None

    return ChangePreview((
        ACTION_RAFFLE_REMOVE_LINE.format(member=member.mention),
    ), recheck, summary=ACTION_RAFFLE_REMOVE_LABEL,
        before={"ticket_state": state})


async def run_raffle_remove(context: Any,
                            values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    member = await find_member(context.guild, values["user"])
    if member is None:
        return ActionOutcome.unavailable()
    await workflow.remove_raffle_ticket(member.id)
    after = await workflow.raffle_member_ticket_state(member.id)
    if after["has_ticket"] or after["last_ticket_month"] == after["month_key"]:
        raise OSError("Ticket removal could not be verified")
    return ActionOutcome("complete", "private", text=f"Removed {member.mention}'s raffle ticket for this month.",
                          after={"ticket_state": after})


def achievement_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/achievement award", "confirm", run_achievement_award,
                       prepare=prepare_achievement_award,
                       action_class=ActionClass.CHANGE),
        CommandAdapter("/achievement remove", "confirm", run_achievement_remove,
                       prepare=prepare_achievement_remove,
                       action_class=ActionClass.CHANGE),
        CommandAdapter("/grant coins", "confirm", run_grant_coins,
                       prepare=prepare_grant_coins,
                       action_class=ActionClass.CHANGE),
        CommandAdapter("/grant ticket", "confirm", run_grant_ticket,
                       prepare=prepare_grant_ticket,
                       action_class=ActionClass.CHANGE),
        CommandAdapter("/raffle remove", "confirm", run_raffle_remove,
                       prepare=prepare_raffle_remove,
                       action_class=ActionClass.CHANGE),
    )
