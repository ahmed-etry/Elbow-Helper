"""Read-only CWL performance and monthly room evidence."""

from dataclasses import asdict
from typing import Any, Mapping

from elbow_helper.configuration.channels import CLAN_CWL_INFO_CHANNELS
from elbow_helper.features.cwl.config import CWL_CLAN_CODES
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import accessible_message_channel, hidden_matches, require_evidence_access
from elbow_helper.agent.engine.models import AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.plan.input_rules import RULES
from elbow_helper.agent.reads.cwl import cwl_scoring_tools, read_cwl_performance, read_cwl_performance_report


# A season was read and history_limit silently dropped when both were given.
PERFORMANCE_RULES = [{"only_one": ["season", "history_limit"], "error": "Choose season or history_limit, not both."}]

USAGE_NOTES = {
    "read_cwl_performance": (
        "Season/clan filters precede scoring; account filtering retains season ranks. A single "
        "season has no multi-season score. Page via read_saved_report."
    ),
}


TOOL_CONTRACTS = {
    "read_cwl_performance": CapabilityContract(
        entity_fields=(("clan_code", "clan"), ("player_tag", "clash_account")),
    ),
    "read_cwl_performance_report": CapabilityContract(
        entity_fields=(
            ("report_id", "cwl_performance_report"),
            ("clan_code", "clan"), ("player_tag", "clash_account"),
        ),
        retained_fields=("report_id",),
    ),
    "read_cwl_threads": CapabilityContract(entity_fields=()),
}


def cwl_tools() -> tuple[RegisteredAgentTool, ...]:
    offset = {"type": "integer", "minimum": 0}
    limit = {"type": "integer", "minimum": 1, "maximum": 100}
    filters = {
        "season": {"type": "string", "maxLength": 20},
        "clan_code": {"type": "string", "enum": list(CWL_CLAN_CODES)},
        "player_tag": {"type": "string", "maxLength": 20},
        "offset": offset, "limit": limit,
    }
    definitions = (
        ("read_cwl_performance", "Read historical CWL performance using established ASS profiles.",
         {"history_limit": {"type": "integer", "minimum": 1, "maximum": 12}, **filters}, (), read_cwl_performance),
        ("read_cwl_performance_report", "Read a page of the retained cwl performance report.",
         {"report_id": {"type": "string", "maxLength": 32}, **filters}, ("report_id",), read_cwl_performance_report),
        ("read_cwl_threads", "List accessible monthly CWL discussion threads.",
         {}, (), read_cwl_threads),
    )
    return tuple(RegisteredAgentTool(AgentToolDefinition(
        name=name, description=description,
        parameters={"type": "object", "properties": properties,
                    "required": list(required), "additionalProperties": False,
                    **({RULES: PERFORMANCE_RULES} if name == "read_cwl_performance" else {})},
        usage_note=USAGE_NOTES.get(name, ""),
    ), handler,
        contract=TOOL_CONTRACTS[name],
    ) for name, description, properties, required, handler in definitions) + cwl_scoring_tools()


async def read_cwl_threads(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if context.cwl_queries is None:
        return {"error": "CWL discussion threads are not available."}
    registrations = context.cwl_queries.registered_threads()
    accessible = []
    for registration in registrations:
        if await accessible_message_channel(context, registration.thread_id) is None:
            continue
        accessible.append({
            **asdict(registration),
            "url": f"https://discord.com/channels/{context.guild.id}/{registration.thread_id}",
        })
        context.state.source_channels.add(registration.thread_id)
    cc_statuses = []
    workflow = context.bot.get_cog("CwlManagement")
    if workflow is not None:
        for clan_code, channel_id in CLAN_CWL_INFO_CHANNELS.items():
            entry = workflow.cwl_board_registry.get(clan_code, {})
            if not entry.get("preparation_war_tag"):
                continue
            if await accessible_message_channel(context, channel_id, relevant=False) is None:
                continue
            snapshot = await workflow.cc_status_snapshot(clan_code)
            if snapshot is None:
                continue
            cc_statuses.append({
                "clan_code": clan_code,
                **{key: snapshot[key] for key in ("season", "round", "status", "updated_by")},
            })
            context.state.source_channels.add(channel_id)
    await require_evidence_access(context)
    return {
        "threads": accessible,
        "accessible_count": len(accessible),
        "omitted_inaccessible_count": len(registrations) - len(accessible),
        **hidden_matches(context, (row.thread_id for row in registrations)),
        **({"cc_statuses": cc_statuses} if cc_statuses else {}),
    }
