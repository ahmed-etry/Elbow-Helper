"""Confirmed standing requests and watcher controls."""

from __future__ import annotations

import asyncio
from calendar import day_name
from collections.abc import Callable, Mapping
from functools import partial
from datetime import datetime, timezone
import json
import re
from typing import Any
import discord

from elbow_helper.infrastructure.ai import AgentToolDefinition

from ..engine.capability_contract import CapabilityContract
from ..actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from ..actions.outcomes import ActionOutcome
from elbow_helper.agent.safety.access import accessible_message_channel
from elbow_helper.agent.safety.disclosure import can_show, request_scope
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_STANDING_ONCE, ACTION_STANDING_REPEAT, ACTION_STANDING_SAVE, ACTION_STANDING_SCOPE, ACTION_STANDING_NO_CHANGES, ACTION_STANDING_FIXED, ACTION_STANDING_ACTION, ACTION_STANDING_TIME, ACTION_STANDING_WATCHER_NAME, ACTION_STANDING_SAVE_LABELS, ACTION_STANDING_MANAGE_LABELS, ACTION_STANDING_OPERATIONS, ACTION_STANDING_TARGET_ONE, ACTION_STANDING_TARGET_MANY, ACTION_VALUE_YES, ACTION_VALUE_NO, ACTION_STANDING_REMINDER_NAME, ACTION_UNAVAILABLE, ACTION_SCHEDULE_END, ACTION_SCHEDULE_RUNS_ONE, ACTION_SCHEDULE_RUNS_MANY
from ..discord_actions.safety import check_can_send, check_post_access, resolve_channel
from ..discord_actions.messages import content_options, post_mentions
from ..discord_actions.direct_messages import dm_recipients
from ..engine.adapters import enabled_adapters
from ..commands.bridge import build_command_tools
from ..plan.checker import argument_issue

from .scope import has_raw_id, validate_scope
from .time_rules import schedule_preview, remaining_runs, timezone_name
from .destination_limits import require_destination_spacing
from .reminders import channel_reminder_content, reminder_members


TOOL_CONTRACTS = {
    "save_standing_rule": CapabilityContract(
        entity_fields=(("destination_channel_id", "discord_channel"),
                       ("member_ids", "discord_member_set"),
                       ("dm_member_ids", "discord_member_set")),
        source_scope="request_context",
        filter_fields=(
            "kind", "request", "schedule", "timezone", "allowed_actions", "reads",
            "condition", "repeat", "replace_id",
        ),
    ),
    "list_standing_rules": CapabilityContract(
        entity_fields=(), source_scope="request_context", filter_fields=("kind",),
    ),
    "manage_standing_rule": CapabilityContract(
        entity_fields=(), source_scope="request_context", filter_fields=("kind", "id", "operation"),
    ),
}


def _repository(context: AgentRequestContext):
    repository = context.action_repository
    if repository is None:
        raise ActionRefused("Standing requests are unavailable.")
    return repository


def entity_kind(value: str) -> str:
    if value not in ("request", "watcher", "reminder"):
        raise ActionRefused("Choose a saved request or watcher.")
    return value


def _schedule(values: Mapping[str, Any], *, watcher: bool, zone: str) -> tuple[datetime, ...]:
    rule = values.get("schedule")
    if not isinstance(rule, Mapping):
        raise ActionRefused("Choose a run time.")
    times = schedule_preview(rule, after=datetime.now(timezone.utc), watcher=watcher)
    if not times:
        raise ActionRefused("Choose a future run time.")
    return times


def _check_spacing(context, rule, next_at):
    repository = _repository(context)
    repository.validate_destination_spacing(
        guild_id=context.guild.id, requester_id=context.member.id,
        destination_channel_id=rule["destination_channel_id"], rule=rule,
        next_at=next_at, exclude_id=rule.get("replace_id"),
    )
    pending = []
    for action in context.state.proposed_changes:
        if action.path == "save_standing_rule":
            values = action.values
            times = schedule_preview(values["schedule"], after=datetime.now(timezone.utc),
                                     watcher=values["kind"] == "watcher")
            if times:
                pending.append({"rule": values, "destination_channel_id": values["destination_channel_id"],
                                "next_run_at": times[0].timestamp()})
        elif action.path == "manage_standing_rule" and action.values["operation"] == "resume":
            saved = repository.standing(kind=action.values["kind"], identifier=action.values["id"],
                                        requester_id=context.member.id)
            if saved is not None:
                pending.append(saved)
    require_destination_spacing(rule, next_at, requester_id=context.member.id,
                                channel_id=rule["destination_channel_id"], existing=pending)


