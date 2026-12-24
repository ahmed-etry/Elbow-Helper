"""Room-level summaries for unclaimed application work."""

from __future__ import annotations

import re

from elbow_helper.configuration.channels import CO_ROOM_CHANNEL, SENATE_CHANNEL, TOWN_SQUARE_CHANNEL
from elbow_helper.data.events import load_state, save_state

from .access import DONE_STAGES
from .presentation import _notice
from .roles import CWL, LEADERSHIP, TRACKS


WORKFLOW = "application_invitations"


async def invitation_ids(events) -> dict[str, int]:
    state = await events.call(load_state, WORKFLOW)
    return (state or {}).get("rooms", {})


async def save_invitation_ids(events, rooms: dict[str, int]) -> None:
    def write(connection):
        save_state(connection, WORKFLOW, {"rooms": rooms})
    await events.call(write)


def waiting_summary(rows: list[dict], room: int) -> str | None:
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if row["stage"] in DONE_STAGES:
            continue
        spec = _notice(row)
        if spec is None or spec[0] != room:
            continue
        kind, stage = row["kind"], row["stage"]
        group = ("proposal" if stage == "proposal" else "appointment" if stage == "appointment"
                 else "candidacy" if stage == "candidate" else "approval" if stage == "requested" else kind)
        groups.setdefault(group, []).append(row)
    if not groups:
        return None
    names = {
        LEADERSHIP: "🛡️ Leadership applications", CWL: "🏅 CWL Helper applications",
        "proposal": "🛡️ Leadership proposals", "appointment": "🔑 Leadership appointments",
        "candidacy": "📋 Leadership candidacies", "approval": "✅ Internship approvals",
    }
    lines = []
    for group, items in groups.items():
        if group in TRACKS:
            kinds = list(dict.fromkeys(item["kind"] for item in items))
            label = "🎓 " + " · ".join(TRACKS[kind].label for kind in kinds)
        else:
            label = names[group]
        lines.append(f"{label} · {len(items)}" if len(items) > 1 else label)
    people = len({item["applicant"] for items in groups.values() for item in items})
    opening = "1 person is waiting for help" if people == 1 else f"{people} people are waiting for help"
    return opening + ".\n" + "\n".join(lines)


def invitation_text(rows: list[dict], room: int, waiting: str, mention_prefix: str = "",
                    taken: list[str] | None = None) -> str:
    """Explain who needs help in a temporary invitation."""
    if room == CO_ROOM_CHANNEL:
        return _co_room_invitation_text(rows, waiting, mention_prefix, taken or [])
    if room != TOWN_SQUARE_CHANNEL:
        return waiting

    counts: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["kind"] not in TRACKS or row["stage"] not in ("open", "intern"):
            continue
        spec = _notice(row)
        if spec is None or spec[0] != room:
            continue
        kind = row["kind"]
        group = counts.setdefault(kind, {"applications": 0, "interns": 0})
        group["applications" if row["stage"] == "open" else "interns"] += 1

    if not counts:
        return waiting

    helpers = {
        "recruiter": "Recruiters", "clan_mom": "Clan Moms", "general": "Generals",
        "coach": "Coaches", "examiner": "Examiners", "diplomat": "Diplomats",
        "oracle": "Oracles", "host": "Hosts", "orator": "Orators",
    }
    if len(counts) == 1:
        kind, group = next(iter(counts.items()))
        track = TRACKS[kind].label
        helper = helpers[kind]
        article = "an" if track[0].lower() in "aeiou" else "a"
        if group["applications"] == 1 and not group["interns"]:
            return f"**Someone applied for {article} {track} internship.** {helper} and leadership can help."
        if group["interns"] == 1 and not group["applications"]:
            return f"**{article.capitalize()} {track} intern needs someone to work with.** {helper} and leadership can help."

    lines = []
    for kind, group in counts.items():
        details = []
        if group["applications"]:
            count = group["applications"]
            details.append(f"{count} application" + ("s" if count != 1 else ""))
        if group["interns"]:
            count = group["interns"]
            details.append(f"{count} intern" + ("s" if count != 1 else "")
                           + (" needs" if count == 1 else " need") + " someone to work with")
        lines.append(f"**{TRACKS[kind].label}** · " + " · ".join(details)
                     + f". {helpers[kind]} and leadership can help.")
    return "\n".join(lines)


