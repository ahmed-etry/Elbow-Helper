"""Role definitions and role changes for applications."""

from __future__ import annotations

from dataclasses import dataclass

import discord

from elbow_helper.configuration.clans import CLAN_LEADERSHIP_ROLE_IDS
from elbow_helper.configuration.roles import (
    CLAN_MOM_INTERN_ROLE_ID,
    CLAN_MOM_ROLE_ID,
    CO_LEADER_ROLE_ID,
    COACH_INTERN_ROLE_ID,
    COACH_ROLE_ID,
    CORE,
    CROSS_LEADER_ROLE_ID,
    DIPLOMAT_INTERN_ROLE_ID,
    DIPLOMAT_ROLE_ID,
    EXAMINER_INTERN_ROLE_ID,
    EXAMINER_ROLE_ID,
    GENERAL_INTERN_ROLE_ID,
    GENERAL_ROLE_ID,
    HELPER_CWL_BASE_ROLE_ID,
    HOST_INTERN_ROLE_ID,
    HOST_ROLE_ID,
    HR_CO_ROLE_ID,
    HYBRID_CO_ROLE_ID,
    LEAD,
    MAIN_CLAN_MOM_ROLE_ID,
    MAIN_COACH_ROLE_ID,
    MAIN_DIPLOMAT_ROLE_ID,
    MAIN_ENGINEER_ROLE_ID,
    MAIN_EXAMINER_ROLE_ID,
    MAIN_GENERAL_ROLE_ID,
    MAIN_HOST_ROLE_ID,
    MAIN_ORACLE_ROLE_ID,
    MAIN_ORATOR_ROLE_ID,
    MAIN_RECRUITER_ROLE_ID,
    ORACLE_INTERN_ROLE_ID,
    ORACLE_ROLE_ID,
    ORATOR_INTERN_ROLE_ID,
    ORATOR_ROLE_ID,
    RECRUITER_INTERN_ROLE_ID,
    RECRUITER_ROLE_ID,
    WAR_CO_ROLE_ID,
)

LEADERSHIP = "leadership"
CWL = "helper_cwl"
ACTIONS = frozenset(("start", "approve", "end"))

CLANS = CLAN_LEADERSHIP_ROLE_IDS
AREAS = {"War": WAR_CO_ROLE_ID, "HR": HR_CO_ROLE_ID, "Hybrid": HYBRID_CO_ROLE_ID}
RANKS = {"co": CO_LEADER_ROLE_ID, "cross": CROSS_LEADER_ROLE_ID}


@dataclass(frozen=True, slots=True)
class Track:
    label: str
    intern: int
    full: int
    main: int
    role_post: int


HR_POST = 1581336753359421551
HYBRID_POST = 1581336755075022909
WAR_POST = 1581336756668727388

TRACKS = {
    "recruiter": Track("Recruiter", RECRUITER_INTERN_ROLE_ID, RECRUITER_ROLE_ID, MAIN_RECRUITER_ROLE_ID, HYBRID_POST),
    "clan_mom": Track("Clan Mom", CLAN_MOM_INTERN_ROLE_ID, CLAN_MOM_ROLE_ID, MAIN_CLAN_MOM_ROLE_ID, HR_POST),
    "general": Track("General", GENERAL_INTERN_ROLE_ID, GENERAL_ROLE_ID, MAIN_GENERAL_ROLE_ID, WAR_POST),
    "coach": Track("Coach", COACH_INTERN_ROLE_ID, COACH_ROLE_ID, MAIN_COACH_ROLE_ID, WAR_POST),
    "examiner": Track("Examiner", EXAMINER_INTERN_ROLE_ID, EXAMINER_ROLE_ID, MAIN_EXAMINER_ROLE_ID, WAR_POST),
    "diplomat": Track("Diplomat", DIPLOMAT_INTERN_ROLE_ID, DIPLOMAT_ROLE_ID, MAIN_DIPLOMAT_ROLE_ID, HYBRID_POST),
    "oracle": Track("Oracle", ORACLE_INTERN_ROLE_ID, ORACLE_ROLE_ID, MAIN_ORACLE_ROLE_ID, HYBRID_POST),
    "host": Track("Host", HOST_INTERN_ROLE_ID, HOST_ROLE_ID, MAIN_HOST_ROLE_ID, HR_POST),
    "orator": Track("Orator", ORATOR_INTERN_ROLE_ID, ORATOR_ROLE_ID, MAIN_ORATOR_ROLE_ID, HR_POST),
}
INTERN_ROLE_IDS = frozenset(track.intern for track in TRACKS.values())
_POST_AREAS = {WAR_POST: "War", HR_POST: "HR", HYBRID_POST: "Hybrid"}
MAINS = {key: (_POST_AREAS[track.role_post], track.main) for key, track in TRACKS.items()}
MAINS["engineer"] = ("Hybrid", MAIN_ENGINEER_ROLE_ID)
APPROVERS = LEAD | CORE


def _ids(member) -> set[int]:
    return {role.id for role in member.roles}


def _track(kind: str) -> Track:
    if kind not in TRACKS:
        raise ValueError("That isn't an internship.")
    return TRACKS[kind]


def helpers(kind: str) -> frozenset[int]:
    """Who may start or end an internship: the track's Recruiter-level roles and Core."""
    if kind in (LEADERSHIP, CWL):
        return APPROVERS
    track = _track(kind)
    return frozenset((track.full, track.main)) | CORE


def can_decide(actor: discord.Member) -> bool:
    """Whether this Core member has role authority to decide in the Senate."""
    return bool(_ids(actor) & CORE) and actor.guild_permissions.manage_roles


def can_accept_helper(actor: discord.Member) -> bool:
    """Whether this leader can grant the base Helper CWL role."""
    if not (_ids(actor) & APPROVERS and actor.guild_permissions.manage_roles):
        return False
    role = actor.guild.get_role(HELPER_CWL_BASE_ROLE_ID)
    return bool(role and not role.managed and not role.is_default()
                and (actor.id == actor.guild.owner_id or actor.top_role > role))
