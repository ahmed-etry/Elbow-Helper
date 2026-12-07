"""Confirmed refresh of the Missing Elder board."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from elbow_helper.configuration.channels import CLAN_LEADERSHIP_CHANNELS
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_ELDER_REFRESH_LINE, ACTION_ELDER_REFRESH_LABEL
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, check_view_access, resolve_channel


def missing_elder_board_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="refresh_missing_elder_board",
        description="Refresh linked accounts and the Missing Elder board for one clan.",
        parameters={"type": "object", "properties": {
            "clan_code": {"type": "string", "enum": list(CLAN_LEADERSHIP_CHANNELS)},
        }, "required": ["clan_code"], "additionalProperties": False},
    ), prepare_missing_elder_board, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("clan_code", "clan"),),
            source_scope="request_context",
        ),
            ),)


async def prepare_missing_elder_board(context: AgentRequestContext,
                                      values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("ClanReporting")
    if workflow is None:
        raise ActionRefused("That Missing Elder board couldn't be refreshed.")
    location = workflow.missing_elder_board_location(values["clan_code"])
    if location is None:
        raise ActionRefused("That Missing Elder board couldn't be refreshed.")
    channel = await resolve_channel(context, location["channel_id"])
    check_view_access(channel, context.member, context.guild.me)
    check_bot_post_access(channel, context.guild.me)
    lines = [ACTION_ELDER_REFRESH_LINE.format(clan=values["clan_code"],
                                             channel=channel.mention)]

    async def recheck() -> str | None:
        live = await asyncio.to_thread(workflow.missing_elder_board_location, values["clan_code"])
        if live is None:
            return "The Missing Elder board is no longer set up."
        if live["channel_id"] != location["channel_id"]:
            return "The Missing Elder board moved to a different channel."
        check_view_access(channel, context.member, context.guild.me)
        check_bot_post_access(channel, context.guild.me)
        return None

    async def run() -> ActionOutcome:
        if not await workflow.refresh_missing_elder_board_from_accounts(values["clan_code"]):
            raise ActionRefused("That Missing Elder board couldn't be refreshed.")
        return ActionOutcome("complete", "private", text=f"Refreshed {values['clan_code']}'s Missing Elder board in {channel.mention}.")

    context.state.proposed_changes.append(PreparedAction(
        "refresh_missing_elder_board", dict(values),
        ChangePreview(tuple(lines), recheck, summary=ACTION_ELDER_REFRESH_LABEL),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
