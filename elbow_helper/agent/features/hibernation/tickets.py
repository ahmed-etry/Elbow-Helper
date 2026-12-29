"""Confirmed reopening of feature tickets."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import discord
from elbow_helper.configuration.channels import TICKETS_LOG
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_TICKET_AUTO_DELETE
from elbow_helper.agent.conversation.wording import ACTION_TICKET_REOPEN_LINE, ACTION_TICKET_REOPEN_ACCESS, ACTION_TICKET_REOPEN_LABEL, ACTION_TICKET_CLOSE_LINE, ACTION_TICKET_CLOSE_LOG, ACTION_TICKET_CLOSE_CONTROLS, ACTION_TICKET_CLOSE_LABEL
from elbow_helper.agent.discord_actions.safety import check_member, check_bot_post_access, resolve_channel


def reactivation_ticket_tools() -> tuple[RegisteredAgentTool, ...]:
    schema = {"type": "object", "properties": {
        "channel_id": {"type": "integer", "minimum": 1},
    }, "additionalProperties": False}
    return (
        RegisteredAgentTool(AgentToolDefinition(
            name="reopen_reactivation_ticket",
            description="Restore messaging access to a reactivation ticket.",
            parameters=schema,
        ), prepare_reactivation_reopen, AgentCapabilityEffect.COMMAND,
            ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("channel_id", "support_ticket_channel"),),
                source_scope="request_context",
                channel_fields=("channel_id",),
            ),
        ),
        RegisteredAgentTool(AgentToolDefinition(
            name="close_reactivation_ticket",
            description="Close a reactivation ticket and save its transcript.",
            parameters=schema,
        ), prepare_reactivation_close, AgentCapabilityEffect.COMMAND,
            ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("channel_id", "support_ticket_channel"),),
                source_scope="request_context",
                channel_fields=("channel_id",),
            ),
        ),
    )


async def prepare_reactivation_reopen(context: AgentRequestContext,
                                      values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("Hibernate")
    requester = context.guild.get_member(context.member.id)
    if workflow is None or requester is None or not workflow.can_manage_reactivation_ticket(requester):
        raise ActionRefused("That ticket couldn't be reopened.")
    channel = await resolve_channel(context, values.get("channel_id") or context.source_message.channel.id)
    support = context.bot.get_cog("SupportActions")
    if support is None or not isinstance(channel, discord.TextChannel):
        raise ActionRefused("That ticket couldn't be reopened.")
    info = support.support_ticket_registration(channel.id)
    if not info or info.get("_closing") or info.get("source", "reactivation") != "reactivation":
        raise ActionRefused("That ticket couldn't be reopened.")
    check_bot_post_access(channel, context.guild.me)
    owner = await workflow.reactivation_reopen_state(context.guild, channel)
    check_member(owner, context.guild.me, requester=requester, guild=context.guild)
    before = channel.overwrites_for(owner).send_messages
    if before is True:
        return {"status": "no_change"}
    lines = (
        ACTION_TICKET_REOPEN_LINE.format(channel=channel.mention, member=owner.mention),
        ACTION_TICKET_REOPEN_ACCESS.format(member=owner.mention,
                                          old=("not set" if before is None else "blocked"),
                                          new="allowed"),
    )

    async def recheck() -> str | None:
        current = context.guild.get_member(context.member.id)
        if current is None or not workflow.can_manage_reactivation_ticket(current):
            return "The requester can no longer reopen reactivation tickets."
        check_bot_post_access(channel, context.guild.me)
        check_member(owner, context.guild.me, requester=current, guild=context.guild)
        if support.support_ticket_registration(channel.id) != info:
            return "That ticket couldn't be reopened."
        if await workflow.reactivation_reopen_state(context.guild, channel) != owner:
            return "The reactivation ticket owner changed after the card was shown."
        if channel.overwrites_for(owner).send_messages != before:
            return "The ticket owner's permission to send messages has already changed."
        return None

    async def run() -> ActionOutcome:
        _, restored = await workflow.reopen_reactivation_ticket(
            context.guild, channel, context.member, via="agent", controls_id=info.get("_controls_id"),
        )
        if not restored:
            raise ActionRefused("That ticket couldn't be reopened.")
        return ActionOutcome("complete", "private", text=f"Reopened {channel.mention} for {owner.mention}.")

    context.state.proposed_changes.append(PreparedAction(
        "reopen_reactivation_ticket", {"channel_id": channel.id, "owner_id": owner.id},
        ChangePreview(lines, recheck, summary=ACTION_TICKET_REOPEN_LABEL),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


def _open_reactivation_ticket(context, channel):
    support = context.bot.get_cog("SupportActions")
    if support is None or not isinstance(channel, discord.TextChannel):
        return None
    info = support.support_ticket_registration(channel.id)
    if (info and info.get("source", "reactivation") == "reactivation"
            and info.get("_status", "open") == "open"):
        return info
    return None


async def build_reactivation_close(
    context: AgentRequestContext, channel: discord.TextChannel,
) -> tuple[ChangePreview, Callable[[], Awaitable[ActionOutcome]]]:
    workflow = context.bot.get_cog("Hibernate")
    requester = context.guild.get_member(context.member.id)
    if workflow is None or requester is None or not workflow.can_manage_reactivation_ticket(requester):
        raise ActionRefused("That reactivation ticket couldn't be closed.")
    registration = _open_reactivation_ticket(context, channel)
    if registration is None:
        raise ActionRefused("That reactivation ticket couldn't be closed.")
    log_channel = await resolve_channel(context, TICKETS_LOG)
    for target in (channel, log_channel):
        check_bot_post_access(target, context.guild.me)
    owner = await workflow.reactivation_reopen_state(context.guild, channel)
    if owner is not None:
        check_member(owner, context.guild.me, requester=context.member, guild=context.guild)
    before = channel.overwrites_for(owner).send_messages if owner is not None else None
    lines = [ACTION_TICKET_CLOSE_LINE.format(
        channel=channel.mention,
        access=f" and stop {owner.mention} from sending messages there" if owner else "")]
    lines.append(ACTION_TICKET_CLOSE_LOG.format(channel=log_channel.mention))
    lines.append(ACTION_TICKET_CLOSE_CONTROLS.format(channel=channel.mention))
    if "_delete_after_seconds" in registration:
        lines.append(ACTION_TICKET_AUTO_DELETE)

    live_channel = channel

    async def recheck() -> str | None:
        nonlocal live_channel
        requester = context.guild.get_member(context.member.id)
        if requester is None or not workflow.can_manage_reactivation_ticket(requester):
            return "You no longer have permission to close this reactivation ticket."
        live_channel = await resolve_channel(context, channel.id)
        if _open_reactivation_ticket(context, live_channel) != registration:
            return "This channel is no longer registered as a reactivation ticket."
        live_log_channel = await resolve_channel(context, log_channel.id)
        for target in (live_channel, live_log_channel):
            check_bot_post_access(target, context.guild.me)
        current_owner = await workflow.reactivation_reopen_state(context.guild, live_channel)
        if owner != current_owner:
            if current_owner is None:
                return "The bot can no longer resolve the ticket owner."
            if owner is None:
                return "The bot can now resolve a ticket owner whose messaging access would change."
            return "The ticket owner changed after confirmation was requested."
        if owner is not None:
            check_member(current_owner, context.guild.me, requester=context.member, guild=context.guild)
            if live_channel.overwrites_for(current_owner).send_messages != before:
                return "The ticket owner's messaging access changed after confirmation was requested."
        return None

    async def run() -> ActionOutcome:
        requester = context.guild.get_member(context.member.id)
        if requester is None:
            raise ActionRefused("That reactivation ticket couldn't be closed.")
        ok, issue = await workflow.close_reactivation_ticket(
            context.guild, live_channel, requester, via="agent")
        if not ok:
            # The close may have reached Discord before a later step failed.
            raise OSError(issue or "That reactivation ticket couldn't be closed.")
        return ActionOutcome("complete", "private", text=f"Closed {channel.mention}.")

    return ChangePreview(tuple(lines), recheck, summary=ACTION_TICKET_CLOSE_LABEL), run


async def prepare_reactivation_close(context: AgentRequestContext,
                                     values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    channel = await resolve_channel(context, values.get("channel_id") or context.source_message.channel.id)
    preview, run = await build_reactivation_close(context, channel)
    context.state.proposed_changes.append(PreparedAction(
        "close_reactivation_ticket", {"channel_id": channel.id},
        preview, run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