def _allowed_capabilities(
    actions: list[Mapping[str, Any]], context: AgentRequestContext, registry_factory,
) -> None:

    registry = registry_factory()
    command_tools, _ = build_command_tools(context.bot, enabled_adapters())
    registry.update(command_tools)
    for entry in actions:
        name = entry["capability"]
        selected = registry.get(name)
        if name in {"save_standing_rule", "manage_standing_rule"} or selected is None or selected.action_class not in (ActionClass.CHANGE,
                                                                ActionClass.IRREVERSIBLE):
            raise ActionRefused("Choose an available change for this request.")
        properties = selected.definition.parameters.get("properties", {})
        named = set(entry["fixed_values"]) | set(entry["variable_fields"])
        required = set(selected.definition.parameters.get("required", ()))
        if not named <= set(properties) or not required <= named:
            raise ActionRefused("Set the fixed and changing values for each required action option.")


def watcher_reads(reads: Any, registry: Mapping[str, RegisteredAgentTool]) -> None:

    if not isinstance(reads, list) or not 1 <= len(reads) <= 8:
        raise ActionRefused("Choose at least one current or latest lookup.")
    for read in reads:
        if not isinstance(read, Mapping):
            raise ActionRefused("Choose current or latest lookups.")
        name = read.get("capability")
        arguments = read.get("arguments")
        tool = registry.get(name)
        if (tool is None or tool.action_class is not ActionClass.READ
                or tool.effect is not AgentCapabilityEffect.READ
                or not isinstance(arguments, Mapping)):
            raise ActionRefused("Watchers use read lookups only.")
        if argument_issue(registry, name, arguments) is not None:
            raise ActionRefused("Choose valid values for each watcher lookup.")
        contract = tool.contract
        if contract is None:
            raise ActionRefused("That lookup cannot be watched.")
        if contract.retained_fields or contract.source_scope in (
            "retained_channel_evidence", "retained_attachment", "request_attachment",
        ):
            raise ActionRefused("Watchers need fresh lookups, not earlier reports or attachments.")


def _validate_watcher(values: Mapping[str, Any], actions, registry_factory) -> None:
    if actions:
        raise ActionRefused("Watchers send alerts only.")
    watcher_reads(values.get("reads"), registry_factory())
    condition = values.get("condition")
    if not isinstance(condition, str) or not condition.strip():
        raise ActionRefused("Describe when the watcher should alert.")
    if has_raw_id(condition):
        raise ActionRefused("Describe the watcher condition with names instead of IDs.")


async def _watcher_destination(context, values, destination, registry_factory) -> None:
    await request_scope(context, refresh=True)
    sources = {}
    levels = set()
    registry = registry_factory()
    for read in values["reads"]:
        contract = registry[read["capability"]].contract
        levels.update(contract.required_access)
        for field in contract.channel_fields:
            selected = read["arguments"].get(field)
            identifiers = selected if isinstance(selected, list) else [selected]
            for identifier in identifiers:
                if identifier is None:
                    continue
                source = await accessible_message_channel(context, identifier)
                if source is None:
                    raise ActionRefused("That source cannot be shared in this channel.", cause="access_denied")
                sources[identifier] = source
    if values.get("deliver_to") == "dm":
        return
    if not await can_show(destination, sources, levels, context.guild,
                          examination_queries=getattr(context, "examination_queries", None),
                          thread_members=getattr(context, "disclosure_thread_members", None)):
        raise ActionRefused("That source cannot be shared in this channel.", cause="access_denied")


def _evidence_label(context: AgentRequestContext, name: str, value: Any) -> str | None:
    keys = {name, name + "_id"}
    labels: set[str] = set()

    def visit(item):
        if isinstance(item, Mapping):
            if any(str(item.get(key)) == str(value) for key in keys):
                label = next((item.get(key) for key in ("jump_url", "mention", "name", "title")
                              if isinstance(item.get(key), str) and item[key].strip()), None)
                if label:
                    labels.add(label)
            for child in item.values():
                visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    state = getattr(context, "state", None)
    for record in getattr(state, "evidence", ()):
        try:
            result = json.loads(record).get("result")
            visit(json.loads(result) if isinstance(result, str) else result)
        except (TypeError, ValueError, AttributeError):
            continue
    return next(iter(labels)) if len(labels) == 1 else None


