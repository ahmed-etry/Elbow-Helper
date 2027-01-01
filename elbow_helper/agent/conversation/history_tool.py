"""Permission-checked retrieval from the current conversation's retained turns."""

from __future__ import annotations

import json
from typing import Any, Mapping

from elbow_helper.infrastructure.ai import AgentToolDefinition

from ..engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import accessible_message_channel, require_evidence_access, has_lookup_access
from elbow_helper.agent.discord_actions.gif_library import describe_sent_gifs
from .own_output import action_outcome
from .context import retained_knowledge_sources, model_evidence
from .state import ConversationTurn
from elbow_helper.agent.engine.models import AgentRequestContext, RegisteredAgentTool


HISTORY_EXCERPT_CHARACTERS = 2_000
HISTORY_ENTRY_JSON_CHARACTERS = 5_000


def history_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(
        AgentToolDefinition(
            name="read_conversation_history",
            description=(
                "Read earlier conversation chunks; select relevant turns by meaning."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "request_message_id": {"type": "integer", "minimum": 1},
                    "offset": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                    "content_offset": {"type": "integer", "minimum": 0},
                },
                "additionalProperties": False,
            },
            usage_note=(
                "Retrieve missing or truncated instructions and decisions; ask if unavailable."
            ),
        ),
        read_conversation_history,
        contract=CapabilityContract(entity_fields=(("request_message_id", "discord_message"),)),
            ),)


def _document(turn: ConversationTurn) -> str:
    record = turn.record
    try:
        data = json.loads(turn.text)
    except ValueError:
        data = {}
    if record is None:
        if (action := action_outcome(data)) is not None:
            return json.dumps(action, ensure_ascii=False)
        if isinstance(data, dict) and isinstance(data.get("answer"), str):
            return json.dumps({**data, "answer": describe_sent_gifs(data["answer"])}, ensure_ascii=False)
        return turn.text
    # Undelivered generated text is not conversation evidence.
    document = json.dumps({
        "question": record.question,
        **({"reply_to": data["reply_to"]} if isinstance(data, dict) and data.get("reply_to") else {}),
        "answer": describe_sent_gifs(record.delivered_answer),
        **({"reactions_added": list(record.reactions)} if record.reactions else {}),
        **({"files_sent": [{"filename": name, "google_sheet": sheet} for name, sheet in record.files_sent]}
           if record.files_sent else {}),
        "delivery_complete": record.delivery_complete,
        "delivery_unknown": record.delivery_unknown,
        "local_context": record.local_context,
        "lookup_results": [model_evidence(encoded) for encoded in record.evidence],
        "report_ids": record.report_ids,
        "reply_ids": record.reply_ids,
    }, ensure_ascii=False)
    return document


def _excerpt(turn: ConversationTurn, document: str, start: int) -> dict[str, Any]:
    record = turn.record
    end = min(len(document), start + HISTORY_EXCERPT_CHARACTERS)
    result = {
        "request_message_id": record.request_message_id if record else None,
        "member_id": record.member_id if record else None,
        "created_at": record.created_at if record else None,
        "retention_limited": turn.retention_limited or record is None,
        "content_offset": start,
        "content": document[start:end],
        "next_content_offset": end if end < len(document) else None,
    }
    # Escapes can expand the serialized result. Keep each envelope intact.
    while len(json.dumps(result, ensure_ascii=False)) > HISTORY_ENTRY_JSON_CHARACTERS:
        end = start + (end - start) // 2
        result["content"] = document[start:end]
        result["next_content_offset"] = end if end < len(document) else None
    return result


async def read_conversation_history(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if "query" in arguments:
        return {"error": "Read conversation chunks without a query; select relevant turns by meaning."}
    request_id = arguments.get("request_message_id")
    offset = arguments.get("offset", 0)
    limit = arguments.get("limit", 3)
    access: dict[int, bool] = {}
    matches: list[tuple[ConversationTurn, str]] = []
    # The request receives an immutable turn tuple for this conversation only.
    for turn in reversed(context.history):
        if not has_lookup_access(context, turn.required_access):
            continue
        if request_id is not None and (
            turn.record is None or turn.record.request_message_id != request_id
        ):
            continue
        for channel_id in turn.source_channels:
            if channel_id not in access:
                access[channel_id] = await accessible_message_channel(context, channel_id) is not None
        if not all(access[channel_id] for channel_id in turn.source_channels):
            continue
        document = _document(turn)
        matches.append((turn, document))
    results = []
    for turn, document in matches[offset:offset + limit]:
        start = min(arguments.get("content_offset", 0), len(document))
        results.append(_excerpt(turn, document, start))
        context.state.source_channels.update(turn.source_channels)
        context.state.required_access.update(turn.required_access)
        context.state.knowledge_sources.update(retained_knowledge_sources(turn))
    await require_evidence_access(context)
    return {
        "results": results,
        "matching_retained_turns": len(matches),
        "next_offset": offset + limit if offset + limit < len(matches) else None,
        "history_may_be_incomplete": True,
    }
