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


def invitation_text(rows: list[dict], room: int, waiting: str) -> str:
    """Explain who needs help in a temporary invitation."""
    if room == CO_ROOM_CHANNEL:
        return _co_room_invitation_text(rows, waiting)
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
            return f"**Someone applied for {article} {track} internship.**\n{helper} and leadership can help."
        if group["interns"] == 1 and not group["applications"]:
            return f"**{article.capitalize()} {track} intern needs someone to work with.**\n{helper} and leadership can help."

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
        lines.append(f"**{TRACKS[kind].label}** · " + " · ".join(details))
    helper_names = list(dict.fromkeys(helpers[kind] for kind in counts))
    if len(helper_names) == 1:
        helper_line = f"{helper_names[0]} and leadership can help."
    else:
        helper_line = f"{', '.join(helper_names)} and leadership can help."
    return "\n".join(lines) + "\n" + helper_line


def _co_room_invitation_text(rows: list[dict], waiting: str) -> str:
    groups: dict[str, dict[str, int]] = {}
    for row in rows:
        kind, stage = row["kind"], row["stage"]
        spec = _notice(row)
        if spec is None or spec[0] != CO_ROOM_CHANNEL:
            continue
        if kind == LEADERSHIP and stage == "open":
            status = "leadership_application"
        elif kind == CWL and stage == "open":
            status = "cwl_application"
        elif kind == LEADERSHIP and stage == "candidate" and not row["handler"]:
            status = "candidate"
        elif kind in TRACKS and stage == "open" and row["reminded"] == 2:
            status = "week_old_application"
        elif kind in TRACKS and stage == "intern" and not row["handler"] and row["reminded"] == 2:
            status = "intern_help"
        elif kind in TRACKS and stage == "requested":
            status = "approval"
        else:
            continue
        counts = groups.setdefault(status, {})
        counts[kind] = counts.get(kind, 0) + 1

    if not groups:
        return waiting

    lines = []
    for status, counts in groups.items():
        total = sum(counts.values())
        if status == "leadership_application":
            lines.append("**Someone applied to join leadership.** Who can talk it through with them?"
                         if total == 1 else f"**{total} people applied to join leadership.** Who can talk it through with them?")
        elif status == "cwl_application":
            lines.append("**Someone applied to become a CWL Helper.** Who can follow up?"
                         if total == 1 else f"**{total} people applied to become CWL Helpers.** Who can follow up?")
        elif status == "candidate":
            lines.append("**A leadership candidate needs someone to follow up.** Who can take it?"
                         if total == 1 else f"**{total} leadership candidates need follow-up.** Who can take them?")
        else:
            tracks = ", ".join(
                f"{TRACKS[kind].label} ({count})" if count > 1 else TRACKS[kind].label
                for kind, count in counts.items()
            )
            if status == "week_old_application":
                if total == 1:
                    kind = next(iter(counts))
                    track = TRACKS[kind].label
                    article = "An" if track[0].lower() in "aeiou" else "A"
                    lines.append(f"**{article} {track} internship application has been waiting for a week.** Who can take it?")
                else:
                    lines.append(f"**Internship applications waiting a week** · {tracks}\nWho can take them?")
            elif status == "intern_help":
                if total == 1:
                    kind = next(iter(counts))
                    track = TRACKS[kind].label
                    article = "An" if track[0].lower() in "aeiou" else "A"
                    lines.append(f"**{article} {track} intern needs someone to work with.** Who can help?")
                else:
                    lines.append(f"**Interns who need someone to work with** · {tracks}\nWho can help?")
            elif total == 1:
                kind = next(iter(counts))
                track = TRACKS[kind].label
                article = "An" if track[0].lower() in "aeiou" else "A"
                lines.append(f"**{article} {track} intern is ready for approval.** Check their feedback before deciding.")
            else:
                lines.append(f"**Interns ready for approval** · {tracks}\nCheck their feedback before deciding.")
    return "\n".join(lines)


def waiting_summaries(rows: list[dict]) -> dict[int, str | None]:
    return {
        room: waiting_summary(rows, room)
        for room in (TOWN_SQUARE_CHANNEL, CO_ROOM_CHANNEL, SENATE_CHANNEL)
    }
