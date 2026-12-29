"""Achievements raffle commands."""

from __future__ import annotations
from collections.abc import Mapping
from typing import Any
import discord
from elbow_helper.features.achievements.raffle import RAFFLE_COLLECTION_CONTACT
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, resolve_channel
from elbow_helper.features.help.discovery import ParameterInfo
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.conversation.wording import ACTION_RAFFLE_PRIZE_LABEL, ACTION_RAFFLE_PRIZE_UNDO_LABEL, ACTION_RAFFLE_PRIZE_VALUE, ACTION_RAFFLE_WINNERS_VALUE, ACTION_UNDO_CHANGED, ACTION_RAFFLE_CLEAR_LINE, ACTION_RAFFLE_CLEAR_TICKETS_LINE, ACTION_RAFFLE_CLEAR_WINNER, ACTION_RAFFLE_CLEAR_TICKET, ACTION_RAFFLE_CLEAR_NONE, ACTION_RAFFLE_CLEAR_LABEL, ACTION_RAFFLE_DRAW_ELIGIBLE, ACTION_RAFFLE_DRAW_OLD, ACTION_RAFFLE_DRAW_PRIOR, ACTION_RAFFLE_DRAW_COLLECT, ACTION_RAFFLE_DRAW_HISTORY, ACTION_RAFFLE_DRAW_LABEL, ACTION_RAFFLE_REROLL_LABEL, ACTION_RAFFLE_WINNER_ONE, ACTION_RAFFLE_WINNER_MANY, ACTION_RAFFLE_NO_PRIZE
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange
from elbow_helper.agent.actions.runner import ActionPreconditionChanged
from elbow_helper.agent.features.achievements.commands import achievement_workflow


async def prepare_raffle_clear(context: Any,
                               values: Mapping[str, Any]) -> ChangePreview:
    workflow = achievement_workflow(context)
    state = await workflow.raffle_clear_state()
    clear_tickets = bool(values.get("clear_tickets", False))
    lines = [ACTION_RAFFLE_CLEAR_TICKETS_LINE if clear_tickets
             else ACTION_RAFFLE_CLEAR_LINE]
    lines.extend(ACTION_RAFFLE_CLEAR_WINNER.format(member=f"<@{member_id}>")
                 for member_id in state["winners"])
    if clear_tickets:
        lines.extend(ACTION_RAFFLE_CLEAR_TICKET.format(member=f"<@{member_id}>")
                     for member_id in state["tickets"])
    if len(lines) == 1:
        lines.append(ACTION_RAFFLE_CLEAR_NONE)

    async def recheck() -> str | None:
        live = await workflow.raffle_clear_state()
        if live["month_key"] != state["month_key"]:
            return "The raffle month rolled over."
        if live["winners"] != state["winners"]:
            return "The list of raffle winners to clear changed."
        if clear_tickets and live["tickets"] != state["tickets"]:
            return "The list of raffle tickets to clear changed."
        return None

    return ChangePreview(tuple(lines), recheck, summary=ACTION_RAFFLE_CLEAR_LABEL,
                         count=max(1, len(state["winners"]) +
                                   (len(state["tickets"]) if clear_tickets else 0)),
                         before={"raffle_state": state})


