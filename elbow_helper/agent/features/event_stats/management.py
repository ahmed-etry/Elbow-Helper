"""Confirmed changes exposed by the event management panel."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import discord
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.features.event_stats.config import MAX_EVENT_NAME_LENGTH, MAX_GRACE_HOURS
from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import ACCESS_LEAD, require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.actions.values import display_value
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_EVENT_MANAGE_ON, ACTION_EVENT_MANAGE_OFF, ACTION_EVENT_MANAGE_MOVE, ACTION_EVENT_MANAGE_RESET, ACTION_EVENT_MANAGE_LABEL, ACTION_EVENT_FORM_CREATE, ACTION_EVENT_FORM_EDIT, ACTION_FIELD_CHANGE, ACTION_EVENT_FORM_CHANNEL, ACTION_EVENT_FORM_LABEL, ACTION_EVENT_REFRESH_ITEM, ACTION_EVENT_REFRESH_LABEL, ACTION_EVENT_FORM_FIELDS, ACTION_EVENT_PRESET_FIELDS


TOOL_CONTRACTS = {
    "set_event_enabled": CapabilityContract(
        entity_fields=(("event", "event_tracker"),), source_scope="request_context",
        required_access=frozenset({ACCESS_LEAD}), filter_fields=("enabled",),
    ),
    "set_event_category": CapabilityContract(
        entity_fields=(("event", "event_tracker"), ("category_id", "discord_channel")),
        source_scope="request_context", required_access=frozenset({ACCESS_LEAD}),
    ),
    "move_event": CapabilityContract(
        entity_fields=(("event", "event_tracker"),), source_scope="request_context",
        required_access=frozenset({ACCESS_LEAD}), filter_fields=("position", "edge"),
    ),
    "restore_event_defaults": CapabilityContract(
        entity_fields=(("event", "event_tracker"),), source_scope="request_context",
        required_access=frozenset({ACCESS_LEAD}),
    ),
    "delete_event": CapabilityContract(
        entity_fields=(("event", "event_tracker"),), source_scope="request_context",
        required_access=frozenset({ACCESS_LEAD}),
    ),
    "create_event_tracker": CapabilityContract(
        entity_fields=(), source_scope="request_context", required_access=frozenset({ACCESS_LEAD}),
        filter_fields=("name", "start", "end", "timezone", "grace_hours"),
    ),
    "edit_event_tracker": CapabilityContract(
        entity_fields=(("event", "event_tracker"),), source_scope="request_context",
        required_access=frozenset({ACCESS_LEAD}),
        filter_fields=("name", "start", "end", "timezone", "grace_hours"),
    ),
}


def event_management_tools() -> tuple[RegisteredAgentTool, ...]:
    specs = (
        ("set_event_enabled", "Set whether an event tracker is enabled.", ActionClass.CHANGE,
         {"enabled": {"type": "boolean"}}),
        ("set_event_category", "Set an event tracker's category.", ActionClass.CHANGE,
         {"category_id": {"type": "integer", "minimum": 1}}),
        ("move_event", "Move an event tracker to a requested place in the list.", ActionClass.CHANGE,
         {"position": {"type": "integer", "minimum": 1},
          "edge": {"type": "string", "enum": ["top", "bottom"]}}),
        ("restore_event_defaults", "Restore a preset event tracker's default settings.", ActionClass.IRREVERSIBLE, {}),
        ("delete_event", "Delete a custom event tracker and its voice channel.", ActionClass.IRREVERSIBLE, {}),
    )
    tools = []
    for name, description, classification, extra in specs:
        async def prepare(context: AgentRequestContext, values: Mapping[str, Any],
                          operation=name, action_class=classification) -> Mapping[str, Any]:
            return await _prepare(context, values, operation, action_class)
        tools.append(RegisteredAgentTool(AgentToolDefinition(
            name=name, description=description,
            parameters={"type": "object", "properties": {
                "event": {"type": "string", "minLength": 1}, **extra,
            }, "required": ["event", *(list(extra) if name == "set_event_enabled" else [])],
                "additionalProperties": False},
        ), prepare, AgentCapabilityEffect.COMMAND, classification,
            contract=TOOL_CONTRACTS[name],
        ))
    form_fields = {
        "name": {"type": "string", "minLength": 1},
        "start": {"type": "string"}, "end": {"type": "string"},
        "timezone": {"type": "string"},
        "grace_hours": {"type": "integer", "minimum": 0},
    }
    for name, operation, classification in (
        ("create_event_tracker", "create", ActionClass.CHANGE),
        ("edit_event_tracker", "edit", ActionClass.CHANGE),
    ):
        async def prepare(context: AgentRequestContext, values: Mapping[str, Any],
                          selected=operation, action_class=classification) -> Mapping[str, Any]:
            return await _prepare_form(context, values, selected, action_class)
        tools.append(RegisteredAgentTool(AgentToolDefinition(
            name=name, description=f"{operation.title()} a one-time event tracker after confirmation.",
            parameters={"type": "object", "properties": {
                **({"event": {"type": "string"}} if operation == "edit" else {}),
                **form_fields,
            }, "required": [*(["event"] if operation == "edit" else []),
                             "name", "start", "end", "timezone"],
                "additionalProperties": False},
        ), prepare, AgentCapabilityEffect.COMMAND, classification,
            contract=TOOL_CONTRACTS[name],
        ))
    tools.append(RegisteredAgentTool(AgentToolDefinition(
        name="edit_preset_event",
        description="Change a preset event tracker name and grace period.",
        parameters={"type": "object", "properties": {
            "event": {"type": "string"}, "name": {"type": "string", "minLength": 1},
            "grace_hours": {"type": "integer", "minimum": 0},
        }, "required": ["event", "name"], "additionalProperties": False},
    ), _prepare_preset, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("event", "event_tracker"),), source_scope="request_context",
            required_access=frozenset({ACCESS_LEAD}), filter_fields=("name", "grace_hours"),
        ),
                 ))
    tools.append(RegisteredAgentTool(AgentToolDefinition(
        name="refresh_event_trackers",
        description="Refresh all event tracker voice channels.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
    ), prepare_event_refresh, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(), source_scope="request_context",
            required_access=frozenset({ACCESS_LEAD}),
        ),
                 ))
    return tuple(tools)


async def prepare_event_refresh(context: AgentRequestContext,
                                values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("EventStatsCog")
    if workflow is None or not workflow.can_manage_event_trackers(context.member):
        raise ActionRefused('That event tracker is unavailable.')
    snapshot = workflow.event_refresh_snapshot()
    if not snapshot:
        return {"status": "no_change"}
    trackers = ", ".join(event["name"] for event in snapshot)
    lines = [f"🔄 Refresh {trackers}"]
    lines.extend(ACTION_EVENT_REFRESH_ITEM.format(
        name=event["name"], status="enabled" if event["enabled"] else "disabled",
        channel=f"<#{event['channel_id']}>" if event["channel_id"] else "no channel")
        for event in snapshot)

    async def recheck() -> str | None:
        if not workflow.can_manage_event_trackers(context.member):
            return "The requester can no longer refresh event trackers."
        if workflow.event_refresh_snapshot() != snapshot:
            return "The event trackers or channels shown on the refresh card changed."
        return None

    async def run() -> ActionOutcome:
        await workflow.force_refresh(context.guild)
        return ActionOutcome("complete", "private", text=ACTION_EVENT_REFRESH_LABEL)

    context.state.proposed_changes.append(PreparedAction(
        "refresh_event_trackers", {},
        ChangePreview((), recheck, summary=ACTION_EVENT_REFRESH_LABEL,
                      details=tuple(lines), detail_access=frozenset({ACCESS_LEAD})),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


async def _prepare_form(context: AgentRequestContext, values: Mapping[str, Any],
                        operation: str, classification: ActionClass) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("EventStatsCog")
    if workflow is None:
        raise ActionRefused('That event tracker is unavailable.')
    current = workflow.event_management_state(values["event"]) if operation == "edit" else None
    if operation == "edit" and (current is None or current["event"]["source"] != "custom"):
        raise ActionRefused('That event tracker is unavailable.')
    prepared, issue = workflow.prepare_one_time_event_values(
        name=values["name"], start_text=values["start"],
        end_text=values["end"], timezone_text=values["timezone"],
        grace_text=str(values.get("grace_hours", "")),
    )
    if issue:
        raise ActionRefused(issue)
    lines = [ACTION_EVENT_FORM_CREATE.format(name=prepared["name"]) if current is None
             else ACTION_EVENT_FORM_EDIT.format(name=current["event"]["name"])]
    details = []
    before = current["event"] if current else {}
    for field, value in prepared.items():
        old = before.get("grace_period_hours" if field == "grace_hours" else field)
        if old != value:
            details.append(ACTION_FIELD_CHANGE.format(
                field=ACTION_EVENT_FORM_FIELDS[field], old=display_value(old),
                new=display_value(value)))
    if current is None or not before.get("channel_id"):
        lines.append(ACTION_EVENT_FORM_CHANNEL)

    async def recheck() -> str | None:
        if current is None:
            return None
        live = workflow.event_management_state(before["key"])
        if live is None or live["event"]["source"] != "custom":
            return "The one-time event tracker is no longer available."
        fields = {"grace_period_hours" if field == "grace_hours" else field for field in prepared}
        if any(live["event"].get(field) != before.get(field) for field in fields):
            return "The one-time tracker settings on the card changed."
        if bool(live["event"].get("channel_id")) != bool(before.get("channel_id")):
            return "Whether the edit would create a voice channel changed."
        return None

    async def run() -> ActionOutcome:
        if current is None:
            key = await asyncio.to_thread(workflow.create_one_time_event, **prepared)
        else:
            key = before["key"]
            if not await asyncio.to_thread(workflow.update_one_time_event, key, **prepared):
                raise ActionRefused('That event tracker is unavailable.')
        await workflow.force_refresh(context.guild)
        saved = workflow.event_management_state(key)
        if saved is None:
            raise ActionRefused('That event tracker is unavailable.')
        verb = "Created" if current is None else "Updated"
        return ActionOutcome("complete", "private", text=f"{verb} event tracker **{saved['event']['name']}**.")

    context.state.proposed_changes.append(PreparedAction(
        "create_event_tracker" if current is None else "edit_event_tracker",
        {"event": before.get("key"), "name": prepared["name"]},
        ChangePreview(tuple(lines), recheck, summary=ACTION_EVENT_FORM_LABEL,
                      details=tuple(details), detail_access=frozenset({ACCESS_LEAD})),
        run, action_class=classification,
    ))
    return {"status": "confirmation_required"}


async def _prepare_preset(context: AgentRequestContext,
                          values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("EventStatsCog")
    if workflow is None:
        raise ActionRefused('That event tracker is unavailable.')
    current = workflow.event_management_state(values["event"])
    if current is None or current["event"]["source"] != "preset":
        raise ActionRefused('That event tracker is unavailable.')
    event = current["event"]
    name = values["name"].strip()
    if not name:
        raise ActionRefused('That event tracker is unavailable.')
    grace = values.get("grace_hours")
    # The save keeps at most these limits; a preview must not promise more than is saved.
    if len(name) > MAX_EVENT_NAME_LENGTH:
        raise ActionRefused("Enter an event name.")
    if grace is not None and grace > MAX_GRACE_HOURS:
        raise ActionRefused(f"Grace hours must be a whole number between 0 and {MAX_GRACE_HOURS}.")
    if name == event["name"] and (grace is None or grace == event.get("grace_period_hours")):
        return {"status": "no_change"}
    lines = [f"⚙️ Edit preset tracker **{event['name']}**"]
    details = []
    if name != event["name"]:
        details.append(ACTION_FIELD_CHANGE.format(
            field=ACTION_EVENT_PRESET_FIELDS["name"], old=display_value(event["name"]),
            new=display_value(name)))
    if grace is not None and grace != event.get("grace_period_hours"):
        details.append(ACTION_FIELD_CHANGE.format(
            field=ACTION_EVENT_PRESET_FIELDS["grace_hours"],
            old=display_value(event.get("grace_period_hours")), new=display_value(grace)))

    async def recheck() -> str | None:
        live = workflow.event_management_state(event["key"])
        if live is None or live["event"]["source"] != "preset":
            return "The preset event tracker is no longer available."
        if live["event"]["name"] != event["name"]:
            return "The preset event tracker was renamed."
        if grace is not None and live["event"].get("grace_period_hours") != event.get("grace_period_hours"):
            return "The preset event tracker's grace period changed."
        return None

    async def run() -> ActionOutcome:
        if not await asyncio.to_thread(workflow.update_preset_event, event["key"], name=name, grace_hours=grace):
            raise ActionRefused('That event tracker is unavailable.')
        await workflow.force_refresh(context.guild)
        return ActionOutcome("complete", "private", text=f"Updated preset tracker **{name}**.")

    context.state.proposed_changes.append(PreparedAction(
        "edit_preset_event", {"event": event["key"]},
        ChangePreview(tuple(lines), recheck, summary=ACTION_EVENT_FORM_LABEL,
                      details=tuple(details), detail_access=frozenset({ACCESS_LEAD})),
        run,
    ))
    return {"status": "confirmation_required"}


async def _prepare(context: AgentRequestContext, values: Mapping[str, Any],
                   operation: str, classification: ActionClass) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("EventStatsCog") or context.bot.get_cog("EventStats")
    if workflow is None:
        raise ActionRefused('That event tracker is unavailable.')
    state = workflow.event_management_state(values["event"])
    if state is None:
        raise ActionRefused('That event tracker is unavailable.')
    event = state["event"]
    key = event["key"]
    name = f"**{event['name']}**"
    if operation == "set_event_enabled":
        enabled = values["enabled"]
        if event["enabled"] == enabled:
            return {"status": "no_change"}
        line = (ACTION_EVENT_MANAGE_ON if enabled else ACTION_EVENT_MANAGE_OFF).format(name=event["name"])
        text = f"{name} is {'on' if enabled else 'off'}."
    elif operation == "set_event_category":
        category_id = values.get("category_id")
        if category_id is not None:
            category = context.guild.get_channel(category_id)
            if not isinstance(category, discord.CategoryChannel):
                raise ActionRefused('That event tracker is unavailable.')
        else:
            category = None
        if event.get("category_id") == category_id:
            return {"status": "no_change"}
        old = context.guild.get_channel(event.get("category_id")) if event.get("category_id") else None
        if category is not None:
            line = f"⚙️ Move the {name} tracker to {category.mention}"
            text = f"{name} is in {category.mention}."
        else:
            place = old.mention if old else f"<#{event['category_id']}>"
            line = f"⚙️ Move the {name} tracker out of {place}"
            text = f"{name} is outside any category."
    elif operation == "move_event":
        edge = values.get("edge")
        position = values.get("position")
        if (edge is None) == (position is None):
            raise ActionRefused('That event tracker is unavailable.')
        target = (0 if edge == "top" else state["count"] - 1) if edge else position - 1
        if not 0 <= target < state["count"]:
            raise ActionRefused('That event tracker is unavailable.')
        if state["position"] == target:
            return {"status": "no_change"}
        line = ACTION_EVENT_MANAGE_MOVE.format(
            name=event["name"], old=state["position"] + 1, new=target + 1)
        text = f"Moved {name} to position {target + 1}."
    elif operation == "restore_event_defaults":
        if event["source"] != "preset":
            raise ActionRefused('That event tracker is unavailable.')
        line = ACTION_EVENT_MANAGE_RESET.format(name=event["name"])
        text = f"Restored default settings for {name}."
    elif operation == "delete_event":
        if event["source"] != "custom":
            raise ActionRefused('That event tracker is unavailable.')
        line = f"🗑️ Delete the {name} tracker"
        text = f"Deleted {name}."
        if event.get("channel_id"):
            line += f" and its voice channel <#{event['channel_id']}>"
            text = f"Deleted {name} and its voice channel."
    else:
        raise ActionRefused('That event tracker is unavailable.')

    async def recheck() -> str | None:
        live = workflow.event_management_state(key)
        if live is None:
            return "That event tracker no longer exists."
        current = live["event"]
        if current["name"] != event["name"]:
            return "That event tracker was renamed."
        if operation == "set_event_enabled" and current["enabled"] != event["enabled"]:
            return "That event tracker already has the requested status."
        if operation == "set_event_category":
            if current.get("category_id") != event.get("category_id"):
                return "The event tracker's category changed after the card was shown."
            if category_id is not None and not isinstance(context.guild.get_channel(category_id),
                                                          discord.CategoryChannel):
                return "The destination category no longer exists."
        if operation == "move_event":
            if live["position"] != state["position"]:
                return "The event tracker's position changed after the card was shown."
            if target >= live["count"] or (edge == "bottom" and target != live["count"] - 1):
                return "The destination position on the card changed."
        if operation == "restore_event_defaults":
            if current["source"] != "preset":
                return "That tracker no longer has preset settings to restore."
            if any(current.get(field) != event.get(field)
                   for field in ("enabled", "grace_period_hours", "category_id")):
                return "The preset tracker settings that would be reset changed."
        if operation == "delete_event":
            if current["source"] != "custom":
                return "That event tracker can no longer be deleted."
            if current.get("channel_id") != event.get("channel_id"):
                return "The voice channel that would be deleted changed."
        return None

    async def run() -> ActionOutcome:
        if operation == "set_event_enabled":
            ok = await asyncio.to_thread(workflow.toggle_event, key)
        elif operation == "set_event_category":
            ok = await asyncio.to_thread(workflow.set_event_category, key, category_id)
        elif operation == "move_event":
            ok = await asyncio.to_thread(workflow.move_event_to_position, key, target)
        elif operation == "restore_event_defaults":
            ok = await asyncio.to_thread(workflow.reset_preset_event, key)
        else:
            ok, _ = await workflow.delete_custom_event(context.guild, key)
        if not ok:
            raise ActionRefused('That event tracker is unavailable.')
        await workflow.force_refresh(context.guild)
        return ActionOutcome("complete", "private", text=text)

    context.state.proposed_changes.append(PreparedAction(
        operation, {"event": key},
        ChangePreview((), recheck, summary=ACTION_EVENT_MANAGE_LABEL, details=(line,),
                      detail_access=frozenset({ACCESS_LEAD})),
        run, action_class=classification,
    ))
    return {"status": "confirmation_required"}
