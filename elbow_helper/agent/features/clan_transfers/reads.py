"""Read waiting accounts with the destination chat's access rules."""

from uuid import uuid4

from elbow_helper.features.clan_transfers.config import DESTINATIONS
from elbow_helper.infrastructure.ai import AgentToolDefinition
from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.engine.models import RegisteredAgentTool
from elbow_helper.agent.reports.base import ArtifactCapacityError, retain_report
from elbow_helper.agent.safety.access import accessible_message_channel, hidden_matches, require_evidence_access
from .report import TransferReport


WAITING_NOTE = "Everyone listed is still waiting: an account comes off once it's in the clan, after a cancel, or after 12 hours."
CLAN_OPTION = {"type": "string", "enum": sorted(DESTINATIONS)}


async def _can_see_destination(context, channel_id):
    channel = await accessible_message_channel(context, channel_id)
    member = context.guild.get_member(context.member.id)
    return channel is not None and member is not None and channel.permissions_for(member).view_channel


def transfer_tools():
    return (
        RegisteredAgentTool(
            AgentToolDefinition(
                name="read_pending_transfer_requests",
                description="Read which accounts are waiting to join each family clan, from clan chats the requester can see.",
                parameters={"type": "object", "properties": {"clan_code": CLAN_OPTION},
                            "required": [], "additionalProperties": False},
                usage_note=WAITING_NOTE,
            ), read_pending_transfer_requests,
            contract=CapabilityContract(entity_fields=(("clan_code", "destination_clan"),)),
        ),
        RegisteredAgentTool(
            AgentToolDefinition(
                name="read_pending_transfer_report",
                description="Read a page of the retained pending transfer report.",
                parameters={"type": "object", "properties": {
                    "report_id": {"type": "string", "maxLength": 32},
                    "offset": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 25},
                    "clan_code": CLAN_OPTION,
                    "member_id": {"type": "integer", "minimum": 1},
                }, "required": ["report_id"], "additionalProperties": False},
            ), read_pending_transfer_report,
            contract=CapabilityContract(
                entity_fields=(("report_id", "pending_transfer_report"), ("clan_code", "destination_clan"),
                               ("member_id", "discord_member")),
                retained_fields=("report_id",),
            ),
        ),
    )


async def read_pending_transfer_requests(context, arguments):
    await require_evidence_access(context)
    if context.transfer_queries is None:
        return {"error": "Stored clan transfer requests could not be read."}
    selected = arguments.get("clan_code")
    if selected is not None and selected not in DESTINATIONS:
        return {"error": "Unknown Brown Elbow transfer destination."}
    codes = (selected,) if selected is not None else tuple(DESTINATIONS)
    accessible = []
    for code in codes:
        channel_id = DESTINATIONS[code][0]
        if await _can_see_destination(context, channel_id):
            accessible.append(code)
            context.state.source_channels.add(channel_id)
    await require_evidence_access(context)
    observed_at, rows = context.transfer_queries.pending(accessible)
    _, waiting_elsewhere = context.transfer_queries.pending([code for code in codes if code not in accessible])
    left_out = hidden_matches(context, (DESTINATIONS[row.clan_code][0] for row in waiting_elsewhere))
    report = TransferReport(uuid4().hex, context.guild.id, observed_at, len(codes) - len(accessible), rows)
    if rows:
        try:
            retain_report(context.state.reports, report)
        except ArtifactCapacityError:
            return {"error": "The complete pending transfer report is too large to retain in this conversation."}
    return {**report.page(), "selected_clan_code": selected, **left_out}


async def read_pending_transfer_report(context, arguments):
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if not isinstance(report, TransferReport) or report.guild_id != context.guild.id:
        return {"error": "That report is unavailable in this conversation."}
    for code in dict.fromkeys(row.clan_code for row in report.requests):
        if not await _can_see_destination(context, DESTINATIONS[code][0]):
            return {"error": "That report is unavailable in this conversation."}
    return report.page(
        offset=arguments.get("offset", 0), limit=arguments.get("limit", 25),
        clan_code=arguments.get("clan_code"), member_id=arguments.get("member_id"),
    )