async def run_raffle_clear(context: Any,
                           values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    clear_tickets = bool(values.get("clear_tickets", False))
    await workflow.clear_raffle(clear_tickets)
    after = await workflow.raffle_clear_state()
    if after["winners"] or (clear_tickets and after["tickets"]):
        raise OSError("Raffle clear could not be verified")
    return ActionOutcome("complete", "private", text=(
        "Cleared this month's raffle winners and tickets." if clear_tickets
        else "Cleared this month's raffle winners."),
                          after={"raffle_state": after})


async def _draw_target(context: Any, values: Mapping[str, Any]):
    workflow = achievement_workflow(context)
    channel_id = values.get("channel") or context.source_message.channel.id
    channel = await resolve_channel(context, channel_id)
    check_bot_post_access(channel, context.guild.me)
    return workflow, channel


async def _draw_state(context: Any, values: Mapping[str, Any], *, reroll: bool):
    workflow, channel = await _draw_target(context, values)
    month_key = _draw_month(workflow, values, reroll=reroll)
    state = await workflow.raffle_draw_state(context.guild.id, month_key)
    issue = workflow.raffle_draw_issue(state, reroll=reroll)
    if issue:
        raise ActionRefused(issue)
    return workflow, channel, state


def _draw_month(workflow: Any, values: Mapping[str, Any], *, reroll: bool) -> int:
    month_key, issue, _invalid_format = workflow.raffle_draw_month(
        None if reroll else values.get("month"),
    )
    if issue:
        raise ActionRefused(issue)
    return month_key


async def _prepare_draw(context: Any, values: Mapping[str, Any], *,
                        reroll: bool) -> PreparedCommandChange:
    workflow, channel, state = await _draw_state(context, values, reroll=reroll)
    count = state["winners_count"]
    winner_word = ACTION_RAFFLE_WINNER_ONE if count == 1 else ACTION_RAFFLE_WINNER_MANY
    prize = state["reward"] or ACTION_RAFFLE_NO_PRIZE
    month = workflow.raffle_month_label(state["month_key"])
    raffle = "this month's raffle" if reroll else f"the {month} raffle"
    verb = "Redraw" if reroll else "Draw"
    lines = [f"🎟️ {verb} {count} {winner_word} for **{prize}** in {raffle}",
             f"Ping the winners in {channel.mention}."]
    lines.extend(ACTION_RAFFLE_DRAW_OLD.format(member=f"<@{member_id}>")
                 for member_id in state["active_winners"] if reroll)
    if reroll:
        lines.extend(ACTION_RAFFLE_DRAW_PRIOR.format(member=f"<@{member_id}>")
                     for member_id in state["winners"]
                     if member_id not in state["active_winners"])
        lines.append(ACTION_RAFFLE_DRAW_HISTORY)
    lines.extend(ACTION_RAFFLE_DRAW_ELIGIBLE.format(member=f"<@{member_id}>")
                 for member_id in state["eligible"])
    if not reroll:
        lines.append(ACTION_RAFFLE_DRAW_COLLECT.format(contact=RAFFLE_COLLECTION_CONTACT))

    def check(live) -> str | None:
        if reroll and live["month_key"] != state["month_key"]:
            return "The raffle month rolled over."
        if not reroll and not values.get("month") and live["current_month_key"] != state["month_key"]:
            return "The raffle month rolled over."
        if live["reward"] != state["reward"]:
            return "The raffle prize changed."
        if live["winners_count"] != state["winners_count"]:
            return "The number of winners to draw changed."
        if live["active_winners"] != state["active_winners"]:
            return "The active raffle winners changed."
        if live["winners"] != state["winners"] or set(live["eligible"]) != set(state["eligible"]):
            return ACTION_UNDO_CHANGED
        return workflow.raffle_draw_issue(live, reroll=reroll)

    async def recheck() -> str | None:
        current, _ = await _draw_target(context, values)
        month_key = _draw_month(current, values, reroll=reroll)
        if month_key != state["month_key"]:
            return "The raffle month rolled over."
        return check(await current.raffle_draw_state(context.guild.id, month_key))

    async def run() -> ActionOutcome:
        return await _run_draw(context, values, reroll=reroll, expected=state, check=check)

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=(ACTION_RAFFLE_REROLL_LABEL if reroll else ACTION_RAFFLE_DRAW_LABEL),
                      count=count, before={"raffle_state": state}), run,
    )


async def prepare_raffle_draw(context: Any,
                              values: Mapping[str, Any]) -> PreparedCommandChange:
    return await _prepare_draw(context, values, reroll=False)


async def prepare_raffle_reroll(context: Any,
                                values: Mapping[str, Any]) -> PreparedCommandChange:
    return await _prepare_draw(context, values, reroll=True)


async def _run_draw(context: Any, values: Mapping[str, Any], *,
                    reroll: bool, expected=None, check=None) -> ActionOutcome:
    if expected is None:
        workflow, channel, state = await _draw_state(context, values, reroll=reroll)
    else:
        workflow, channel = await _draw_target(context, values)
        state = expected
    mentions = discord.AllowedMentions(users=True, roles=False, everyone=False)
    if reroll:
        async def post(embed):
            return await channel.send(embed=embed, allowed_mentions=mentions)

        ok, _result = await workflow.reroll_raffle_winners(context.guild.id, post, check=check)
    else:
        async def post(content):
            return await channel.send(content, allowed_mentions=mentions)

        ok, _result = await workflow.draw_raffle_winners(
            context.guild.id, state["month_key"], post, expected=expected, check=check,
        )
    if not ok:
        if check is not None:
            raise ActionPreconditionChanged(_result)
        return ActionOutcome.unavailable()
    after = await workflow.raffle_draw_state(context.guild.id, state["month_key"])
    if (not after["active_winners"] or
            (not reroll and len(after["winners"]) != state["winners_count"])):
        raise OSError("Raffle draw could not be verified")
    month = workflow.raffle_month_label(state["month_key"])
    winners = ", ".join(f"<@{member_id}>" for member_id in after["active_winners"])
    text = (f"Redrew the {month} raffle. New winners {winners}." if reroll
            else f"Drew {winners} for the {month} raffle.")
    return ActionOutcome("complete", text=text, result={"channel_id": channel.id,
                                                        "winners": after["active_winners"]},
                          after={"raffle_state": after})


async def run_raffle_draw(context: Any,
                          values: Mapping[str, Any]) -> ActionOutcome:
    return await _run_draw(context, values, reroll=False)


async def run_raffle_reroll(context: Any,
                            values: Mapping[str, Any]) -> ActionOutcome:
    return await _run_draw(context, values, reroll=True)


