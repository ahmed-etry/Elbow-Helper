"""Tool adapter that turns queried or supplied rows into one graph image."""

from __future__ import annotations

import asyncio
import math
from typing import Any, Mapping

import discord

from elbow_helper.agent.conversation.wording import CHART_FILENAME_SUFFIX
from elbow_helper.agent.engine.models import (
    AgentAttachment, AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool,
)
from elbow_helper.agent.reads.sql.query import query_context
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.features.cwl.artwork import ArtAssets
from elbow_helper.infrastructure.ai import AgentToolDefinition

from ..engine.capability_contract import CapabilityContract
from .charts import DRAWINGS, SERIES, Chart, Measure, Span, day, draw_chart, moment
from .spreadsheets import AgentSpreadsheet, valid_text


# The most labels and measures that stay readable at Discord's size.
LIMITS = {
    "line": (400, 6), "bar": (25, 4), "stacked_bar": (25, 6), "donut": (100, 1), "heatmap": (30, 31),
    "leaderboard": (25, 4), "comparison": (4, 12), "timeline": (20, 1),
}
TEXT_KINDS = {"leaderboard", "comparison"}
MAX_ROWS = 2_400
MAX_CHARTS = 4
RETURNED_ROWS = 40


def chart_tools() -> tuple[RegisteredAgentTool, ...]:
    name = {"type": "string", "minLength": 1, "maxLength": 100}
    measure = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "field": name,
            "name": {"type": "string", "minLength": 1, "maxLength": 40},
            "unit": {"type": "string", "maxLength": 12, "description": "Shown after the number, such as %."},
            "better": {"type": "string", "enum": ["higher", "lower"],
                       "description": "For comparison: marks the best value in each row."},
        },
        "required": ["field", "name"],
    }
    return (RegisteredAgentTool(
        AgentToolDefinition(
            name="prepare_chart",
            description="Draw one graph or picture table and send it with your reply.",
            parameters={
                "type": "object", "additionalProperties": False,
                "properties": {
                    "kind": {"type": "string", "enum": list(DRAWINGS)},
                    "title": {"type": "string", "minLength": 1, "maxLength": 60,
                              "description": "A few words, without the period."},
                    "note": {"type": "string", "minLength": 1, "maxLength": 90,
                             "description": "The period and what is counted, in a few plain words."},
                    "sql": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "params": {"type": "object", "additionalProperties": True},
                    "rows": {"type": "array", "minItems": 1, "maxItems": 200,
                             "items": {"type": "object", "additionalProperties": True}},
                    "label": {**name, "description": "Field naming each row, or the date along a line."},
                    "values": {"type": "array", "minItems": 1, "maxItems": 31, "items": measure},
                    "split_by": {**name, "description": "Field that splits one value into series, heatmap columns "
                                                        "or timeline colours."},
                    "start": {**name, "description": "Timeline only: start date field."},
                    "end": {**name, "description": "Timeline only: end date field; empty means still going."},
                    "highlight": {"type": "array", "maxItems": 5, "items": name,
                                  "description": "Labels or series to pick out."},
                    "target": {
                        "type": "object", "additionalProperties": False,
                        "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 40},
                                       "value": {"type": "number"}},
                        "required": ["name", "value"],
                        "description": "A goal or average drawn across a line or bar graph.",
                    },
                },
                "required": ["kind", "title", "label"],
            },
            usage_note=(
                "Use it when asked, and unasked for a ranking, trend, spread or comparison with more than a few "
                "numbers. A fact, a yes or no, or a few numbers read faster as text.\n"
                "Give sql, or rows copied exactly from another lookup. Months are YYYY-MM and dates ISO. "
                "Leave a period without data NULL, never 0. Rows keep their order, except dates.\n"
                "line: change over time. bar: amounts by name or period. stacked_bar: parts of each amount. "
                "donut: shares of one whole. heatmap: names by days or categories, with split_by. "
                "leaderboard: ranked names with up to 4 values. comparison: one row for each of 2 to 4 members, "
                "clans or seasons. timeline: periods or events with start, and no values.\n"
                "The picture replaces the list: the member reads the numbers there. When it answers the request by "
                "itself, leave your reply empty and it goes alone. When they asked why, what it means or what to do, "
                "or the data has a gap or surprise they would miss, write one to three sentences of what the "
                "picture can't say."
            ),
        ),
        prepare_chart,
        AgentCapabilityEffect.ARTIFACT,
        contract=CapabilityContract(entity_fields=(), source_scope="request_context"),
    ),)