def _field_label(name: str) -> str:
    if name.endswith("_ids"):
        name = name[:-4] + "s"
    else:
        name = name.removesuffix("_id")
    return name.replace("_", " ")


def _fixed_display(context: AgentRequestContext, name: str, value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(_fixed_display(context, name.removesuffix("s"), item)
                         for item in value)
    if isinstance(value, Mapping):
        return ", ".join(f"{_field_label(key)}: {_fixed_display(context, key, item)}"
                         for key, item in value.items())
    if name.endswith("role_id") or name == "role":
        role = context.guild.get_role(value)
        if role is None:
            raise ActionRefused("Choose a role still in this server.")
        return role.mention
    if name.endswith(("channel_id", "thread_id")) or name in ("channel", "thread"):
        channel = context.guild.get_channel_or_thread(value)
        if channel is None:
            raise ActionRefused("Choose a channel still in this server.")
        return channel.mention
    if name.endswith(("member_id", "user_id")) or name in ("member", "user"):
        member = context.guild.get_member(value)
        if member is None:
            raise ActionRefused("Choose a member still in this server.")
        return member.mention
    if isinstance(value, bool):
        return ACTION_VALUE_YES if value else ACTION_VALUE_NO
    label = _evidence_label(context, name, value)
    if label:
        return label
    if name.endswith("_id") or re.fullmatch(r"\d{17,20}", str(value)):
        raise ActionRefused("Choose a named target for each fixed action value.")
    return str(value)


def _preview_lines(values: Mapping[str, Any], *, kind: str, request: str,
                   times: tuple[datetime, ...], channel: Any,
                   actions: list[Mapping[str, Any]], context: AgentRequestContext) -> tuple[str, ...]:
    formatted = ", ".join(f"<t:{int(item.timestamp())}:f>" for item in times)
    destination = "your DMs" if values.get("deliver_to") == "dm" else channel.mention
    schedule = values["schedule"]
    if kind == "reminder":
        if values.get("dm_member_ids"):
            members = ", ".join(member.mention for member in dm_recipients(
                context, values["dm_member_ids"]))
            line = f"⏰ Send a reminder to {members} by DM at {formatted}"
        elif values.get("member_ids"):
            members = ", ".join(member.mention for member in reminder_members(
                context.guild, values["member_ids"]))
            line = f"⏰ Remind {members} in {channel.mention} at {formatted}"
        else:
            line = f"⏰ Post a reminder in {channel.mention} at {formatted}"
        lines = [line, ACTION_STANDING_SAVE.format(kind=ACTION_STANDING_REMINDER_NAME, request=request)]
    elif kind == "watcher":
        repeat = ACTION_STANDING_REPEAT if values.get("repeat", False) else ACTION_STANDING_ONCE
        lines = [f"⏰ Alert {destination} when {values['condition']}", repeat,
                 ACTION_STANDING_SAVE.format(kind=ACTION_STANDING_WATCHER_NAME, request=request),
                 ACTION_STANDING_TIME.format(times=formatted)]
    else:
        timing = f"on {formatted}"
        if schedule["kind"] == "interval":
            seconds = schedule["seconds"]
            for size, unit in ((3600, "hour"), (60, "minute"), (1, "second")):
                if seconds % size == 0:
                    count = seconds // size
                    timing = f"every {count} {unit}{'s' if count != 1 else ''}"
                    break
        elif schedule["kind"] in ("weekly", "monthly"):
            days = sorted(set(schedule["days"]))
            if schedule["kind"] == "weekly":
                cadence = ", ".join(day_name[day] for day in days) + " each week"
            else:
                label = "day" if len(days) == 1 else "days"
                cadence = f"{label} {', '.join(map(str, days))} each month"
            timing = f"on {cadence} at {schedule['time']} ({schedule['timezone']})"
        lines = [f"📅 Run “{request}” {timing} and send results to {destination}"]
        if schedule["kind"] != "once":
            lines.append(ACTION_STANDING_TIME.format(times=formatted))
    lines.append(ACTION_STANDING_SCOPE if actions else ACTION_STANDING_NO_CHANGES)
    if "end_utc" in schedule:
        end = datetime.fromisoformat(schedule["end_utc"].replace("Z", "+00:00"))
        lines.append(ACTION_SCHEDULE_END.format(time=f"<t:{int(end.timestamp())}:f>"))
    elif "runs" in schedule:
        lines.append(ACTION_SCHEDULE_RUNS_ONE if schedule["runs"] == 1
                     else ACTION_SCHEDULE_RUNS_MANY.format(count=schedule["runs"]))
    for action in actions:
        lines.append(ACTION_STANDING_ACTION.format(
            action=action["scope_text"].rstrip(". "), targets=action["max_targets"],
            target_word=ACTION_STANDING_TARGET_ONE if action["max_targets"] == 1
                        else ACTION_STANDING_TARGET_MANY,
        ))
        fixed = action["fixed_values"]
        if fixed:
            rendered = ", ".join(
                f"{_field_label(name)}: {_fixed_display(context, name, value)}"
                for name, value in fixed.items()
            )
            lines.append(ACTION_STANDING_FIXED.format(values=rendered))
    return tuple(lines)


async def prepare_save(
    context: AgentRequestContext, values: Mapping[str, Any], *, registry_factory,
) -> Mapping[str, Any]:
    repository = _repository(context)
    kind = entity_kind(values["kind"])
    if kind == "reminder":
        values = {
            **values,
            "request": values.get("text", ""),
            "destination_channel_id": values.get(
                "destination_channel_id", context.source_message.channel.id,
            ),
        }
    elif "request" not in values or "destination_channel_id" not in values:
        raise ActionRefused(ACTION_UNAVAILABLE)
    if values.get("deliver_to", "channel") not in ("channel", "dm"):
        raise ActionRefused(ACTION_UNAVAILABLE)
    if kind == "reminder" and values.get("deliver_to") == "dm" and "member_ids" in values:
        if "dm_member_ids" in values and values["dm_member_ids"] != values["member_ids"]:
            raise ActionRefused(ACTION_UNAVAILABLE)
        values = {**values, "dm_member_ids": values["member_ids"]}
    if kind == "reminder" and values.get("dm_member_ids"):
        if "member_ids" in values and values["member_ids"] != values["dm_member_ids"]:
            raise ActionRefused(ACTION_UNAVAILABLE)
        dm_recipients(context, values["dm_member_ids"])
        values = {key: value for key, value in values.items() if key != "member_ids"}
        values = {**values, "deliver_to": "dm"}
    elif kind == "reminder" and values.get("deliver_to", "channel") == "channel" and "member_ids" in values:
        reminder_members(context.guild, values["member_ids"])
    request = str(values["request"]).strip()
    maximum = (
        50000 if kind == "reminder" and values.get("deliver_to", "channel") == "channel"
        else 4000
    )
    if kind == "reminder" and (not request or len(request) > maximum):
        raise ActionRefused(ACTION_UNAVAILABLE)
    if not request or len(request) > maximum:
        raise ActionRefused("Describe the request in fewer than 4,000 characters.")
    schedule = values.get("schedule")
    local_time = isinstance(schedule, Mapping) and schedule.get("kind") in ("weekly", "monthly")
    zone = (values.get("timezone")
            or (schedule.get("timezone") if isinstance(schedule, Mapping) else None)
            or await asyncio.to_thread(repository.member_timezone, context.member.id))
    if local_time and not zone:
        return {"status": "needs_input", "missing": ["timezone"]}
    zone = timezone_name(zone) if zone else ""
    if local_time:
        values = {**values, "schedule": {**schedule, "timezone": zone}}
    times = _schedule(values, watcher=kind == "watcher", zone=zone)
    channel = await resolve_channel(context, values["destination_channel_id"])
    if values.get("deliver_to", "channel") == "channel":
        check_post_access(channel, context.member, context.guild.me)
        check_can_send(channel)
        if kind == "reminder":
            post_mentions(context, values, channel_reminder_content(context.guild, values), channel)
    elif kind == "reminder" and not values.get("dm_member_ids"):
        raise ActionRefused(ACTION_UNAVAILABLE)
    actions = values.get("allowed_actions", [])
    if not isinstance(actions, list):
        raise ActionRefused("Choose the changes this request may make.")
    actions = [dict(item) if isinstance(item, Mapping) else item for item in actions]
    if kind == "reminder" and (actions or values.get("reads")):
        raise ActionRefused(ACTION_UNAVAILABLE)
    validate_scope(actions)
    if actions:
        _allowed_capabilities(actions, context, registry_factory)
    if kind == "watcher":
        _validate_watcher(values, actions, registry_factory)
        await _watcher_destination(context, values, channel, registry_factory)
    await asyncio.to_thread(_check_spacing, context, values, times[0].timestamp())
    lines = _preview_lines(values, kind=kind, request=request,
                           times=times, channel=channel, actions=actions,
                           context=context)
    rule = dict(values)
    rule["timezone"] = zone
    rule["allowed_actions"] = actions
    detail_sources = frozenset(context.state.source_channels) | {
        context.source_message.channel.id,
    }
    detail_access = frozenset(context.state.required_access)
    rule["detail_sources"] = sorted(detail_sources)
    rule["detail_access"] = sorted(detail_access)
    identifier = values.get("replace_id")
    version = None
    if identifier:
        current = await asyncio.to_thread(repository.standing, kind=kind, identifier=identifier,
                                          requester_id=context.member.id)
        if current is None or current["status"] == "cancelled":
            raise ActionRefused("That saved rule is unavailable.")
        version = current["version"]

    async def recheck() -> str | None:
        nonlocal version
        refreshed = await resolve_channel(context, values["destination_channel_id"])
        if values.get("deliver_to", "channel") == "channel":
            check_post_access(refreshed, context.member, context.guild.me)
            if kind == "reminder":
                post_mentions(context, values, channel_reminder_content(context.guild, values), refreshed)
        elif kind == "reminder":
            dm_recipients(context, values["dm_member_ids"])
        if kind == "watcher":
            await _watcher_destination(context, values, refreshed, registry_factory)
        try:
            await asyncio.to_thread(
                repository.validate_destination_spacing,
                guild_id=context.guild.id, requester_id=context.member.id,
                destination_channel_id=channel.id, rule=rule, next_at=times[0].timestamp(),
                exclude_id=identifier,
            )
        except ActionRefused:
            return "This schedule is now too close to another rule for the same destination."
        if not identifier:
            return None
        updated = await asyncio.to_thread(
            repository.standing, kind=kind, identifier=identifier, requester_id=context.member.id,
        )
        if updated is None or updated["status"] == "cancelled":
            return "The saved rule to replace is no longer available."
        if updated["rule"] != current["rule"]:
            return "The saved rule was edited after the card was shown."
        if updated["destination_channel_id"] != current["destination_channel_id"]:
            return "The saved rule's destination changed after the card was shown."
        if updated["status"] != current["status"]:
            return "The saved rule's status changed after the card was shown."
        if updated["lease_owner"] is not None:
            return "The saved rule is currently running."
        version = updated["version"]
        return None

    async def run() -> ActionOutcome:
        if identifier:
            changed = await asyncio.to_thread(
                repository.replace_standing, kind=kind, identifier=identifier, requester_id=context.member.id,
                rule=rule, destination_channel_id=channel.id,
                next_at=times[0].timestamp(), expected_version=version,
            )
            if not changed:
                raise ActionRefused("That saved rule changed.")
        else:
            await asyncio.to_thread(
                repository.create_standing, kind=kind, guild_id=context.guild.id, requester_id=context.member.id,
                destination_channel_id=channel.id, rule=rule,
                next_at=times[0].timestamp(),
            )
        if zone:
            await asyncio.to_thread(repository.set_member_timezone, context.member.id, zone)
        if kind == "request":
            text = f"Scheduled “{request}”. Next run {discord.utils.format_dt(times[0])}."
        elif kind == "watcher":
            text = f"Watcher set for {values['condition']}."
        else:
            formatted = ", ".join(discord.utils.format_dt(time, "f") for time in times)
            if values.get("dm_member_ids"):
                members = ", ".join(f"<@{member_id}>" for member_id in values["dm_member_ids"])
                text = f"DM reminder set for {members} at {formatted}."
            else:
                text = f"Reminder set for {formatted} in {channel.mention}."
        return ActionOutcome("complete", text=text)

    context.state.proposed_changes.append(PreparedAction(
        "save_standing_rule", rule,
        ChangePreview((), recheck, summary=ACTION_STANDING_SAVE_LABELS[kind],
                      details=lines,
                      detail_sources=detail_sources, detail_access=detail_access,
                      count=len(values.get("dm_member_ids", ())) or 1),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


async def list_standing(context: AgentRequestContext,
                        values: Mapping[str, Any]) -> Mapping[str, Any]:
    records = await asyncio.to_thread(_repository(context).list_standing,
                                      requester_id=context.member.id, kind=values.get("kind"))
    for record in records:
        context.state.source_channels.update(record["rule"].get("detail_sources", ()))
        context.state.required_access.update(record["rule"].get("detail_access", ()))
    return {"rules": [{
        "id": item.get("request_id") or item.get("watcher_id"),
        "kind": item["kind"], "request": item["rule"].get("request", item["rule"].get("text", "")),
        "status": item["status"],
        "next_at": item.get("next_run_at") or item.get("next_check_at"),
        "end_utc": item["rule"].get("schedule", {}).get("end_utc"),
        "runs": item["rule"].get("schedule", {}).get("runs"),
        "dm_member_ids": item["rule"].get("dm_member_ids", []),
        "member_ids": item["rule"].get("member_ids", item["rule"].get("dm_member_ids", [])),
        "runs_left": 0 if item["status"] == "completed" else remaining_runs(
            item["rule"].get("schedule", {}),
            next_at=item.get("next_run_at") or item.get("next_check_at"),
            runs_completed=item["rule"].get("runs_completed", 0), now=datetime.now(timezone.utc),
        ),
    } for item in records]}


async def prepare_manage(context: AgentRequestContext,
                         values: Mapping[str, Any]) -> Mapping[str, Any]:
    repository = _repository(context)
    kind = entity_kind(values["kind"])
    operation = values["operation"]
    if operation not in ("pause", "resume", "cancel"):
        raise ActionRefused("Choose pause, resume or cancel.")
    identifier = values["id"]
    current = await asyncio.to_thread(repository.standing, kind=kind, identifier=identifier,
                                      requester_id=context.member.id)
    if current is None or current["status"] not in ("active", "paused"):
        raise ActionRefused("That saved rule is unavailable.")
    target = "active" if operation == "resume" else ("paused" if operation == "pause" else "cancelled")
    if operation == "resume":
        await asyncio.to_thread(
            _check_spacing, context, {**current["rule"], "replace_id": identifier,
                                      "destination_channel_id": current["destination_channel_id"]},
            current.get("next_run_at", current.get("next_check_at")),
        )
    icon = "📅" if kind == "request" else "⏰"
    subject = {"request": "", "watcher": " the watcher for", "reminder": " the reminder"}[kind]
    description = f"{subject} “{current['rule']['request']}”"
    line = f"{icon} {ACTION_STANDING_OPERATIONS[operation]}{description}"

    async def recheck() -> str | None:
        refreshed = await asyncio.to_thread(repository.standing, kind=kind, identifier=identifier,
                                           requester_id=context.member.id)
        if refreshed is None:
            return "That saved rule no longer exists."
        applicable = ("paused",) if operation == "resume" else (
            ("active",) if operation == "pause" else ("active", "paused")
        )
        if refreshed["status"] not in applicable:
            return "The saved rule's status no longer allows that action."
        if refreshed["rule"]["request"] != current["rule"]["request"]:
            return "The saved rule's text changed after the card was shown."
        if operation == "resume":
            try:
                await asyncio.to_thread(
                    repository.validate_destination_spacing,
                    guild_id=context.guild.id, requester_id=context.member.id,
                    destination_channel_id=refreshed["destination_channel_id"], rule=refreshed["rule"],
                    next_at=refreshed.get("next_run_at", refreshed.get("next_check_at")),
                    exclude_id=identifier,
                )
            except ActionRefused:
                return "That rule's schedule is now too close to another rule for the same destination."
        return None

    async def run() -> ActionOutcome:
        if not await asyncio.to_thread(repository.set_standing_status, kind=kind, identifier=identifier,
                                       requester_id=context.member.id, status=target):
            raise ActionRefused("That saved rule changed.")
        verb = {"pause": "Paused", "resume": "Resumed", "cancel": "Cancelled"}[operation]
        return ActionOutcome("complete", text=f"{verb}{description}.")

    context.state.proposed_changes.append(PreparedAction(
        "manage_standing_rule", dict(values),
        ChangePreview((), recheck, summary=ACTION_STANDING_MANAGE_LABELS[kind], details=(line,),
                      detail_sources=frozenset(current["rule"].get("detail_sources", ())),
                      detail_access=frozenset(current["rule"].get("detail_access", ()))),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


def standing_tools(
    registry_factory: Callable[[], dict[str, RegisteredAgentTool]],
) -> tuple[RegisteredAgentTool, ...]:
    save = AgentToolDefinition(
        "save_standing_rule",
        "Save/change a reminder, request or watcher.",
        {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["request", "watcher", "reminder"]},
            **content_options(),
            "member_ids": {
                "type": "array", "minItems": 1, "maxItems": 50, "uniqueItems": True,
                "items": {"type": "integer", "minimum": 1},
            },
            "dm_member_ids": {
                "type": "array", "minItems": 1, "maxItems": 50, "uniqueItems": True,
                "items": {"type": "integer", "minimum": 1},
            },
            "deliver_to": {"type": "string", "enum": ["channel", "dm"]},
            "request": {"type": "string"},
            "schedule": {"type": "object", "properties": {
                "kind": {"type": "string", "enum": ["once", "interval", "weekly", "monthly"]},
                "at_utc": {"type": "string"}, "anchor_utc": {"type": "string"},
                "seconds": {"type": "integer"}, "timezone": {"type": "string"},
                "end_utc": {"type": "string"}, "runs": {"type": "integer", "minimum": 1},
                "time": {"type": "string"}, "days": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 31}},
            }, "anyOf": [
                {"properties": {"kind": {"enum": ["weekly"]},
                                "days": {"type": "array", "items": {"type": "integer", "minimum": 0, "maximum": 6}}}},
                {"properties": {"kind": {"enum": ["monthly"]},
                                "days": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 31}}}},
                {"properties": {"kind": {"enum": ["once", "interval"]}}},
            ]},
            "timezone": {"type": "string"},
            "destination_channel_id": {"type": "integer"},
            "allowed_actions": {"type": "array", "items": {"type": "object", "properties": {
                "capability": {"type": "string"},
                "fixed_values": {"type": "object", "additionalProperties": True},
                "variable_fields": {"type": "array", "items": {"type": "string"}},
                "max_targets": {"type": "integer"}, "scope_text": {"type": "string"},
            }}},
            "reads": {"type": "array", "items": {"type": "object", "properties": {
                "capability": {"type": "string"},
                "arguments": {"type": "object", "additionalProperties": True},
            }}},
            "condition": {"type": "string"},
            "repeat": {"type": "boolean"},
            "replace_id": {"type": "string"},
        }, "required": ["kind", "schedule"]},
        usage_note=(
            "Channel reminders ping member_ids. Requests need fixed values in scope_text, variable fields "
            "and target limits. Watchers need fresh reads, condition and repeat choice."
        ),
    )
    listing = AgentToolDefinition(
        "list_standing_rules", "List this member's reminders, saved requests and watchers.",
        {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["request", "watcher", "reminder"]},
        }},
    )
    manage = AgentToolDefinition(
        "manage_standing_rule", "Pause, resume or cancel this member's reminder, saved request or watcher.",
        {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["request", "watcher", "reminder"]},
            "id": {"type": "string"},
            "operation": {"type": "string", "enum": ["pause", "resume", "cancel"]},
        }, "required": ["kind", "id", "operation"]},
    )
    return (
        RegisteredAgentTool(save, partial(prepare_save, registry_factory=registry_factory), AgentCapabilityEffect.COMMAND,
                            ActionClass.CHANGE,
            contract=TOOL_CONTRACTS[save.name],
        ),
        RegisteredAgentTool(listing, list_standing,
            contract=TOOL_CONTRACTS[listing.name],
        ),
        RegisteredAgentTool(manage, prepare_manage, AgentCapabilityEffect.COMMAND,
                            ActionClass.CHANGE,
            contract=TOOL_CONTRACTS[manage.name],
        ),
    )
