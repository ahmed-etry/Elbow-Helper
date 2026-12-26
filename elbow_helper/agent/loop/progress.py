"""The line the model writes beside a lookup, shown to members while it runs."""

from dataclasses import replace
import json

from elbow_helper.agent.conversation.wording import is_lookup

PROGRESS_FIELD = "progress"
PROGRESS_SYSTEM = """Progress lines: a lookup's progress is the one line members see while it runs, like the thinking line in ChatGPT. Say the part of the question you are working out now, the way a clanmate would say it out loud: 4 to 9 words, starting with an -ing verb. Talk about players, clans, wars and seasons, and leave out data words such as linked, owner, record, query or list. Each line moves on from what the last result showed and says something no earlier line has said. Say only what is really happening, never a finding you have not confirmed. Calls made together share exactly the same line. Never include member names, IDs, private channels, table names or code."""
_PROGRESS_SCHEMA = {"type": "string", "description": "The progress line members see while this runs."}


def with_progress(tools, page_name):
    """Ask for a progress line on every lookup. It is listed for every asker, so the prompt cache is shared."""
    return [_with_field(tool) if tool.name == page_name or is_lookup(tool.name) else tool for tool in tools]


def _with_field(tool):
    parameters = tool.parameters
    return replace(tool, parameters={
        **parameters,
        "properties": {PROGRESS_FIELD: _PROGRESS_SCHEMA, **parameters.get("properties", {})},
        "required": [PROGRESS_FIELD, *parameters.get("required", ())],
    })


def take_progress(calls):
    """Split the lines from the calls, so a lookup only receives its own arguments."""
    lines, kept = {}, []
    for call in calls:
        try:
            arguments = json.loads(call.arguments)
        except (TypeError, ValueError):
            arguments = None
        if isinstance(arguments, dict) and PROGRESS_FIELD in arguments:
            lines[call.call_id] = arguments.pop(PROGRESS_FIELD)
            call = replace(call, arguments=json.dumps(arguments, ensure_ascii=False))
        kept.append(call)
    return tuple(kept), lines
