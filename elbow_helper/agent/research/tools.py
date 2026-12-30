"""Conversation-scoped, durable Discord research-job tools."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any, Mapping
from uuid import uuid4

from elbow_helper.infrastructure.ai import AgentToolDefinition

from ..engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import AgentAccessLost
from elbow_helper.agent.safety.access import accessible_message_channel, hidden_matches, message_channel_unavailable
from elbow_helper.agent.safety.access import require_evidence_access
from ..reports.base import ArtifactCapacityError, retain_report
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from .execution import advance_discord_research_job
from .report import DiscordResearchReport
from .dates import message_time, search_date
from .history import (
    HISTORY_PAGE_LIMIT, SEARCH_RESULT_LIMIT, forum_history_refusal,
)
from .batches import research_batch_tools
from ..plan.input_rules import RULES

SEARCH_RULES = [{"needs": ["query", "author_id", "after", "before"],
                 "error": "Supply search words, an author, or a date range."}]


TOOL_CONTRACTS = {
    "start_discord_research_job": CapabilityContract(
        entity_fields=(("channel_id", "discord_channel"), ("author_id", "discord_member")),
        source_scope="channel_messages",
        channel_fields=("channel_id",),
        result_channel_fields=("source_channel_id",),
        result_sources_within_query=True,
    ),
    "start_discord_history_job": CapabilityContract(
        entity_fields=(("channel_id", "discord_channel"), ("author_id", "discord_member")),
        source_scope="channel_messages",
        channel_fields=("channel_id",),
        result_channel_fields=("source_channel_id",),
        result_sources_within_query=True,
    ),
    "continue_discord_research_job": CapabilityContract(
        entity_fields=(("job_id", "discord_research_job"),),
        source_scope="retained_channel_evidence",
        result_channel_lists=(("new_messages", "channel_id"),),
        result_channel_fields=("source_channel_id",),
        retained_fields=("job_id",),
    ),
    "read_discord_research_job": CapabilityContract(
        entity_fields=(("job_id", "discord_research_job"),),
        source_scope="retained_channel_evidence",
        result_channel_lists=(("messages", "channel_id"),),
        result_channel_fields=("source_channel_id",),
        retained_fields=("job_id",),
    ),
    "retain_discord_research_report": CapabilityContract(
        entity_fields=(("job_id", "discord_research_job"),),
        source_scope="retained_channel_evidence",
        result_channel_lists=(("messages", "channel_id"),),
        result_channel_fields=("source_channel_id",),
        retained_fields=("job_id",),
    ),
    "read_discord_research_report": CapabilityContract(
        entity_fields=(("report_id", "discord_research_report"),),
        source_scope="retained_channel_evidence",
        result_channel_lists=(("messages", "channel_id"),),
        result_channel_fields=("source_channel_id",),
        retained_fields=("report_id",),
    ),
    "cancel_discord_research_job": CapabilityContract(
        entity_fields=(("job_id", "discord_research_job"),),
        source_scope="conversation_control",
        retained_fields=("job_id",),
    ),
}


def research_tools() -> tuple[RegisteredAgentTool, ...]:
    definitions = (
        (
            "start_discord_research_job",
            "Queue a bounded Discord search job in one channel.",
            {
                "channel_id": {"type": "integer", "minimum": 1},
                "query": {"type": "string", "maxLength": 1024},
                "author_id": {"type": "integer", "minimum": 1},
                "after": {"type": "string", "maxLength": 40},
                "before": {"type": "string", "maxLength": 40},
                "page_size": {
                    "type": "integer", "minimum": 1,
                    "maximum": SEARCH_RESULT_LIMIT,
                },
            },
            ("channel_id",),
            start_discord_research_job,
        ),
        (
            "start_discord_history_job",
            "Queue a bounded channel history job over an explicit period.",
            {
                "channel_id": {"type": "integer", "minimum": 1},
                "after": {"type": "string", "maxLength": 40},
                "before": {"type": "string", "maxLength": 40},
                "author_id": {"type": "integer", "minimum": 1},
                "page_size": {
                    "type": "integer", "minimum": 1,
                    "maximum": HISTORY_PAGE_LIMIT,
                },
            },
            ("channel_id", "after"),
            start_discord_history_job,
        ),
        (
            "continue_discord_research_job",
            "Read the next authorized page of a saved Discord research job.",
            {
                "job_id": {"type": "string", "maxLength": 32},
                "expected_version": {"type": "integer", "minimum": 0},
            },
            ("job_id",),
            continue_discord_research_job,
        ),
        (
            "read_discord_research_job",
            "Read a research job status or saved evidence page.",
            {
                "job_id": {"type": "string", "maxLength": 32},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            ("job_id",),
            read_discord_research_job,
        ),
        (
            "retain_discord_research_report",
            "Retain a terminal research job as an evidence report.",
            {"job_id": {"type": "string", "maxLength": 32}},
            ("job_id",),
            retain_discord_research_report,
        ),
        (
            "read_discord_research_report",
            "Read a page of the retained discord research report.",
            {
                "report_id": {"type": "string", "maxLength": 32},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25},
            },
            ("report_id",),
            read_discord_research_report,
        ),
        (
            "cancel_discord_research_job",
            "Cancel this asker's conversation research job.",
            {"job_id": {"type": "string", "maxLength": 32}},
            ("job_id",),
            cancel_discord_research_job,
        ),
    )
    return tuple(
        RegisteredAgentTool(
            AgentToolDefinition(
                name=name,
                description=description,
                usage_note=(
                    "Read whole history chunks and select relevant messages by meaning."
                    if name == "start_discord_history_job" else ""
                ),
                parameters={
                    "type": "object", "properties": properties,
                    "required": list(required), "additionalProperties": False,
                    **({RULES: SEARCH_RULES} if name == "start_discord_research_job" else {}),
                },
            ),
            handler,
            AgentCapabilityEffect.STATE if name in {
                "start_discord_research_job", "start_discord_history_job",
                "continue_discord_research_job", "retain_discord_research_report",
                "cancel_discord_research_job",
            } else AgentCapabilityEffect.READ,
            contract=TOOL_CONTRACTS[name],
        )
        for name, description, properties, required, handler in definitions
    ) + research_batch_tools()


async def start_discord_research_job(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if context.research_jobs is None or context.conversation_root_id is None:
        return {"error": "Durable research jobs are not available."}
    channel_id = arguments.get("channel_id")
    if type(channel_id) is not int or channel_id <= 0:
        return {"error": "A valid channel ID is required."}
    source = await accessible_message_channel(context, channel_id)
    if source is None:
        return {"error": "That conversation is not available here."}
    query = str(arguments.get("query") or "").strip()
    author_id = arguments.get("author_id")
    if author_id is not None and (type(author_id) is not int or author_id <= 0):
        return {"error": "A valid author ID is required."}
    if not query and not any(arguments.get(key) for key in ("author_id", "after", "before")):
        return {"error": "Supply search words, an author, or a date range.", "cause": "invalid_arguments"}
    try:
        after = search_date(arguments.get("after"))
        before = search_date(arguments.get("before"))
        if before is None:
            before = message_time(context)
        if after is not None and after >= before:
            raise ValueError("Invalid research period")
    except ValueError:
        return {"error": "Use a valid search period whose start is before its end.",
                "cause": "invalid_arguments"}
    page_size = arguments.get("page_size", 10)
    if (
        type(page_size) is not int
        or not 1 <= page_size <= SEARCH_RESULT_LIMIT
    ):
        return {
            "error": f"Use a page size from 1 to {SEARCH_RESULT_LIMIT}."
        }
    job = await asyncio.to_thread(
        context.research_jobs.create,
        guild_id=context.guild.id,
        conversation_root_id=context.conversation_root_id,
        requester_id=context.member.id,
        source_channel_id=channel_id,
        query=query,
        author_id=author_id,
        after=after.isoformat() if after is not None else None,
        before=before.isoformat(),
        page_size=page_size,
    )
    try:
        if await accessible_message_channel(context, channel_id) is None:
            raise AgentAccessLost("Research source access changed")
        context.state.source_channels.add(channel_id)

        await require_evidence_access(context)
    except AgentAccessLost:
        await asyncio.to_thread(
            context.research_jobs.cancel,
            job.job_id,
            guild_id=context.guild.id,
            conversation_root_id=context.conversation_root_id,
            requester_id=context.member.id,
        )
        raise
    return job.manifest()


async def start_discord_history_job(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if context.research_jobs is None or context.conversation_root_id is None:
        return {"error": "Durable research jobs are not available."}
    channel_id = arguments.get("channel_id")
    author_id = arguments.get("author_id")
    if "text_filter" in arguments:
        return {"error": "Read conversation chunks without a text filter; select relevant messages by meaning."}
    if type(channel_id) is not int or channel_id <= 0:
        return {"error": "A valid channel ID is required."}
    if author_id is not None and (type(author_id) is not int or author_id <= 0):
        return {"error": "A valid author ID is required."}
    source = await accessible_message_channel(context, channel_id)
    if source is None:
        return {"error": "That conversation is not available here."}
    if refusal := forum_history_refusal(source):
        return refusal
    try:
        after = search_date(arguments.get("after"))
        before = search_date(arguments.get("before")) or message_time(context)
        if after is None or after >= before:
            raise ValueError("Invalid research period")
    except ValueError:
        return {"error": "Use a valid history period whose start is before its end."}
    page_size = arguments.get("page_size", 25)
    if (
        type(page_size) is not int
        or not 1 <= page_size <= HISTORY_PAGE_LIMIT
    ):
        return {
            "error": f"Use a page size from 1 to {HISTORY_PAGE_LIMIT}."
        }
    job = await asyncio.to_thread(
        context.research_jobs.create,
        guild_id=context.guild.id,
        conversation_root_id=context.conversation_root_id,
        requester_id=context.member.id,
        source_channel_id=channel_id,
        query="",
        author_id=author_id,
        after=after.isoformat(),
        before=before.isoformat(),
        page_size=page_size,
        kind="history",
    )
    try:
        if await accessible_message_channel(context, channel_id) is None:
            raise AgentAccessLost("Research source access changed")
        context.state.source_channels.add(channel_id)

        await require_evidence_access(context)
    except AgentAccessLost:
        await asyncio.to_thread(
            context.research_jobs.cancel,
            job.job_id,
            guild_id=context.guild.id,
            conversation_root_id=context.conversation_root_id,
            requester_id=context.member.id,
        )
        raise
    return job.manifest()


async def continue_discord_research_job(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    return await advance_discord_research_job(
        context, arguments["job_id"], lease_owner=uuid4().hex,
        expected_version=arguments.get("expected_version"),
    )


async def _readable_job(context, job):
    """Saved messages may come from threads; keep the ones that can still be shown here."""
    readable, left_out = set(), []
    for channel_id in {message["channel_id"] for message in job.messages}:
        if await accessible_message_channel(context, channel_id) is None:
            left_out.append(channel_id)
        else:
            readable.add(channel_id)
    context.state.source_channels.update(readable)
    messages = tuple(message for message in job.messages if message["channel_id"] in readable)
    return replace(job, messages=messages), left_out


async def read_discord_research_job(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    repository = context.research_jobs
    root_id = context.conversation_root_id
    if repository is None or root_id is None:
        return {"error": "Durable research jobs are not available."}
    scope = await asyncio.to_thread(
        repository.scope, arguments["job_id"], guild_id=context.guild.id,
        conversation_root_id=root_id,
    )
    if scope is None:
        return {"error": "That research job is not available in this conversation."}
    if await accessible_message_channel(context, scope.source_channel_id) is None:
        return message_channel_unavailable(context, scope.source_channel_id)
    context.state.source_channels.add(scope.source_channel_id)
    await require_evidence_access(context)
    job = await asyncio.to_thread(
        repository.peek, scope.job_id, guild_id=context.guild.id,
        conversation_root_id=root_id, touch=True,
    )
    if job is None:
        return {"error": "That research job has expired."}
    job, left_out = await _readable_job(context, job)
    offset = min(len(job.messages), max(0, int(arguments.get("offset", 0))))
    limit = min(25, max(1, int(arguments.get("limit", 25))))
    result = job.manifest()
    result.update({
        "matched_count": len(job.messages),
        "messages": list(job.messages[offset:offset + limit]),
        "next_offset": offset + limit if offset + limit < len(job.messages) else None,
        **hidden_matches(context, left_out),
    })
    await require_evidence_access(context)
    return result


async def retain_discord_research_report(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    repository = context.research_jobs
    root_id = context.conversation_root_id
    if repository is None or root_id is None:
        return {"error": "Durable research jobs are not available."}
    scope = await asyncio.to_thread(
        repository.scope, arguments["job_id"], guild_id=context.guild.id,
        conversation_root_id=root_id,
    )
    if scope is None:
        return {"error": "That research job is not available in this conversation."}
    if await accessible_message_channel(context, scope.source_channel_id) is None:
        return message_channel_unavailable(context, scope.source_channel_id)
    context.state.source_channels.add(scope.source_channel_id)
    await require_evidence_access(context)
    job = await asyncio.to_thread(
        repository.peek, scope.job_id, guild_id=context.guild.id,
        conversation_root_id=root_id,
    )
    if job is None:
        return {"error": "That research job has expired."}
    if job.status not in {"completed", "partial"} or job.continuable:
        return {
            "error": (
                "Finish the research job before retaining it as evidence. "
                "A bounded terminal partial result is allowed."
            )
        }
    job, left_out = await _readable_job(context, job)
    try:
        report = DiscordResearchReport.from_job(uuid4().hex, job)
        retain_report(context.state.reports, report)
    except ArtifactCapacityError:
        return {
            "error": (
                "The complete research report is too large to retain in this "
                "conversation."
            )
        }
    await require_evidence_access(context)
    return {**report.page(), **hidden_matches(context, left_out)}


async def read_discord_research_report(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if not isinstance(report, DiscordResearchReport) or report.guild_id != context.guild.id:
        return {
            "error": (
                "That Discord research report is not available in this conversation."
            )
        }
    result = report.page(
        offset=arguments.get("offset", 0), limit=arguments.get("limit", 25),
    )
    await require_evidence_access(context)
    return result


async def cancel_discord_research_job(
    context: AgentRequestContext,
    arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    repository = context.research_jobs
    root_id = context.conversation_root_id
    if repository is None or root_id is None:
        return {"error": "Durable research jobs are not available."}
    try:
        job = await asyncio.to_thread(
            repository.cancel, arguments["job_id"], guild_id=context.guild.id,
            conversation_root_id=root_id, requester_id=context.member.id,
        )
    except PermissionError:
        return {"error": "Only the member who started that research job can cancel it.", "cause": "access_denied"}
    if job is None:
        return {"error": "That research job is not available in this conversation."}
    return job.manifest()


__all__ = ["research_tools"]
