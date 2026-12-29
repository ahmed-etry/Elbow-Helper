"""Confirmed edits to role connection rules."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import discord
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import ACCESS_LEAD, require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_CONNECTION_MANAGE_TARGET, ACTION_CONNECTION_MANAGE_LABEL, ACTION_CONNECTION_MANAGE_OLD_RULE, ACTION_CONNECTION_MANAGE_NEW_RULE
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, check_role, resolve_channel


def role_connection_management_tools() -> tuple[RegisteredAgentTool, ...]:
    condition = {"type": "object", "properties": {
        "has": {"type": "integer", "minimum": 1},
        "not": {"type": "integer", "minimum": 1},
    }, "additionalProperties": False}
    manage = RegisteredAgentTool(AgentToolDefinition(
        name="manage_role_connection",
        description="Create or change a role connection by its desired rule.",
        parameters={"type": "object", "properties": {
            "operation": {"type": "string", "enum": ["create", "update"]},
            "connection_id": {"type": "string"},
            "target_role_id": {"type": "integer", "minimum": 1},
            "all": {"type": "array", "items": condition},
            "any": {"type": "array", "items": condition},
            "channel_id": {"type": "integer", "minimum": 1},
        }, "required": ["operation"], "additionalProperties": False},
    ), prepare_role_connection_change, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(entity_fields=(
                ("connection_id", "role_connection"),
                ("target_role_id", "discord_role"),
                ("channel_id", "discord_channel"),
            ),
                source_scope="request_context",
                required_access=frozenset({ACCESS_LEAD}),
                filter_fields=("operation", "all", "any"),
            ),
             )
    remove = RegisteredAgentTool(AgentToolDefinition(
        name="remove_role_connection",
        description="Remove a role connection after its own confirmation.",
        parameters={"type": "object", "properties": {
            "connection_id": {"type": "string"},
            "channel_id": {"type": "integer", "minimum": 1},
        }, "required": ["connection_id"], "additionalProperties": False},
    ), prepare_remove_role_connection, AgentCapabilityEffect.COMMAND,
        ActionClass.IRREVERSIBLE,
        contract=CapabilityContract(entity_fields=(
                ("connection_id", "role_connection"),
                ("channel_id", "discord_channel"),
            ), source_scope="request_context", required_access=frozenset({ACCESS_LEAD})),
             )
    return manage, remove


async def prepare_remove_role_connection(context: AgentRequestContext,
                                         values: Mapping[str, Any]) -> Mapping[str, Any]:
    return await prepare_role_connection_change(context, {**values, "operation": "remove"})


async def prepare_role_connection_change(context: AgentRequestContext,
                                         values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("RoleConnections")
    if workflow is None:
        raise ActionRefused('That role connection is unavailable.')
    channel = await resolve_channel(
        context, values.get("channel_id") or context.source_message.channel.id)
    if not isinstance(channel, discord.TextChannel):
        raise ActionRefused('That role connection is unavailable.')
    check_bot_post_access(channel, context.guild.me)
    operation = values["operation"]
    connection_id = values.get("connection_id")
    before = workflow.role_connection_state(connection_id) if connection_id else None
    if operation == "create":
        if connection_id:
            raise ActionRefused('That role connection is unavailable.')
        if "target_role_id" not in values:
            return {"error": "Supply a target role.", "cause": "invalid_arguments",
                    "missing_fields": ["target_role_id"]}
        connection_id = workflow.new_connection_id()
        after = {"id": connection_id, "target_role_id": values["target_role_id"],
                 "all": list(values.get("all", [])), "any": list(values.get("any", []))}
        if not after["all"] and not after["any"]:
            return {"error": "Supply all or any conditions.", "cause": "invalid_arguments",
                    "missing_fields": ["all", "any"]}
    elif operation == "update":
        if before is None:
            raise ActionRefused('That role connection is unavailable.')
        after = {**before}
        for field in ("target_role_id", "all", "any"):
            if field in values:
                after[field] = values[field]
        if after == before:
            return {"status": "no_change"}
    elif operation == "remove":
        if before is None:
            raise ActionRefused('That role connection is unavailable.')
        after = None
    else:
        raise ActionRefused('That role connection is unavailable.')
    candidate = after or before
    role = context.guild.get_role(candidate["target_role_id"])
    check_role(role, context.guild, context.guild.me, {}, requester=context.member)
    if after is not None and not workflow.connection_change_is_valid(
        after, replacing_id=connection_id if before is not None else None):
        raise ActionRefused('That role connection is unavailable.')
    line = {
        "create": f"🏷️ Add a connection for {role.mention}",
        "update": f"🏷️ Edit the connection for {role.mention}",
        "remove": f"🏷️ Remove the connection for {role.mention}",
    }[operation]
    lines = [line]
    if before is not None and after is not None and before["target_role_id"] != after["target_role_id"]:
        previous = context.guild.get_role(before["target_role_id"])
        lines.append(ACTION_CONNECTION_MANAGE_TARGET.format(
            old=previous.mention if previous else before["target_role_id"], new=role.mention))
    details = []
    for list_name in ("all", "any"):
        old_rules = before.get(list_name, []) if before is not None else []
        new_rules = after.get(list_name, []) if after is not None else []
        if old_rules == new_rules and operation == "update":
            continue
        for rule in old_rules:
            kind, role_id = next(iter(rule.items()))
            condition_role = context.guild.get_role(role_id)
            details.append(ACTION_CONNECTION_MANAGE_OLD_RULE.format(
                group=list_name, kind=kind,
                role=condition_role.mention if condition_role else f"<@&{role_id}>"))
        for rule in new_rules:
            kind, role_id = next(iter(rule.items()))
            condition_role = context.guild.get_role(role_id)
            details.append(ACTION_CONNECTION_MANAGE_NEW_RULE.format(
                group=list_name, kind=kind,
                role=condition_role.mention if condition_role else f"<@&{role_id}>"))

    async def recheck() -> str | None:
        current = workflow.role_connection_state(connection_id)
        check_bot_post_access(channel, context.guild.me)
        check_role(context.guild.get_role(candidate["target_role_id"]),
                   context.guild, context.guild.me, {}, requester=context.member)
        if current != before:
            return "The role connection rule on the card changed."
        if after is not None and not workflow.connection_change_is_valid(
            after, replacing_id=connection_id if before is not None else None
        ):
            return "The proposed role connection is no longer valid with the current rules."
        return None

    async def run() -> ActionOutcome:
        if operation == "create":
            await asyncio.to_thread(workflow.add_connection, after)
        elif operation == "update":
            if not await asyncio.to_thread(workflow.replace_connection, connection_id, after):
                raise ActionRefused('That role connection is unavailable.')
        elif not await asyncio.to_thread(workflow.remove_connection, connection_id):
            raise ActionRefused('That role connection is unavailable.')
        board = await workflow.refresh_connections_message(channel)
        verb = {"create": "Added a connection", "update": "Updated the connection",
                "remove": "Removed the connection"}[operation]
        return ActionOutcome(
            "complete", "private",
            text=f"{verb} for {role.mention}.\n{board.jump_url}",
            after={"connection": after},
        )

    context.state.proposed_changes.append(PreparedAction(
        "manage_role_connection", {"connection_id": connection_id,
                                   "channel_id": channel.id},
        ChangePreview(tuple(lines), recheck, summary=ACTION_CONNECTION_MANAGE_LABEL,
                      details=tuple(details), detail_access=frozenset({ACCESS_LEAD}),
                      before={"connection": before}),
        run, action_class=ActionClass.IRREVERSIBLE if operation == "remove" else ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


async def prepare_role_connection_undo(context: AgentRequestContext,
                                       log: Mapping[str, Any]) -> PreparedAction:
    workflow = context.bot.get_cog("RoleConnections")
    if workflow is None:
        raise ActionRefused('That role connection is unavailable.')
    connection_id = log["targets"]["connection_id"]
    channel = await resolve_channel(context, log["targets"]["channel_id"])
    if not isinstance(channel, discord.TextChannel):
        raise ActionRefused('That role connection is unavailable.')
    check_bot_post_access(channel, context.guild.me)
    prior = log["before"]["connection"]
    expected = log["after"]["connection"]
    current = workflow.role_connection_state(connection_id)
    if current != expected:
        raise ActionRefused('That role connection is unavailable.')
    candidate = prior or expected
    role = context.guild.get_role(candidate["target_role_id"])
    check_role(role, context.guild, context.guild.me, {}, requester=context.member)

    async def recheck() -> str | None:
        check_bot_post_access(channel, context.guild.me)
        if workflow.role_connection_state(connection_id) != expected:
            return "The role connection rule that would be restored changed."
        return None

    async def run() -> ActionOutcome:
        if prior is None:
            if not await asyncio.to_thread(workflow.remove_connection, connection_id):
                raise ActionRefused('That role connection is unavailable.')
        elif not await asyncio.to_thread(workflow.replace_connection, connection_id, prior):
            raise ActionRefused('That role connection is unavailable.')
        board = await workflow.refresh_connections_message(channel)
        verb = "Removed" if prior is None else "Restored"
        return ActionOutcome("complete", "private",
                             text=f"{verb} the connection for {role.mention}.\n{board.jump_url}",
                             after={"connection": prior})

    line = (f"🏷️ Restore the earlier connection for {role.mention}" if prior is not None
            else f"🏷️ Remove the newly added connection for {role.mention}")
    details = []
    if prior is not None:
        for group in ("all", "any"):
            for rule in prior.get(group, []):
                kind, role_id = next(iter(rule.items()))
                details.append(ACTION_CONNECTION_MANAGE_NEW_RULE.format(
                    group=group, kind=kind, role=f"<@&{role_id}>"))
    return PreparedAction(
        "undo_role_connection", {"connection_id": connection_id, "channel_id": channel.id},
        ChangePreview((), recheck, summary=ACTION_CONNECTION_MANAGE_LABEL,
            details=(line, *details), detail_access=frozenset({ACCESS_LEAD}),
            before={"connection": expected}),
        run,
    )


UNDO_HANDLERS = {
    'manage_role_connection': prepare_role_connection_undo,
    'undo_role_connection': prepare_role_connection_undo,
}
