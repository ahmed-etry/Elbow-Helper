"""Permission-filtered Missing Elder evidence adapters."""

from __future__ import annotations

import asyncio

from typing import Any, Mapping
from uuid import uuid4

from elbow_helper.configuration.channels import CLAN_LEADERSHIP_CHANNELS
from elbow_helper.configuration.roles import LEAD_PLUS
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import (
    accessible_message_channel, hidden_matches, message_channel_unavailable, private_lookup_refusal,
    require_evidence_access,
)
from elbow_helper.agent.reports.base import ArtifactCapacityError, retain_report
from elbow_helper.agent.features.clan_reporting.report import MissingElderReport
from elbow_helper.agent.engine.models import AgentRequestContext, RegisteredAgentTool


TOOL_CONTRACTS = {
    "read_missing_elder_accounts": CapabilityContract(
        entity_fields=(
            ("clan_codes", "clan_set"), ("clan_code", "clan"), ("member_id", "discord_member"),
        ),
    ),
    "read_missing_elder_report": CapabilityContract(
        entity_fields=(
            ("report_id", "missing_elder_report"),
            ("clan_code", "clan"),
            ("member_id", "discord_member"),
        ),
        retained_fields=("report_id",),
    ),
}


def clan_reporting_tools() -> tuple[RegisteredAgentTool, ...]:
    clan_code = {
        "type": "string", "enum": list(CLAN_LEADERSHIP_CHANNELS),
    }
    definitions = (
        (
            "read_missing_elder_accounts",
            "Read the Missing Elder calculation for accessible family clans.",
            {
                "clan_codes": {
                    "type": "array", "items": clan_code,
                    "minItems": 1, "maxItems": len(CLAN_LEADERSHIP_CHANNELS),
                    "uniqueItems": True,
                },
                "clan_code": clan_code,
                "member_id": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            (), read_missing_elder_accounts,
        ),
        (
            "read_missing_elder_report",
            "Read another filtered page from one saved Missing Elder report.",
            {
                "report_id": {
                    "type": "string", "minLength": 1, "maxLength": 32,
                },
                "clan_code": clan_code,
                "member_id": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            ("report_id",), read_missing_elder_report,
        ),
    )
    return tuple(RegisteredAgentTool(
        AgentToolDefinition(
            name=name, description=description,
            parameters={
                "type": "object", "properties": properties,
                "required": list(required), "additionalProperties": False,
            },
        ), handler,
        contract=TOOL_CONTRACTS[name],
    ) for name, description, properties, required, handler in definitions)


async def read_missing_elder_accounts(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if context.clan_reporting_queries is None:
        return {"error": "Missing Elder evidence is not available."}
    try:
        requested = _clan_codes(arguments.get("clan_codes"))
    except ValueError as error:
        return {"error": str(error)}
    accessible = []
    omitted = []
    for clan_code in requested:
        channel_id = CLAN_LEADERSHIP_CHANNELS[clan_code]
        if await accessible_message_channel(context, channel_id) is None:
            omitted.append(clan_code)
        else:
            accessible.append(clan_code)
    private = hidden_matches(context, (CLAN_LEADERSHIP_CHANNELS[code] for code in omitted))
    if not accessible:
        if len(omitted) == 1:
            return message_channel_unavailable(context, CLAN_LEADERSHIP_CHANNELS[omitted[0]])
        if private:
            return private_lookup_refusal()
        return {
            "error": "No selected clan leadership source is accessible.",
            "cause": "access_denied",
            "omitted_inaccessible_clan_codes": omitted,
        }
    try:
        snapshot = (await asyncio.to_thread(context.clan_reporting_queries.missing_elder_snapshot, tuple(accessible)))
        report = MissingElderReport(
            uuid4().hex, context.guild.id,
            tuple(sorted(
                CLAN_LEADERSHIP_CHANNELS[code] for code in accessible
            )),
            tuple(
                code for code in CLAN_LEADERSHIP_CHANNELS if code in omitted
            ),
            snapshot,
        )
    except (RuntimeError, TypeError, ValueError):
        return {"error": "Missing Elder evidence could not be read completely."}
    context.state.source_channels.update(report.source_channels)
    await require_evidence_access(context)
    try:
        retain_report(context.state.reports, report)
    except ArtifactCapacityError:
        return {
            "error": (
                "The complete Missing Elder report is too large to retain "
                "in this conversation."
            ),
        }
    try:
        return {**_page(report, arguments, context.guild), **private}
    except ValueError as error:
        context.state.reports.pop(report.report_id, None)
        return {"error": str(error)}


async def read_missing_elder_report(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if (
        not isinstance(report, MissingElderReport)
        or report.guild_id != context.guild.id
    ):
        return {
            "error": (
                "That Missing Elder report is not available in this "
                "conversation."
            ),
        }
    try:
        result = _page(report, arguments, context.guild)
    except ValueError as error:
        return {"error": str(error)}
    await require_evidence_access(context)
    return result


def _clan_codes(value: Any) -> tuple[str, ...]:
    if value is None:
        return tuple(CLAN_LEADERSHIP_CHANNELS)
    if (
        not isinstance(value, list) or not value
        or len(value) > len(CLAN_LEADERSHIP_CHANNELS)
        or any(not isinstance(code, str) for code in value)
        or len(set(value)) != len(value)
        or any(code not in CLAN_LEADERSHIP_CHANNELS for code in value)
    ):
        raise ValueError("Select one or more known family clan codes.")
    return tuple(value)


def _page(
    report: MissingElderReport, arguments: Mapping[str, Any], guild: Any,
) -> dict[str, Any]:
    # Imported at call time: the agent loop imports these reads, so a module-level import could cycle.
    from elbow_helper.agent.loop.names import access_labels
    return report.page(
        lead_plus_label=access_labels(guild, {"lead_plus": LEAD_PLUS})["lead_plus"],
        clan_code=arguments.get("clan_code"),
        member_id=arguments.get("member_id"),
        offset=arguments.get("offset", 0),
        limit=arguments.get("limit", 25),
    )


__all__ = [
    "clan_reporting_tools", "read_missing_elder_accounts",
    "read_missing_elder_report",
]
