"""Connect checked command plans to feature adapters."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from elbow_helper.agent.engine.models import AgentCapabilityEffect, RegisteredAgentTool
from ..actions.outcomes import ActionOutcome, command_reply
from ..actions.contracts import ActionRefused, ChangePreview, PreparedAction
from elbow_helper.agent.conversation.wording import ACTION_UNAVAILABLE
from .registry import (
    CommandAdapter, CommandCapability, PreparedCommandChange,
    build_command_capabilities,
)
from ..engine.capability_contract import CapabilityContract


def _missing_value(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, (list, tuple, dict, set)) and not value


def _option_data(option: Any) -> dict[str, Any]:
    return {
        "name": option.name,
        "description": option.description,
        "choices": [
            {"label": label, "value": value}
            for label, value in zip(option.choices, option.choice_values)
        ],
    }


def _with_option_data(outcome: ActionOutcome, selected: CommandCapability,
                      values: Mapping[str, Any]) -> ActionOutcome:
    if outcome.status != "needs_input" or outcome.missing_options:
        return outcome
    return replace(outcome, missing_options=tuple(
        _option_data(option) for option in selected.option_info
        if option.name in selected.required or option.name not in values
    ))


def _record_outcome(context: Any, outcome: ActionOutcome,
                    command_name: str) -> ActionOutcome:
    outcome = replace(outcome, command_name=command_name)
    if outcome.visibility == "private" and outcome.text:
        outcome = replace(outcome, text="",
                          private_parts=(outcome.text, *outcome.private_parts))
    if (outcome.visibility == "private" and not outcome.private_parts
            and not outcome.attachments and outcome.private_panel is None):
        outcome = replace(outcome, private_parts=(command_reply([outcome]),))
    context.state.outcomes.append(outcome)
    if outcome.visibility == "public":
        context.state.attachments.extend(outcome.attachments)
    return outcome


def _can_use_command(context, selected):
    if selected.visible_to is None:
        return True
    member = context.guild.get_member(context.member.id)
    return member is not None and any(role.id in selected.visible_to for role in member.roles)


_COMMAND_ACCESS_LOST = "You no longer have a role required to use this command."


def _authorized_preview(context, selected, preview):
    if selected.visible_to is None:
        return preview

    async def recheck() -> str | None:
        if not _can_use_command(context, selected):
            return _COMMAND_ACCESS_LOST
        return await preview.recheck()

    return replace(preview, recheck=recheck)


def build_command_tools(
    bot: Any, adapters: Sequence[CommandAdapter], *, reserved_names: set[str] | None = None,
) -> tuple[dict[str, RegisteredAgentTool], dict[str, CommandCapability]]:
    capabilities = build_command_capabilities(bot, adapters, reserved_names=reserved_names)
    tools: dict[str, RegisteredAgentTool] = {}
    for name, capability in capabilities.items():
        async def handle(context, values, selected=capability):
            if not _can_use_command(context, selected):
                return {"error": ACTION_UNAVAILABLE, "cause": "access_denied"}
            missing_options = tuple(
                option for option in selected.option_info
                if option.name in selected.required
                and (option.name not in values or _missing_value(values[option.name]))
            )
            missing = tuple(option.description or option.name.replace("_", " ")
                            for option in missing_options)
            if not missing and selected.adapter.delivery == "confirm":
                if selected.adapter.prepare is None:
                    raise ValueError("Confirmed command needs a preview function")
                preview = await selected.adapter.prepare(context, values)
                if isinstance(preview, ActionOutcome):
                    if preview.status == "needs_input" and preview.missing_options:
                        return {"command": selected.adapter.path, "status": preview.status,
                                "visibility": preview.visibility,
                                "missing_fields": list(preview.missing),
                                "options": list(preview.missing_options)}
                    outcome = _record_outcome(
                        context, _with_option_data(preview, selected, values), selected.adapter.path,
                    )
                    return {"command": selected.adapter.path, "status": outcome.status,
                            "visibility": outcome.visibility}
                prepared_run = lambda: selected.adapter.run(context, values)
                if isinstance(preview, PreparedCommandChange):
                    prepared_run = preview.run
                    preview = preview.preview
                if not isinstance(preview, ChangePreview):
                    raise TypeError("Command preview is invalid")
                prepared = PreparedAction(
                    selected.adapter.path, dict(values), _authorized_preview(context, selected, preview),
                    _authorized_run(context, selected, prepared_run),
                    action_class=selected.adapter.classification,
                )
                context.state.proposed_changes.append(prepared)
                return {"command": selected.adapter.path, "status": "confirmation_required"}
            outcome = (ActionOutcome.needs_input(
                missing, options=tuple(_option_data(option) for option in missing_options),
            ) if missing
                       else await selected.adapter.run(context, values))
            if not isinstance(outcome, ActionOutcome):
                raise TypeError("Command adapter returned an invalid result")
            outcome = _with_option_data(outcome, selected, values)
            outcome = _record_outcome(context, outcome, selected.adapter.path)
            return {"command": selected.adapter.path, "status": outcome.status,
                    "visibility": outcome.visibility,
                    **({"cause": outcome.cause} if outcome.cause else {}),
                    **({"missing_fields": list(outcome.missing)} if outcome.missing else {})}
        member_fields = {
            field: kind for field, kind in capability.adapter.entity_options
            if kind in ("discord_member", "discord_member_set")
        }
        member_fields.update({option.name: "discord_member" for option in capability.option_info
                              if option.type_name in ("member", "user")})
        tools[name] = RegisteredAgentTool(
            capability.definition, handle, AgentCapabilityEffect.COMMAND,
            capability.adapter.classification, returns="command,status,visibility?",
            contract=CapabilityContract(entity_fields=tuple(member_fields.items())) if member_fields else None,
        )
    return tools, capabilities


def _authorized_run(context, selected, run):
    async def checked():
        if not _can_use_command(context, selected):
            raise ActionRefused(ACTION_UNAVAILABLE, reason=_COMMAND_ACCESS_LOST)
        return await run()
    return checked