def _case_line(row: dict) -> str | None:
    """The co room line asking for help with one application."""
    kind, stage = row["kind"], row["stage"]
    spec = _notice(row)
    if spec is None or spec[0] != CO_ROOM_CHANNEL:
        return None
    if kind == LEADERSHIP and stage == "open":
        sentence = f"<@{row['applicant']}> applied to join leadership."
        guidance = "Who can follow up?"
    elif kind == CWL and stage == "open":
        sentence = f"<@{row['applicant']}> applied to become a CWL Helper."
        guidance = "Who can follow up?"
    elif kind == LEADERSHIP and stage == "candidate" and not row["handler"]:
        sentence = f"<@{row['applicant']}> is a leadership candidate who needs someone to follow up."
        guidance = "Who can take it?"
    elif kind in TRACKS and stage == "open" and row["reminded"] == 2:
        sentence = f"<@{row['applicant']}>’s {TRACKS[kind].label} internship application has been waiting for a week."
        guidance = "Who can take it?"
    elif kind in TRACKS and stage == "intern" and not row["handler"] and row["reminded"] == 2:
        track = TRACKS[kind].label
        article = "an" if track[0].lower() in "aeiou" else "a"
        sentence = f"<@{row['applicant']}> is {article} {track} intern who needs someone to work with."
        guidance = "Who can help?"
    elif kind in TRACKS and stage == "requested":
        sentence = f"<@{row['applicant']}> is ready for {TRACKS[kind].label} approval."
        guidance = "Check their feedback before deciding."
    else:
        return None
    return f"**{sentence}** {guidance}"


def split_tags(content: str) -> tuple[str, str]:
    """Separate a post's opening line of tags from its text."""
    first_line, separator, body = content.partition("\n")
    if separator and re.fullmatch(r"<@&?\d+>(?: <@&?\d+>)*", first_line):
        return first_line, body
    return "", content


def taken_lines(rows: list[dict], body: str) -> list[str]:
    """Cross out the lines of a co room post that someone has taken since it was written."""
    waiting = {line.split("**")[1] for row in rows if (line := _case_line(row))}
    handlers = {}
    for row in rows:
        if row["handler"] and row["stage"] in ("claimed", "candidate", "intern"):
            for stage in ("open", "candidate", "intern", "requested"):
                line = _case_line({**row, "stage": stage, "handler": 0, "reminded": 2})
                if line:
                    handlers[line] = row["handler"]
    lines = []
    for line in body.split("\n"):
        sentence = line.split("**")[1] if line.count("**") == 2 else None
        if sentence is None or sentence in waiting:
            continue
        if line.startswith("~~"):
            lines.append(line)
        elif line in handlers:
            lines.append(f"~~**{sentence}**~~ <@{handlers[line]}> is following up.")
    return lines


def _co_room_invitation_text(rows: list[dict], waiting: str, mention_prefix: str, taken: list[str]) -> str:
    cases = [line for row in rows if (line := _case_line(row))]
    if not cases:
        return waiting
    content = "\n".join([*cases, *taken])
    if len(mention_prefix) + len(content) + 1 > 2000:
        content = "\n".join(cases)
    return content if len(mention_prefix) + len(content) + 1 <= 2000 else waiting


def waiting_summaries(rows: list[dict]) -> dict[int, str | None]:
    return {
        room: waiting_summary(rows, room)
        for room in (TOWN_SQUARE_CHANNEL, CO_ROOM_CHANNEL, SENATE_CHANNEL)
    }