def _lines(before: tuple[int, str | None, str | None],
           prize: str, winners: int, *, undo: bool = False) -> tuple[str, ...]:
    _, old_prize, old_winners = before
    return (
        f"🎟️ {'Restore' if undo else 'Set'} this month's raffle prize to **{prize}** "
        f"for {winners} {'winner' if winners == 1 else 'winners'}",
        ACTION_RAFFLE_PRIZE_VALUE.format(old=old_prize or "Prize not set", new=prize),
        ACTION_RAFFLE_WINNERS_VALUE.format(old=old_winners or "1", new=winners),
    )


def _prize_change_reason(current: tuple[int, str | None, str | None],
                         expected: tuple[int, str | None, str | None]) -> str | None:
    month, prize, winners = current
    expected_month, expected_prize, expected_winners = expected
    if month != expected_month:
        return "The raffle month rolled over."
    if prize != expected_prize:
        return "The raffle prize changed."
    if winners != expected_winners:
        return "The number of raffle winners changed."
    return None


async def prepare_raffle_prize(context: Any,
                               values: Mapping[str, Any]) -> ChangePreview:
    prize = values["prize"].strip()
    if not prize:
        raise ActionRefused("Enter a raffle prize.")
    winners = int(values.get("winners", 1))
    if winners < 1:
        raise ActionRefused("Choose at least one winner")
    workflow = achievement_workflow(context)
    before = await workflow.raffle_prize_state()

    async def recheck() -> str | None:
        return _prize_change_reason(await workflow.raffle_prize_state(), before)

    return ChangePreview(
        _lines(before, prize, winners), recheck,
        summary=ACTION_RAFFLE_PRIZE_LABEL,
        before={"month_key": before[0], "prize": before[1], "winners": before[2]},
    )


async def run_raffle_prize(context: Any,
                           values: Mapping[str, Any]) -> ActionOutcome:
    workflow = achievement_workflow(context)
    prize = values["prize"].strip()
    winners = int(values.get("winners", 1))
    await workflow.apply_raffle_prize(prize, winners)
    month_key, saved_prize, saved_winners = await workflow.raffle_prize_state()
    if saved_prize != prize or saved_winners != str(winners):
        raise OSError("Raffle prize change could not be verified")
    return ActionOutcome(
        "complete", "private", text=(
            f"This month's raffle prize is **{prize}** for {winners} "
            f"{'winner' if winners == 1 else 'winners'}."),
        after={"month_key": month_key, "prize": saved_prize,
               "winners": saved_winners},
    )


async def prepare_raffle_prize_undo(context: Any,
                                    log: Mapping[str, Any]) -> PreparedAction:
    before = log.get("before")
    after = log.get("after")
    if before is None or after is None:
        raise ActionRefused("That raffle prize change is unavailable")
    workflow = achievement_workflow(context)
    current = await workflow.raffle_prize_state()
    expected = (after["month_key"], after["prize"], after["winners"])

    async def recheck() -> str | None:
        return _prize_change_reason(await workflow.raffle_prize_state(), expected)

    async def run() -> ActionOutcome:
        try:
            await workflow.restore_raffle_prize(
                before["month_key"], before["prize"], before["winners"],
            )
        except ValueError as error:
            raise ActionRefused(
                str(error), reason="The raffle prize could not be restored.",
            ) from error
        restored = await workflow.raffle_prize_state()
        if restored != (before["month_key"], before["prize"], before["winners"]):
            raise OSError("Raffle prize undo could not be verified")
        prize = before["prize"] or "Prize not set"
        winners = int(before["winners"] or 1)
        return ActionOutcome("complete", text=(
            f"This month's raffle prize is **{prize}** for {winners} "
            f"{'winner' if winners == 1 else 'winners'}."), after={"restored": True})

    return PreparedAction(
        "undo_raffle_prize", {"month_key": before["month_key"]},
        ChangePreview((
            *_lines(current, before["prize"] or "Prize not set",
                    int(before["winners"] or 1), undo=True),
            *((ACTION_UNDO_CHANGED,) if current != expected else ()),
        ), recheck, summary=ACTION_RAFFLE_PRIZE_UNDO_LABEL,
            before={"month_key": current[0], "prize": current[1],
                    "winners": current[2]}),
        run,
    )


def raffle_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/raffle clear", "confirm", run_raffle_clear,
                       prepare=prepare_raffle_clear,
                       action_class=ActionClass.IRREVERSIBLE),
        CommandAdapter("/raffle draw", "confirm", run_raffle_draw,
                       options=(ParameterInfo(
                           "channel", "Channel for the winner announcement; defaults to this channel.",
                           False, "channel",
                       ),), prepare=prepare_raffle_draw,
                       action_class=ActionClass.IRREVERSIBLE),
        CommandAdapter("/raffle reroll", "confirm", run_raffle_reroll,
                       options=(ParameterInfo(
                           "channel", "Channel for the new results; defaults to this channel.",
                           False, "channel",
                       ),), prepare=prepare_raffle_reroll,
                       action_class=ActionClass.IRREVERSIBLE),
        CommandAdapter("/raffle prize", "confirm", run_raffle_prize,
                       prepare=prepare_raffle_prize),
    )


UNDO_HANDLERS = {
    '/raffle prize': prepare_raffle_prize_undo,
    'undo_raffle_prize': prepare_raffle_prize_undo,
}
