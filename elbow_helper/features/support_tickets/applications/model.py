"""Saved record shape and validation for leadership and internship applications."""

from __future__ import annotations

from .roles import AREAS, CLANS, CWL, LEADERSHIP, MAINS, RANKS, TRACKS

WORKFLOW = "development"
STAGES = frozenset(("open", "claimed", "intern", "requested"))
LEADERSHIP_STAGES = frozenset(("open", "claimed", "proposal", "candidate", "appointment", "finished"))
CWL_STAGES = frozenset(("open", "claimed", "accepted", "finished"))
INT_FIELDS = ("channel", "applicant", "handler", "due", "created", "notice", "rev", "release_at")
NOTE_FIELDS = ("task", "assessment", "reason")
NOTE_LIMIT = 180


def _clean(row: dict) -> dict:
    if not isinstance(row, dict) or not isinstance(row.get("key"), str) or not row["key"]:
        raise ValueError("A record needs a text key.")
    kind = row.get("kind")
    if not isinstance(kind, str) or (kind not in (LEADERSHIP, CWL) and kind not in TRACKS):
        raise ValueError("Unknown record kind.")
    stages = {LEADERSHIP: LEADERSHIP_STAGES, CWL: CWL_STAGES}.get(kind, STAGES)
    stage = row.get("stage")
    if not isinstance(stage, str) or stage not in stages:
        raise ValueError("Unknown record stage.")
    if row.get("reminded") not in (0, 1, 2) or type(row.get("reminded")) is not int:
        raise ValueError("Reminder count must be 0, 1 or 2.")
    clean = {"key": row["key"], "kind": kind, "stage": stage, "reminded": row["reminded"]}
    int_fields = (*INT_FIELDS, "review_days", "proposed_by") if kind == LEADERSHIP else INT_FIELDS
    for name in int_fields:
        value = row.get(name, 0)
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a whole number.")
        clean[name] = value
    note_fields = (*NOTE_FIELDS, "responsibilities") if kind == LEADERSHIP else NOTE_FIELDS
    for name in note_fields:
        value = row.get(name, "")
        if not isinstance(value, str) or len(value) > NOTE_LIMIT:
            raise ValueError(f"Invalid {name}.")
        clean[name] = value
    if kind == LEADERSHIP:
        _clean_proposal(row, clean)
    return clean


def _clean_proposal(row: dict, clean: dict) -> None:
    for name, options in (("clan", CLANS), ("previous_clan", CLANS), ("rank", RANKS)):
        value = row.get(name, "")
        if not isinstance(value, str) or (value and value not in options):
            raise ValueError(f"Invalid {name}.")
        clean[name] = value
    for name, options in (("areas", AREAS), ("mains", MAINS)):
        values = row.get(name, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or value not in options for value in values):
            raise ValueError(f"Invalid {name}.")
        if len(set(values)) != len(values):
            raise ValueError(f"Repeated {name}.")
        clean[name] = list(values)
    if any(MAINS[key][0] not in clean["areas"] for key in clean["mains"]):
        raise ValueError("Choose a responsibility area for each Main role.")
    if clean["review_days"] > 365:
        raise ValueError("Enter a whole number of days, 1 to 365.")
