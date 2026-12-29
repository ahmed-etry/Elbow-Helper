"""Confirmed reopening of feature tickets."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import discord

from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_TICKET_REOPEN_LINE, ACTION_TICKET_REOPEN_ACCESS, ACTION_TICKET_REOPEN_LABEL
from elbow_helper.agent.discord_actions.safety import check_member, check_bot_post_access, resolve_channel


def support_reopen_tools() -> tuple[RegisteredAgentTool, ...]:
    schema = {"type": "object", "properties": {
        "channel_id": {"type": "integer", "minimum": 1},
    }, "additionalProperties": False}
    return (
        RegisteredAgentTool(AgentToolDefinition(
        name="reopen_support_ticket",
        description="Restore the owner's messaging access to a closed support ticket.",
        parameters=schema,
    ), prepare_support_reopen, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("channel_id", "support_ticket_channel"),),
            source_scope="request_context",
            channel_fields=("channel_id",),
        ),
        ),
    )


async def prepare_support_reopen(context: AgentRequestContext,
                                 values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("SupportActions")
    if workflow is None:
        raise ActionRefused("That ticket couldn't be reopened.")
    channel = await resolve_channel(context, values.get("channel_id") or context.source_message.channel.id)
    if not isinstance(channel, discord.TextChannel):
        raise ActionRefused("That ticket couldn't be reopened.")
    requester = context.guild.get_member(context.member.id)
    info = workflow.support_ticket_registration(channel.id)
    if (requester is None or info is None or info.get("_closing") or info.get("source", "reactivation") in {"recruitment", "reactivation"}
            or not workflow.can_manage_registered_ticket(requester, channel, info)):
        raise ActionRefused("That ticket couldn't be reopened.")
    check_bot_post_access(channel, context.guild.me)
    owner = workflow.support_reopen_state(context.guild, channel)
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
        live_info = workflow.support_ticket_registration(channel.id)
        if (current is None or live_info != info
                or not workflow.can_manage_registered_ticket(current, channel, live_info)):
            return "The requester can no longer reopen support tickets."
        check_bot_post_access(channel, context.guild.me)
        check_member(owner, context.guild.me, requester=current, guild=context.guild)
        if workflow.support_reopen_state(context.guild, channel) != owner:
            return "The support ticket owner changed after the card was shown."
        if channel.overwrites_for(owner).send_messages != before:
            return "The ticket owner's permission to send messages has already changed."
        return None

    async def run() -> ActionOutcome:
        _, restored = await workflow.reopen_support_ticket(
            context.guild, channel, context.member, via="agent", controls_id=info.get("_controls_id"),
        )
        if not restored:
            raise ActionRefused("That ticket couldn't be reopened.")
        return ActionOutcome("complete", "private", text=f"Reopened {channel.mention} for {owner.mention}.")

    context.state.proposed_changes.append(PreparedAction(
        "reopen_support_ticket", {"channel_id": channel.id, "owner_id": owner.id},
        ChangePreview(lines, recheck, summary=ACTION_TICKET_REOPEN_LABEL),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
