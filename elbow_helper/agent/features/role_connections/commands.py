"""Role connections command adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import discord

from elbow_helper.agent.safety.access import ACCESS_LEAD, has_access_requirements
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, resolve_channel
from elbow_helper.features.help.discovery import ParameterInfo

from elbow_helper.agent.actions.contracts import ActionRefused, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_CONNECTIONS_BOARD_LABEL, ACTION_CONNECTIONS_BOARD_LINE
from elbow_helper.agent.actions.outcomes import ActionOutcome, embed_text
from elbow_helper.agent.commands.registry import CommandAdapter


async def _target(context: Any, values: Mapping[str, Any]) -> tuple[Any, Any]:
    if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
        raise ActionRefused("Role connections are unavailable",
                            reason="The requester no longer has leadership access to post the role connections board.")
    workflow = context.bot.get_cog("RoleConnections")
    if workflow is None:
        raise ActionRefused("Role connections are unavailable",
                            reason="The role connections feature is no longer available.")
    channel_id = values.get("channel") or context.source_message.channel.id
    channel = await resolve_channel(context, channel_id)
    if not isinstance(channel, discord.TextChannel):
        raise ActionRefused("Use a server text channel")
    check_bot_post_access(channel, context.guild.me)
    return workflow, channel


async def prepare_connections(context: Any, values: Mapping[str, Any]) -> ChangePreview:
    workflow, channel = await _target(context, values)
    signature = workflow.connections_board_signature()
    board = embed_text(workflow.build_connections_embed())

    async def recheck() -> str | None:
        current, target = await _target(context, values)
        if target.id != channel.id:
            return "The role connections board would go to a different channel."
        if current.connections_board_signature() != signature:
            return "The role connection rules shown on the card changed."
        return None

    return ChangePreview((
        ACTION_CONNECTIONS_BOARD_LINE.format(channel=channel.mention),
    ), recheck, summary=ACTION_CONNECTIONS_BOARD_LABEL,
        details=tuple(board.splitlines()), detail_access=frozenset({ACCESS_LEAD}))


async def run_connections(context: Any, values: Mapping[str, Any]) -> ActionOutcome:
    workflow, channel = await _target(context, values)
    message = await workflow.post_connections_message(channel)
    return ActionOutcome(
        "complete", text=f"Role connections board posted in {channel.mention}.",
        result={"message_id": message.id, "channel_id": channel.id},
        after={"message_id": message.id},
    )


def role_connection_adapters() -> tuple[CommandAdapter, ...]:
    return (CommandAdapter(
        "/connections", "confirm", run_connections,
        options=(ParameterInfo(
            "channel", "Channel for the role connections board; defaults to this channel.",
            False, "channel",
        ),),
        prepare=prepare_connections, capability_name="post_role_connections_board",
        tool_description="Carry out /connections for an authorized requester to post the role connections board."),)
