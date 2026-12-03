"""Live Clash reads through the application-owned transport."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import re
import sqlite3
import time
from urllib.parse import urlencode

from elbow_helper.configuration.clans import CLANS
from elbow_helper.domain.armies import decode_army
from elbow_helper.domain.player_tags import normalize_player_tag, encode_clash_tag
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.engine import budgets
from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.engine.models import RegisteredAgentTool
from elbow_helper.agent.research.dates import search_date
from elbow_helper.agent.engine.validation import invalid_arguments
from elbow_helper.agent.plan.input_rules import RULES
from elbow_helper.agent.reads.battle_logs import select_battles
from elbow_helper.agent.reads.clash_cache import MAX_AGE_SECONDS
from elbow_helper.agent.reads.cache import LIVE_READ_SECONDS, read_scope
from elbow_helper.agent.reads.findings import FIELD_MEANINGS


ENDPOINTS = {
    "clan": "/clans/{tag}",
    "current_war": "/clans/{tag}/currentwar",
    "cwl_group": "/clans/{tag}/currentwar/leaguegroup",
    "cwl_war": "/clanwarleagues/wars/{tag}",
    "war_log": "/clans/{tag}/warlog",
    "capital_raids": "/clans/{tag}/capitalraidseasons",
    "player": "/players/{tag}",
    "battle_log": "/players/{tag}/battlelog",
}
CLAN_SEARCH = "clan_search"
PLAYER_TAG_CAP = 200
OTHER_TAG_CAP = 20
RAID_HISTORY_CAP = 10
OTHER_HISTORY_CAP = 50
PLAYER_FIELDS = (
    "tag name townHallLevel role trophies bestTrophies clan_status"
).split()
CLAN_FIELDS = (
    "tag name type description clanLevel clanPoints members warWins warLosses warTies "
    "warWinStreak isWarLogPublic requiredTownhallLevel requiredTrophies requiredBuilderBaseTrophies"
).split()
PLAYER_CLAN_FIELDS = ("tag", "name", "clanLevel")
LEAGUE_FIELDS = ("name",)
RANKED_LEAGUE_FIELDS = ("id", "name")
CLAN_MEMBER_FIELDS = tuple(
    "tag name townHallLevel role trophies".split()
)
CWL_GROUP_FIELDS = ("state", "season")
CWL_CLAN_FIELDS = ("tag", "name", "clanLevel")
CWL_MEMBER_FIELDS = ("tag", "name", "townHallLevel")
WAR_LOG_FIELDS = ("result", "endTime", "teamSize", "attacksPerMember")
WAR_SIDE_FIELDS = ("tag", "name", "stars", "destructionPercentage")
WAR_CLAN_FIELDS = (*WAR_SIDE_FIELDS, "attacks", "expEarned")
WAR_FIELDS = ("state", "teamSize", "attacksPerMember", "preparationStartTime", "startTime", "endTime")
WAR_MEMBER_FIELDS = ("tag", "name", "townhallLevel", "mapPosition")
BATTLE_LOG_FIELDS = (
    "battleType", "battleTimestamp", "attack", "opponentPlayerTag", "opponentName",
    "stars", "destructionPercentage", "battleTime",
)


def _fields(value, names):
    return {name: value[name] for name in names if name in value}


def select_fields(payload, fields):
    """Project API field paths through objects and lists without removing rows."""
    if isinstance(payload, dict) and "clan_status" in payload and any(
        path == "clan" or path.startswith("clan.") for path in fields
    ):
        fields = [*fields, "clan_status"]
    tree = {}
    for path in fields:
        node = tree
        for part in path.split("."):
            node = node.setdefault(part, {})
        node[""] = True

    def project(value, selection):
        if "" in selection:
            return value
        if isinstance(value, list):
            return [project(row, selection) for row in value]
        if isinstance(value, dict):
            return {key: project(value[key], child) for key, child in selection.items() if key in value}
        return value

    return project(payload, tree)


def omitted_fields(original, projected, path=""):
    """List removed field subtrees; * denotes the rows of a retained collection."""
    missing = set()
    if isinstance(original, dict) and isinstance(projected, dict):
        for key, value in original.items():
            child_path = f"{path}/{key}"
            if key not in projected:
                missing.add(child_path)
            else:
                missing.update(omitted_fields(value, projected[key], child_path))
    elif isinstance(original, list) and isinstance(projected, list):
        for row, kept in zip(original, projected):
            missing.update(omitted_fields(row, kept, f"{path}/*"))
    return sorted(missing)


def collection_counts(data, original, path=""):
    """Count retained collections against the uncut API response."""
    counts = {}
    if isinstance(data, list) and isinstance(original, list):
        counts[path] = {"returned_rows": len(data), "total_rows": len(original)}
        for index, (row, source) in enumerate(zip(data, original)):
            counts.update(collection_counts(row, source, f"{path}/{index}"))
    elif isinstance(data, dict) and isinstance(original, dict):
        for key, value in data.items():
            counts.update(collection_counts(value, original.get(key), f"{path}/{key}"))
    return counts


def summary(kind, payload):
    if kind in ("current_war", "cwl_war"):
        result = _fields(payload, WAR_FIELDS)
        for side in ("clan", "opponent"):
            if isinstance(payload.get(side), dict):
                result[side] = _fields(payload[side], (*WAR_CLAN_FIELDS, "clanLevel"))
                result[side]["members"] = [
                    _fields(row, WAR_MEMBER_FIELDS) for row in payload[side].get("members", [])
                ]
        return result
    if kind == "player":
        result = _fields(payload, PLAYER_FIELDS)
        for field, names in (("clan", PLAYER_CLAN_FIELDS), ("league", LEAGUE_FIELDS),
                             ("leagueTier", RANKED_LEAGUE_FIELDS)):
            if isinstance(payload.get(field), dict):
                result[field] = _fields(payload[field], names)
        return result
    if kind == "clan":
        result = _fields(payload, CLAN_FIELDS)
        for field in ("warLeague", "capitalLeague"):
            if isinstance(payload.get(field), dict):
                result[field] = _fields(payload[field], LEAGUE_FIELDS)
        if "memberList" in payload:
            result["memberList"] = [
                _fields(row, CLAN_MEMBER_FIELDS) for row in payload["memberList"]
            ]
        return result
    if kind == "cwl_group":
        result = _fields(payload, CWL_GROUP_FIELDS)
        result["clans"] = [
            {
                **_fields(clan, CWL_CLAN_FIELDS),
                "members": [
                    _fields(row, CWL_MEMBER_FIELDS)
                    for row in clan.get("members", [])
                ],
            }
            for clan in payload.get("clans", [])
        ]
        result["rounds"] = [_fields(row, ["warTags"]) for row in payload.get("rounds", [])]
        return result
    if kind == "war_log":
        return {"items": [
            {
                **_fields(row, WAR_LOG_FIELDS),
                **{
                    field: _fields(
                        row[field], WAR_CLAN_FIELDS if field == "clan" else WAR_SIDE_FIELDS,
                    )
                    for field in ("clan", "opponent") if field in row
                },
            }
            for row in payload.get("items", [])
        ]}
    if kind == "battle_log":
        return {"items": [_fields(row, BATTLE_LOG_FIELDS) for row in payload.get("items", [])]}
    return {"items": [
        {key: value for key, value in row.items() if key not in ("attackLog", "defenseLog")}
        for row in payload.get("items", [])
    ]}


async def _clash_response(context, client, cache, key, path, deadline, max_age, *, live=False):
    shared = getattr(context, "read_cache", None)
    fresh = getattr(context, "fresh_reads", False) or max_age == 0

    async def fetch():
        return await client.get(
            path, attempts=2,
            timeout_seconds=max(0.1, (deadline - time.monotonic() - 0.2) / 2),
            backoff_seconds=0.1, maximum_backoff_seconds=0.1, fresh=fresh,
        )

    if live or cache is None and shared is None:
        return await fetch(), datetime.now(timezone.utc).isoformat(), False
    if shared is not None:
        return await shared.get(
            ("clash", id(client), read_scope(context), *key), fetch, max_age=max_age, fresh=fresh,
        )
    return await cache.get(key, fetch, max_age=0 if fresh else min(max_age, MAX_AGE_SECONDS))


def _clash_deadline(context):
    deadline = time.monotonic() + budgets.TOOL_TIMEOUT_SECONDS - 1
    if context.deadline_monotonic is not None:
        deadline = min(deadline, context.deadline_monotonic - 1)
    return deadline


async def _search_clans(context, arguments, client, cache, max_age):
    name = arguments.get("name")
    if not isinstance(name, str) or not 3 <= len(name.strip()) <= 100:
        return invalid_arguments("Use a clan name of 3 to 100 characters.", "name")
    limit = arguments.get("limit", 10)
    if type(limit) is not int or not 1 <= limit <= OTHER_HISTORY_CAP:
        return invalid_arguments(f"Use a Clash history limit from 1 to {OTHER_HISTORY_CAP} for {CLAN_SEARCH}.", "limit")
    cursor = arguments.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 512):
        return invalid_arguments("Use the next cursor from the clan search.", "cursor")
    if client is None or not client.configured:
        return {"error": "The Clash API is not set up."}
    params = {"name": name.strip(), "limit": limit}
    if cursor is not None:
        params["after"] = cursor
    path = "/clans?" + urlencode(params)
    deadline = _clash_deadline(context)
    result = {"source": "clash_api", "kind": CLAN_SEARCH}
    try:
        response, observed_at, reused = await asyncio.wait_for(
            _clash_response(context, client, cache, (CLAN_SEARCH, path), path, deadline, max_age),
            timeout=max(0, deadline - time.monotonic()),
        )
    except TimeoutError:
        return {**result, "status": "timeout"}
    try:
        await require_evidence_access(context)
    except BaseException:
        if cache is not None:
            cache.clear()
        raise
    if not response.ok or not isinstance(response.payload, dict):
        status = ("timeout" if isinstance(response.error, TimeoutError) else
                  "maintenance" if response.status == 503 else "unavailable")
        return {**result, "status": status, "http_status": response.status}
    payload = response.payload
    if not isinstance(payload.get("items"), list):
        return {**result, "status": "unavailable", "http_status": response.status}
    next_cursor = payload.get("paging", {}).get("cursors", {}).get("after")
    return {**result, "status": "ok", "observed_at": observed_at, "reused": reused,
            "items": [{field: row.get(field) for field in ("tag", "name", "clanLevel", "members", "location")}
                      for row in payload["items"]],
            "next_cursor": next_cursor}


async def read_clash(context, arguments):
    cache = getattr(context, "clash_reads", None)
    try:
        await require_evidence_access(context)
    except BaseException:
        if cache is not None:
            cache.clear()
        raise
    client = getattr(context.bot, "clash_client", None)
    if cache is not None:
        cache.bind((id(client), *read_scope(context)))
    max_age = arguments.get("max_age_seconds", LIVE_READ_SECONDS)
    if type(max_age) is not int or not 0 <= max_age <= LIVE_READ_SECONDS:
        return invalid_arguments("Clash freshness must be between zero and nine hundred seconds.", "max_age_seconds")
    kind = arguments["kind"]
    if kind == CLAN_SEARCH:
        return await _search_clans(context, arguments, client, cache, max_age)
    tags = arguments.get("tags", ())
    member_scope = arguments.get("member_scope", "community")
    if member_scope not in ("community", "current"):
        return invalid_arguments("Choose community or current membership.", "member_scope")
    fields = arguments.get("fields")
    if fields is not None and (
        not isinstance(fields, list) or not 1 <= len(fields) <= 40
        or any(not isinstance(path, str) or len(path) > 160
               or re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*", path) is None
               for path in fields)
    ):
        return invalid_arguments("Select 1 to 40 dotted Clash field paths.", "fields")
    cap = PLAYER_TAG_CAP if kind == "player" else OTHER_TAG_CAP
    if kind not in ENDPOINTS:
        return invalid_arguments("Choose a supported Clash kind.", "kind")
    if not 1 <= len(tags) <= cap:
        return invalid_arguments(f"Select 1 to {cap} Clash tags for {kind}.", "tags")
    normalized = []
    for value in tags:
        clan = (
            CLANS.get(value.upper().removeprefix('#'))
            if isinstance(value, str) and kind not in ("player", "battle_log", "cwl_war") else None
        )
        tag = normalize_player_tag(clan.tag if clan else value)
        if tag is None and kind == "cwl_war" and value == "#0":
            tag = "#0"
        if tag is None:
            return invalid_arguments("Use valid Clash tags or family clan codes.", "tags")
        normalized.append(tag)
    record_only = kind in ('current_war', 'war_log', 'cwl_group')
    collected = {clan.tag for clan in CLANS.values()} if record_only else set()
    if kind == 'cwl_war':
        reads = getattr(context.bot, 'cwl_reads', None)
        if reads is not None:
            try:
                resolved = await reads.resolve(normalized)
            except (OSError, sqlite3.Error):
                resolved = None
            if resolved is not None:
                family_tags = {clan.tag for clan in CLANS.values()}
                collected = {tag for tag, wars in resolved['matches'].items()
                             if any(family_tags.intersection(war['clan_tags']) for war in wars)}
    if any(tag not in collected for tag in normalized) and (client is None or not client.configured):
        return {"error": "The Clash API is not set up."}
    limit = arguments.get("limit", 2 if kind == "capital_raids" else 10)
    limit_cap = RAID_HISTORY_CAP if kind == "capital_raids" else OTHER_HISTORY_CAP
    if type(limit) is not int or not 1 <= limit <= limit_cap:
        return invalid_arguments(f"Use a Clash history limit from 1 to {limit_cap} for {kind}.", "limit")
    order, offset = arguments.get("order", "newest_first"), arguments.get("offset", 0)
    try:
        after, before = search_date(arguments.get("after")), search_date(arguments.get("before"))
        if (order not in ("newest_first", "oldest_first") or type(offset) is not int or offset < 0
                or after is not None and before is not None and after >= before):
            raise ValueError("Invalid battle selection")
    except (ValueError, TypeError, AttributeError):
        return invalid_arguments("Use valid ISO dates, chronological order and offset for battle logs only.",
                                 "after", "before", "order", "offset")
    items = [{"tag": tag, "status": "unavailable"} for tag in normalized]
    semaphore = asyncio.Semaphore(8)
    deadline = _clash_deadline(context)

    async def read(index, tag):
        if tag in collected:
            items[index] = {'tag': tag, 'status': 'record_required',
                            'tools': (['read_clan_rosters', 'read_cwl_results'] if kind == 'cwl_group'
                                      else ['read_cwl_results', 'read_war_participation'] if kind == 'cwl_war'
                                      else ['read_current_war', 'read_war_participation']),
                            'instruction': ('Use the collected family CWL record for this clan.'
                                if kind in ('cwl_group', 'cwl_war')
                                else 'Use the collected family war record for this clan.')}
            return
        if tag == "#0":
            items[index] = {"tag": tag, "status": "not_found"}
            return
        async with semaphore:
            path = ENDPOINTS[kind].format(tag=encode_clash_tag(tag))
            if kind in ("war_log", "capital_raids"):
                path += "?limit=" + str(RAID_HISTORY_CAP if kind == "capital_raids" else OTHER_HISTORY_CAP)
            live_war = kind in ('current_war', 'cwl_war', 'battle_log')
            response, observed_at, reused = await _clash_response(
                context, client, cache, (kind, tag), path, deadline, max_age, live=live_war,
            )
            if response.ok and isinstance(response.payload, dict):
                if kind == 'cwl_war' and any(isinstance(response.payload.get(side), dict)
                        and response.payload[side].get('tag') in {clan.tag for clan in CLANS.values()}
                        for side in ('clan', 'opponent')):
                    items[index] = {'tag': tag, 'status': 'record_required',
                        'tools': ['read_cwl_results', 'read_war_participation'],
                        'instruction': 'Use the collected family CWL record for this clan.'}
                    return
                original = payload = (deepcopy(response.payload)
                    if live_war or cache is None and getattr(context, "read_cache", None) is None else response.payload)
                if kind == "player":
                    # Only successful profiles establish current clan membership.
                    payload = {**payload, "clan_status": "in_clan" if payload.get("clan") else "not_in_clan"}
                coverage = None
                if kind == "battle_log":
                    # The battle-log route has no verified server-side limit parameter.
                    payload, coverage = select_battles(
                        payload, limit=limit,
                        offset=offset, order=order, after=after, before=before,
                    )
                elif kind in ("war_log", "capital_raids"):
                    payload = {**payload, "items": payload.get("items", [])[:limit]}
                clan = next((clan for clan in CLANS.values() if clan.tag == tag), None)
                seasonal_members = (kind == "clan" and clan is not None
                                    and clan.cwl_only and member_scope != "current")
                if seasonal_members:
                    # Keep API meanings intact: never put CWL players into a
                    # current memberList, or offer parked accounts as evidence
                    # for a community member question, even with fields/full.
                    payload = {key: value for key, value in payload.items()
                               if key not in ("members", "memberList")}
                items[index] = {
                    "tag": tag, "status": "ok",
                    "observed_at": observed_at, "reused": reused,
                    "data": (
                        select_fields(payload, fields) if fields is not None else
                        payload if arguments.get("detail") == "full"
                        else summary(kind, payload)
                    ),
                }
                if kind == "battle_log":
                    for battle in items[index]["data"].get("items", []):
                        if "armyShareCode" in battle:
                            battle["armyShareCode"] = decode_army(battle["armyShareCode"])
                if seasonal_members:
                    items[index]["data"].pop("members", None)
                    items[index]["data"].pop("memberList", None)
                    items[index]["member_cohort"] = {
                        "clan_code": clan.code, "basis": "seasonal_cwl",
                        "status": "requires_season_roster", "excluded_fields": ["members", "memberList"],
                        "instruction": "Use this clan's assigned CWL roster, league-group members or stored CWL participants with an explicit season. Read their player profiles for cumulative stats. If unavailable, report that gap. member_scope=current is only for explicitly requested current in-game membership.",
                    }
                counts = collection_counts(items[index]["data"], payload)
                if "items" in original:
                    counts["/items"] = {"returned_rows": len(payload.get("items", [])),
                                        "total_rows": len(original["items"])}
                items[index]["row_counts"] = counts or {"/": {"returned_rows": 1, "total_rows": 1}}
                items[index]["truncated"] = any(
                    count["returned_rows"] < count["total_rows"] for count in counts.values()
                )
                if coverage is not None:
                    items[index]["coverage"] = coverage
            else:
                status = (
                    "timeout" if isinstance(getattr(response, 'error', None), TimeoutError)
                    else "not_found" if response.status == 404
                    else "maintenance" if response.status == 503
                    else "private" if response.status == 403
                    and kind in ("war_log", "current_war", "cwl_group") else "unavailable"
                )
                items[index] = {"tag": tag, "status": status}
                if response.status is not None:
                    items[index]["http_status"] = response.status

    tasks = [asyncio.create_task(read(index, tag)) for index, tag in enumerate(normalized)]
    try:
        _, pending = await asyncio.wait(tasks, timeout=max(0, deadline - time.monotonic()))
        for index, task in enumerate(tasks):
            if task in pending:
                items[index] = {'tag': normalized[index], 'status': 'timeout'}
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        for index, outcome in enumerate(outcomes):
            if isinstance(outcome, Exception):
                items[index] = {'tag': normalized[index], 'status': 'unavailable',
                                'error_type': type(outcome).__name__}
    try:
        await require_evidence_access(context)
    except BaseException:
        if cache is not None:
            cache.clear()
        raise
    truncated = any(item.get("truncated", False) for item in items)
    return {"source": "clash_api", "kind": kind, "items": items,
            "projection": "fields" if fields is not None else arguments.get("detail", "summary"),
            **({"fields": fields} if fields is not None else {}),
            "field_meanings": FIELD_MEANINGS.get(kind, {}),
            "observed_at": min((item["observed_at"] for item in items if "observed_at" in item),
                               default=datetime.now(timezone.utc).isoformat()),
            "truncated": truncated,
            "flags": {"status": "partial" if kind == "battle_log" or truncated or any(
                item["status"] != "ok" for item in items) else "complete", "truncated": truncated,
                "limits": ["rolling_history_only"] if kind == "battle_log" else []}}


def clash_tools():
    return (RegisteredAgentTool(
        AgentToolDefinition(
            "read_clash",
            "Read Clash clans/wars/profiles/logs; capital_raids: clan tags, dated weekends, member attacks/loot; clan_search: any clan by name.",
            {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": [*ENDPOINTS, CLAN_SEARCH]},
                    "name": {"type": "string", "minLength": 3, "maxLength": 100},
                    "cursor": {"type": "string", "minLength": 1, "maxLength": 512,
                               "description": "Pass next_cursor with the same clan search name."},
                    "tags": {
                        "type": "array", "minItems": 1, "maxItems": PLAYER_TAG_CAP,
                        "items": {"type": "string"},
                        "description": f"Select 1 to {PLAYER_TAG_CAP} tags for player; 1 to {OTHER_TAG_CAP} for other kinds.",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": OTHER_HISTORY_CAP,
                              "description": f"Use 1 to {RAID_HISTORY_CAP} for capital_raids; 1 to {OTHER_HISTORY_CAP} for other kinds."},
                    "detail": {"type": "string", "enum": ["summary", "full"], "default": "summary"},
                    "member_scope": {"type": "string", "enum": ["community", "current"],
                                     "default": "community",
                                     "description": "CWL-only clans require seasonal players. Use current only for explicitly requested current in-game membership."},
                    "fields": {"type": "array", "minItems": 1, "maxItems": 40,
                               "items": {"type": "string", "minLength": 1, "maxLength": 160,
                                         "pattern": r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*$"},
                               "description": "Replace defaults with API field paths, e.g. memberList.townHallLevel or heroes.level. Parent paths include all children; overrides detail."},
                    "order": {"type": "string", "enum": ["newest_first", "oldest_first"],
                              "default": "newest_first"},
                    "offset": {"type": "integer", "minimum": 0, "default": 0},
                    "after": {"type": "string", "maxLength": 40, "format": "date-time"},
                    "before": {"type": "string", "maxLength": 40, "format": "date-time"},
                    "max_age_seconds": {"type": "integer", "minimum": 0, "maximum": LIVE_READ_SECONDS,
                                        "default": LIVE_READ_SECONDS},
                },
                "required": ["kind"], "additionalProperties": False,
                RULES: [
                    {"when": {"kind": [CLAN_SEARCH]}, "needs_all": ["name"],
                     "error": "Use a clan name of 3 to 100 characters."},
                    {"when": {"kind": [CLAN_SEARCH]},
                     "forbids_sent": ["tags", "fields", "detail", "member_scope", "order", "offset", "after", "before"],
                     "error": "Use name, limit and cursor for clan search."},
                    {"when": {"kind": list(ENDPOINTS)}, "needs_all": ["tags"],
                     "error": "Use valid Clash tags or family clan codes."},
                    {"when": {"kind": list(ENDPOINTS)}, "forbids": ["name", "cursor"],
                     "error": "Use name and cursor with clan_search."},
                    {"when": {"kind": [kind for kind in ENDPOINTS
                                           if kind not in ("battle_log", "war_log", "capital_raids")]},
                     "forbids": ["offset", "after", "before"],
                     "error": "Use offset and dates for battle logs only."},
                    {"when": {"kind": ["war_log", "capital_raids"]},
                     "forbids_sent": ["offset", "after", "before"],
                     "error": "Use offset and dates for battle logs only."},
                    {"when": {"kind": ["war_log", "capital_raids"], "order": ["oldest_first"]},
                     "forbids": ["order"], "error": "These logs return newest first."},
                    {"when": {"kind": [kind for kind in ENDPOINTS
                                           if kind not in ("battle_log", "war_log", "capital_raids")]},
                     "forbids": ["order"], "error": "Use order for battle, war or capital raid logs only."},
                ],
            },
            usage_note="Use resolved tags, never placeholder values; full may summarize to fit; fields selects paths over detail. Ranked history: read_ranked_activity. War/CWL: external clans only. CWL-only clans need a CWL cohort first.",
        ),
        read_clash,
        contract=CapabilityContract(),
    ),)