async def prepare_chart(context: AgentRequestContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if ("sql" in arguments) == ("rows" in arguments):
        return {"error": "Give either sql or rows."}
    if "sql" in arguments:
        result = await query_context(context, arguments["sql"], arguments.get("params"), max_rows=None)
        if "error" in result:
            return result
        if len(result["rows"]) > MAX_ROWS:
            return {"error": f"The query returned over {MAX_ROWS} rows. Group or filter it."}
        rows = result["rows"]
    else:
        rows = arguments["rows"]
    try:
        chart = read_chart(arguments, rows)
    except ValueError as error:
        return {"error": str(error)}

    root = context.bot.paths.data_root
    art = root / "appearance" / "cwl"
    try:
        emoji_images = await ArtAssets(art, root / "cache" / "cwl", context.bot.http.get_from_cdn).emoji_for(
            chart.texts())
        data = await asyncio.to_thread(draw_chart, art, chart, emoji_images)
    except (OSError, discord.HTTPException):
        return {"error": "The graph's fonts or emoji could not be loaded."}
    await require_evidence_access(context)
    return _store(context, chart, data)


def read_chart(arguments: Mapping[str, Any], rows: list[Mapping[str, Any]]) -> Chart:
    """Check the rows against the chosen kind and arrange them for drawing."""
    kind, label = arguments["kind"], arguments["label"]
    if not valid_text(arguments["title"], maximum=80):
        raise ValueError("The title is invalid.")
    if not rows:
        raise ValueError("There is no data to draw.")
    values = arguments.get("values", [])
    split = arguments.get("split_by")
    fields = [label, *(value["field"] for value in values),
              *(arguments[key] for key in ("split_by", "start", "end") if key in arguments)]
    missing = sorted({name for name in fields if not any(name in row for row in rows)})
    if missing:
        raise ValueError("No row has: " + ", ".join(missing) + ". Fields: " + ", ".join(rows[0]) + ".")
    shared = {"kind": kind, "title": arguments["title"], "note": arguments.get("note", ""),
              "highlight": frozenset()}
    if kind == "timeline":
        return _read_timeline(arguments, rows, shared)
    if "start" in arguments or "end" in arguments:
        raise ValueError("start and end belong to a timeline.")
    if not values:
        raise ValueError("Choose at least one value.")
    if "target" in arguments and kind not in ("line", "bar", "stacked_bar"):
        raise ValueError("A target belongs to a line or bar graph.")

    if split:
        if len(values) != 1 or kind in TEXT_KINDS or kind == "donut":
            raise ValueError("split_by needs one value on a line, bar, stacked_bar or heatmap.")
        names = list(dict.fromkeys(_name(row.get(split)) for row in rows))
        if all(moment(name) for name in names):
            names.sort(key=moment)
        measures = tuple(Measure(name, values[0].get("unit", "")) for name in names)
        table: dict[str, dict[str, Any]] = {}
        for row in rows:
            cells = table.setdefault(_name(row.get(label)), {})
            if _name(row.get(split)) in cells:
                raise ValueError(f"{_name(row.get(label))} has two values for {_name(row.get(split))}. Group the rows.")
            cells[_name(row.get(split))] = _amount(row.get(values[0]["field"]), False)
        labels = list(table)
        cells = [tuple(table[name].get(column) for column in names) for name in labels]
    else:
        measures = tuple(Measure(value["name"], value.get("unit", ""), value.get("better", "")) for value in values)
        labels = [_name(row.get(label)) for row in rows]
        cells = [tuple(_amount(row.get(value["field"]), kind in TEXT_KINDS) for value in values) for row in rows]
        if kind != "leaderboard" and len(set(labels)) != len(labels):
            raise ValueError(f"{label} repeats. Group the rows, or use split_by for several series.")

    times: list[Any] = []
    if kind in ("line", "bar", "stacked_bar") and all(moment(name) for name in labels):
        ordered = sorted(zip(map(moment, labels), labels, cells), key=lambda item: item[0])
        times, labels, cells = (list(column) for column in zip(*ordered))
    most_labels, most_measures = LIMITS[kind]
    if len(labels) > most_labels or len(measures) > most_measures:
        raise ValueError(f"A {kind} fits {most_labels} labels and {most_measures} values; this has {len(labels)} and "
                         f"{len(measures)}. Group or filter the data, or send a spreadsheet.")
    _check_kind(kind, labels, measures, cells)
    target = arguments.get("target")
    shared["highlight"] = _highlight(arguments, [*labels, *(measure.name for measure in measures)])
    return Chart(**shared, labels=tuple(labels), measures=measures, cells=tuple(cells), times=tuple(times),
                 target=(target["name"], float(target["value"])) if target else None)


def _highlight(arguments: Mapping[str, Any], names: list[str]) -> frozenset[str]:
    chosen = {_name(name).casefold() for name in arguments.get("highlight", ())}
    if missing := chosen - {name.casefold() for name in names}:
        raise ValueError("Not in the graph, so it can't be highlighted: " + ", ".join(sorted(missing)) + ".")
    found = frozenset(name for name in names if name.casefold() in chosen)
    return frozenset() if found == frozenset(names) else found


def _check_kind(kind, labels, measures, cells) -> None:
    for index, measure in enumerate(measures):
        if all(row[index] is None for row in cells):
            raise ValueError(f"{measure.name} has no data.")
    if kind == "line" and len(labels) < 2:
        raise ValueError("A line needs at least two points.")
    if kind == "comparison" and len(labels) < 2:
        raise ValueError("A comparison needs at least two rows.")
    if kind in ("line", "bar") and len({measure.unit for measure in measures}) > 1:
        raise ValueError("One graph shows one unit. Draw a graph for each unit, or use a comparison.")
    if kind in ("stacked_bar", "donut"):
        numbers = [cell for row in cells for cell in row if cell is not None]
        if min(numbers) < 0 or sum(numbers) <= 0:
            raise ValueError(f"A {kind} needs amounts above zero.")
    if kind == "donut" and any(row[0] is None for row in cells):
        raise ValueError("Every share needs an amount.")


def _read_timeline(arguments, rows, shared) -> Chart:
    if "start" not in arguments or "values" in arguments:
        raise ValueError("A timeline needs start and no values.")
    lanes: dict[str, list[Span]] = {}
    for row in rows:
        start, end = row.get(arguments["start"]), row.get(arguments.get("end"))
        first, last = moment(start), moment(end)
        if first is None or end not in (None, "") and (last is None or last < first):
            raise ValueError("Timeline dates must be ISO dates with each end after its start.")
        group = _name(row.get(arguments["split_by"])) if "split_by" in arguments else ""
        lanes.setdefault(_name(row.get(arguments["label"])), []).append(Span(first, last, group))
    if len(lanes) > LIMITS["timeline"][0]:
        raise ValueError(f"A timeline fits {LIMITS['timeline'][0]} labels; this has {len(lanes)}.")
    if len({span.group for row in lanes.values() for span in row}) > len(SERIES):
        raise ValueError(f"A timeline fits {len(SERIES)} colours.")
    return Chart(**shared, labels=tuple(lanes), measures=(), cells=(), lasting="end" in arguments,
                 spans=tuple(tuple(sorted(row, key=lambda span: span.start)) for row in lanes.values()))


def _name(value: Any) -> str:
    text = " ".join(str("Unknown" if value is None or value == "" else value).split())
    if not valid_text(text, maximum=60):
        # Clash names may carry invisible formatting characters.
        text = "".join(character for character in text if character.isprintable() or character == "\u200d")
    if not text or len(text) > 60:
        raise ValueError("Labels must be 1 to 60 characters.")
    return text


def _amount(value: Any, words: bool) -> Any:
    if value is None or value == "":
        return None
    if type(value) in (int, float):
        if not math.isfinite(value):
            raise ValueError("Values must be finite numbers.")
        return value
    if words:
        return day(time, year=True) if (time := moment(value)) and len(value) > 7 else _name(value)
    raise ValueError(f"{value!r} is not a number.")


def _store(context: AgentRequestContext, chart: Chart, data: bytes) -> Mapping[str, Any]:
    attachments = context.state.attachments
    filename = AgentSpreadsheet(chart.title, ()).filename.removesuffix(".xlsx") + CHART_FILENAME_SUFFIX
    previous = [item for item in attachments if item.filename == filename]
    if len(attachments) - len(previous) >= MAX_CHARTS:
        return {"error": "Four files are already prepared for this reply."}
    if len(data) > context.guild.filesize_limit:
        return {"error": "The graph exceeds this server's attachment size limit."}
    attachments[:] = [item for item in attachments if item not in previous]
    attachments.append(AgentAttachment(filename, data))
    return {"filename": filename, "attachment_prepared": True, "replaced_previous": bool(previous), **_drawn(chart)}


def _drawn(chart: Chart) -> dict[str, Any]:
    """The numbers in the picture, so the reply can describe them."""
    if chart.kind == "timeline":
        return {"drawn_rows": [[label, span.start.date().isoformat(), span.end and span.end.date().isoformat()]
                               for label, row in zip(chart.labels, chart.spans) for span in row][:RETURNED_ROWS]}
    if len(chart.labels) <= RETURNED_ROWS:
        return {"columns": ["label", *(measure.name for measure in chart.measures)],
                "drawn_rows": [[label, *row] for label, row in zip(chart.labels, chart.cells)]}
    summary = []
    for index, measure in enumerate(chart.measures):
        points = [(label, row[index]) for label, row in zip(chart.labels, chart.cells) if row[index] is not None]
        summary.append({
            "name": measure.name, "points": len(points), "first": points[0], "last": points[-1],
            "lowest": min(points, key=lambda point: point[1]), "highest": max(points, key=lambda point: point[1]),
            "average": round(sum(value for _, value in points) / len(points), 2),
        })
    return {"summary": summary}
