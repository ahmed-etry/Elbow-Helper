"""Agent command adapters for clan transfers."""

from __future__ import annotations

from elbow_helper.agent.actions.contracts import ActionClass, ActionRefused, ChangePreview
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.actions.runner import ActionPreconditionChanged
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange
from elbow_helper.agent.conversation.wording import (
    ACTION_TRANSFER_CANCEL_LABEL, ACTION_TRANSFER_CANCEL_LINE, ACTION_TRANSFER_PING,
    ACTION_TRANSFER_REQUEST_LABEL, ACTION_TRANSFER_REQUEST_LINE,
)
from elbow_helper.features.clan_transfers.config import DESTINATIONS
from elbow_helper.features.clan_transfers.wording import bold_name, join_names
from elbow_helper.features.help.discovery import ParameterInfo
from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE


async def prepare_transfer_request(context, values):
    workflow = context.bot.get_cog("ClanTransfers")
    if workflow is None:
        raise ActionRefused("That transfer destination is unavailable.")
    code, member_id = values["destination"], context.member.id
    requested = tuple(value.strip() for value in (values.get("accounts") or "").split(",") if value.strip())
    selection = await workflow.select_accounts(code, member_id, requested)
    if selection.reply:
        raise ActionRefused(selection.reply)
    if selection.choices:
        return ActionOutcome.needs_input(("accounts",), options=({
            "name": "accounts",
            "choices": [{"label": account.player_name, "value": account.player_tag}
                        for account in selection.choices],
        },))
    tags = tuple(account.player_tag for account in selection.accounts)
    names = join_names([bold_name(account.player_name) for account in selection.accounts])
    lines = [ACTION_TRANSFER_REQUEST_LINE.format(clan=code, accounts=names)]
    ping = await workflow.will_ping(code)
    if ping:
        channel, role = DESTINATIONS[code]
        lines.append(ACTION_TRANSFER_PING.format(roles=f"<@&{role}>", channel=f"<#{channel}>"))

    async def recheck():
        return workflow.request_issue(code)

    async def run():
        result = await workflow.request_transfer(code, member_id, requested=tags, via="agent", expected_ping=ping)
        if not result.submitted:
            raise ActionPreconditionChanged(result.reply or DEFAULT_FAILURE_MESSAGE)
        return ActionOutcome("complete", "private", text=result.reply)

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck, summary=ACTION_TRANSFER_REQUEST_LABEL), run,
    )


async def prepare_transfer_cancel(context, values):
    workflow = context.bot.get_cog("ClanTransfers")
    if workflow is None:
        raise ActionRefused("That transfer destination is unavailable.")
    code, member_id = values["destination"], context.member.id
    if issue := workflow.cancel_issue(code, member_id):
        raise ActionRefused(issue)
    line = ACTION_TRANSFER_CANCEL_LINE.format(clan=code, member=context.member.mention)

    async def recheck():
        return workflow.cancel_issue(code, member_id)

    async def run():
        reply = await workflow.cancel_transfer(code, member_id, via="agent")
        if reply == DEFAULT_FAILURE_MESSAGE:
            raise ActionPreconditionChanged(reply)
        return ActionOutcome("complete", "private", text=reply)

    return PreparedCommandChange(
        ChangePreview((line,), recheck, summary=ACTION_TRANSFER_CANCEL_LABEL), run,
    )


async def run_transfer_request(context, values):
    prepared = await prepare_transfer_request(context, values)
    return await prepared.run() if isinstance(prepared, PreparedCommandChange) else prepared


async def run_transfer_cancel(context, values):
    prepared = await prepare_transfer_cancel(context, values)
    return await prepared.run() if isinstance(prepared, PreparedCommandChange) else prepared


def clan_transfer_adapters():
    return (
        CommandAdapter(
            "/transfer request", "confirm", run_transfer_request,
            prepare=prepare_transfer_request, action_class=ActionClass.CHANGE,
            options=(ParameterInfo("accounts", "Comma-separated names or tags of the requester's own linked accounts.", False, "string"),),
            tool_description="Use /transfer request for the requester: posts their Clash accounts as waiting in the destination clan's chat and pings its elders (CWL helpers for BEP and BEW).",
        ),
        CommandAdapter(
            "/transfer cancel", "confirm", run_transfer_cancel,
            prepare=prepare_transfer_cancel, action_class=ActionClass.CHANGE,
            tool_description="Use /transfer cancel for the requester: takes their accounts off the destination clan's waiting list.",
        ),
    )
