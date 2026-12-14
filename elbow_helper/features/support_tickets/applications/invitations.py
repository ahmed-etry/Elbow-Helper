"""Room-level summaries for unclaimed application work."""

from __future__ import annotations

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


def waiting_summaries(rows: list[dict]) -> dict[int, str | None]:
    return {
        room: waiting_summary(rows, room)
        for room in (TOWN_SQUARE_CHANNEL, CO_ROOM_CHANNEL, SENATE_CHANNEL)
    }
