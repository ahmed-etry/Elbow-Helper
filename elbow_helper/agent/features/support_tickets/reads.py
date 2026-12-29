"""Permission-filtered metadata reads for current support tickets."""

from __future__ import annotations

from typing import Any, Mapping
from uuid import uuid4

from elbow_helper.agent.engine.tool_factory import read_tools

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import (
    accessible_message_channel, hidden_matches, message_channel_unavailable, require_evidence_access,
)
from elbow_helper.agent.reports.base import ArtifactCapacityError, retain_report
from elbow_helper.agent.engine.models import AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.features.support_tickets.report import SupportTicketReport


_ACTIVITY_STATUSES = {"no_message_id", "channel_last_message"}


TOOL_CONTRACTS = {
    "read_accessible_support_tickets": CapabilityContract(
        entity_fields=(("channel_id", "support_ticket_channel"),),
        source_scope="channel_status", channel_fields=("channel_id",),
        result_channel_lists=(("tickets", "channel_id"),),
        result_sources_within_query=True,
    ),
    "read_support_ticket_report": CapabilityContract(
        entity_fields=(
            ("report_id", "support_ticket_report"),
            ("channel_id", "support_ticket_channel"),
            ("owner_member_id", "discord_member"),
        ),
        source_scope="retained_channel_evidence", channel_fields=("channel_id",),
        result_channel_lists=(("tickets", "channel_id"),),
        result_sources_within_query=True,
        filter_fields=("owner_can_send", "activity_status"), retained_fields=("report_id",),
    ),
}


def support_tools() -> tuple[RegisteredAgentTool, ...]:
    definitions = (
        (
            "read_accessible_support_tickets",
            "Read accessible support ticket metadata and activity timestamps.",
            {"channel_id": {"type": "integer", "minimum": 1}},
            (),
            read_accessible_support_tickets,
        ),
        (
            "read_support_ticket_report",
            "Read a page of the retained support ticket report.",
            {
                "report_id": {"type": "string", "maxLength": 32},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
                "channel_id": {"type": "integer", "minimum": 1},
                "owner_member_id": {"type": "integer", "minimum": 1},
                "owner_can_send": {"type": "boolean"},
                "activity_status": {
                    "type": "string",
                    "enum": sorted(_ACTIVITY_STATUSES),
                },
            },
            ("report_id",),
            read_support_ticket_report,
        ),
    )
    return read_tools(definitions, TOOL_CONTRACTS)


async def read_accessible_support_tickets(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if context.support_queries is None:
        return {"error": "Support ticket metadata is not available."}
    selected_channel_id = arguments.get("channel_id")
    if selected_channel_id is not None and (
        type(selected_channel_id) is not int or selected_channel_id <= 0
    ):
        return {"error": "A valid support ticket channel ID is required."}
    support_workflow = context.bot.get_cog("SupportActions")
    ticket_state = getattr(support_workflow, "ticket_state", None)
    state = getattr(ticket_state, "state", {})
    other_ticket_ids = {
        int(channel_id) for channel_id, info in state.items()
        if info.get("source") in {"recruitment", "examination"}
    }
    registered_channel_ids = tuple(
        int(channel_id) for channel_id in state if int(channel_id) not in other_ticket_ids
    )
    try:
        registrations = tuple(
            row for row in context.support_queries.ticket_registrations(
                context.guild, registered_channel_ids=registered_channel_ids,
            )
            if row.channel_id not in other_ticket_ids
            and (selected_channel_id is None or row.channel_id == selected_channel_id)
        )
    except ValueError:
        return {"error": "Support ticket channels could not be listed."}
    if selected_channel_id is not None and not registrations:
        channel = await accessible_message_channel(context, selected_channel_id)
        if channel is None:
            return message_channel_unavailable(context, selected_channel_id)
        # Recruitment and examination have their own inventories. A direct
        # lookup can still identify the workflow without reading its case.
        info = ticket_state.registration(channel.id) if ticket_state is not None else None
        if info is not None:
            context.state.source_channels.add(channel.id)
            await require_evidence_access(context)
            actor = context.guild.get_member(context.member.id)
            close = support_workflow.prepare_support_close(context.guild, channel, actor)
            return {"selected_channel_id": channel.id, "report_id": None, "tickets": [{
                "channel_id": channel.id, "source": info.get("source", "reactivation"),
                "can_use_close_command": close["issue"] is None,
            }]}
        return {"error": "This ticket wasn't opened by Elbow Helper."}
    accessible = []
    for registration in registrations:
        channel = await accessible_message_channel(context, registration.channel_id)
        if channel is not None:
            accessible.append(channel)
    if selected_channel_id is not None and not accessible:
        return message_channel_unavailable(context, selected_channel_id)
    try:
        snapshot = context.support_queries.metadata_snapshot(
            tuple(accessible), registered_channel_ids=registered_channel_ids,
        )
        if {row.channel_id for row in snapshot.tickets} != {
            channel.id for channel in accessible
        }:
            raise ValueError("Support ticket snapshot does not match authorized channels")
        report = SupportTicketReport(
            uuid4().hex,
            context.guild.id,
            len(registrations),
            len(registrations) - len(accessible),
            snapshot,
        )
    except ValueError:
        return {"error": "Support ticket metadata could not be read."}
    context.state.source_channels.update(row.channel_id for row in snapshot.tickets)
    await require_evidence_access(context)
    left_out = hidden_matches(context, (row.channel_id for row in registrations))
    if not report.snapshot.tickets:
        return {**report.manifest(), "report_id": None, "tickets": [],
                "selected_channel_id": selected_channel_id, **left_out}
    try:
        retain_report(context.state.reports, report)
    except ArtifactCapacityError:
        return {
            "error": (
                "The complete support ticket metadata report is too large to retain "
                "in this conversation."
            )
        }
    return {**report.page(), "selected_channel_id": selected_channel_id, **left_out}


async def read_support_ticket_report(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if not isinstance(report, SupportTicketReport) or report.guild_id != context.guild.id:
        return {
            "error": (
                "That support ticket metadata report is not available in this "
                "conversation. Read the ticket metadata again."
            )
        }
    for key in ("channel_id", "owner_member_id"):
        value = arguments.get(key)
        if value is not None and (type(value) is not int or value <= 0):
            return {"error": f"A valid {key.replace('_', ' ')} is required."}
    owner_can_send = arguments.get("owner_can_send")
    if owner_can_send is not None and type(owner_can_send) is not bool:
        return {"error": "The owner send-permission filter must be true or false."}
    activity_status = arguments.get("activity_status")
    if activity_status is not None and activity_status not in _ACTIVITY_STATUSES:
        return {
            "error": "Unknown support ticket activity status.",
            "known_activity_statuses": sorted(_ACTIVITY_STATUSES),
        }
    result = report.page(
        offset=arguments.get("offset", 0),
        limit=arguments.get("limit", 25),
        channel_id=arguments.get("channel_id"),
        owner_member_id=arguments.get("owner_member_id"),
        owner_can_send=owner_can_send,
        activity_status=activity_status,
    )
    await require_evidence_access(context)
    return result


__all__ = ["support_tools"]
