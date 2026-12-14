"""Leadership, Helper CWL and internship follow-up records and role changes.

Records live in the shared workflow database under their own workflow, apart from
Support registrations.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import discord

from elbow_helper.configuration.clans import CLAN_LEADERSHIP_ROLE_IDS
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import (
    CLAN_MOM_INTERN_ROLE_ID, CLAN_MOM_ROLE_ID, CO_APPLICANT_ROLE_ID, CO_LEADER_ROLE_ID, COACH_INTERN_ROLE_ID,
    COACH_ROLE_ID, CORE, CROSS_LEADER_ROLE_ID, DIPLOMAT_INTERN_ROLE_ID,
    DIPLOMAT_ROLE_ID, ELDER_ROLE_ID, EXAMINER_INTERN_ROLE_ID, EXAMINER_ROLE_ID, GENERAL_INTERN_ROLE_ID,
    GENERAL_ROLE_ID, HELPER_CWL_BASE_ROLE_ID, HOST_INTERN_ROLE_ID, HOST_ROLE_ID, HR_CO_ROLE_ID, HYBRID_CO_ROLE_ID,
    INTERN_UMBRELLA_ROLE_ID, LEAD, MAIN_CLAN_MOM_ROLE_ID,
    MAIN_COACH_ROLE_ID, MAIN_DIPLOMAT_ROLE_ID, MAIN_ENGINEER_ROLE_ID, MAIN_EXAMINER_ROLE_ID, MAIN_GENERAL_ROLE_ID,
    MAIN_HOST_ROLE_ID,
    MAIN_ORACLE_ROLE_ID, MAIN_ORATOR_ROLE_ID, MAIN_RECRUITER_ROLE_ID, MEMBER_ROLE_ID, ORACLE_INTERN_ROLE_ID,
    ORACLE_ROLE_ID, ORATOR_INTERN_ROLE_ID, ORATOR_ROLE_ID, RECRUITER_INTERN_ROLE_ID, RECRUITER_ROLE_ID,
    SENIOR_UMBRELLA_ROLE_ID, WAR_CO_ROLE_ID,
)
from elbow_helper.data.events import finish_on_cancel, initialize_state, load_state, save_state

LOGGER = logging.getLogger(__name__)

WORKFLOW = "development"
LEADERSHIP = "leadership"
CWL = "helper_cwl"
STAGES = frozenset(("open", "claimed", "intern", "requested"))
LEADERSHIP_STAGES = frozenset(("open", "claimed", "proposal", "candidate", "appointment", "finished"))
CWL_STAGES = frozenset(("open", "claimed", "accepted", "finished"))
ACTIONS = frozenset(("start", "approve", "end"))
INT_FIELDS = ("channel", "applicant", "handler", "due", "created", "notice", "rev", "release_at")
NOTE_FIELDS = ("task", "assessment", "reason")
NOTE_LIMIT = 180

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


APPROVERS = LEAD | CORE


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


class Development:
    """Saved follow-up records and their role changes."""

    def __init__(self, bot):
        self.bot = bot
        self._lock = asyncio.Lock()

    @property
    def events(self):
        return self.bot.workflow_events

    async def startup(self) -> None:
        await finish_on_cancel(self.events.call(initialize_state, WORKFLOW, dict))

    async def list(self) -> list[dict]:
        state = await self.events.call(load_state, WORKFLOW)
        return [dict(row) for row in (state or {}).values()]

    async def save(self, row: dict, *, expected_rev: int | None = None) -> None:
        clean = _clean(row)

        def write(connection):
            state = load_state(connection, WORKFLOW) or {}
            if expected_rev is not None:
                previous = state.get(clean["key"])
                if previous is None or previous["rev"] != expected_rev:
                    raise ValueError("This application has changed. Open it again.")
            state[clean["key"]] = clean
            save_state(connection, WORKFLOW, state)
        await finish_on_cancel(self.events.call(write))

    async def drop(self, key: str) -> None:
        def write(connection):
            state = load_state(connection, WORKFLOW) or {}
            if state.pop(str(key), None) is not None:
                save_state(connection, WORKFLOW, state)
        await finish_on_cancel(self.events.call(write))

    # Role changes

    def proposal_roles(self, member: discord.Member, row: dict) -> tuple[list[discord.Role], list[discord.Role]]:
        """Roles to add and remove at this review, from the member's roles right now."""
        row = _clean(row)
        held = _ids(member)
        kind, stage = row["kind"], row["stage"]
        add: list[int] = []
        remove: list[int] = []
        if kind == CWL and stage == "claimed":
            if HELPER_CWL_BASE_ROLE_ID in held:
                raise ValueError("They already have the Helper CWL role.")
            if not held & (APPROVERS | {CO_APPLICANT_ROLE_ID, MEMBER_ROLE_ID, ELDER_ROLE_ID}):
                raise ValueError("They need to be a member before becoming a CWL Helper.")
            add = [HELPER_CWL_BASE_ROLE_ID]
        elif kind == LEADERSHIP and stage in ("proposal", "appointment"):
            if stage == "appointment" and CO_APPLICANT_ROLE_ID not in held:
                raise ValueError("This application has changed. Open it again.")
            if held & APPROVERS:
                raise ValueError("They already have a leadership role.")
            if not held & {CO_APPLICANT_ROLE_ID, MEMBER_ROLE_ID, ELDER_ROLE_ID}:
                raise ValueError("They need to be a member before joining leadership.")
            clan, areas = row["clan"], row["areas"]
            if not clan or not areas:
                raise ValueError("Choose a clan and at least one responsibility area.")
            if stage == "proposal":
                add = [CO_APPLICANT_ROLE_ID, CLANS[clan]]
            else:
                if not row["rank"]:
                    raise ValueError("Choose Co-Leader or Cross-Leader.")
                add = [CLANS[clan], *(AREAS[area] for area in areas), *(MAINS[key][1] for key in row["mains"]),
                       RANKS[row["rank"]]]
                remove = [CO_APPLICANT_ROLE_ID]
                prior = row["previous_clan"]
                if prior and prior != clan:
                    remove.append(CLANS[prior])
        else:
            raise ValueError("This application is no longer waiting for that decision.")
        guild = member.guild
        roles_add = self._resolve(guild, [rid for rid in add if rid not in held])
        roles_remove = self._resolve(guild, [rid for rid in remove if rid in held])
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles:
            raise ValueError("The bot can't manage roles right now.")
        for role in (*roles_add, *roles_remove):
            if not role.is_assignable():
                raise ValueError(f"The bot can't manage the {role.name} role.")
        return roles_add, roles_remove

    async def apply_proposal(
        self,
        actor: discord.Member,
        member: discord.Member,
        row: dict,
        *,
        expected_roles: tuple[tuple[int, ...], tuple[int, ...]] | None = None,
        persist: Callable[[str], Awaitable[None]] | None = None,
    ) -> str:
        """Verify live authority and apply the reviewed role changes before saving the decision."""
        row = _clean(row)
        async with self._lock:
            guild = member.guild
            if guild.id != GUILD_ID or actor.guild.id != GUILD_ID:
                raise ValueError("That isn't in this server.")
            if actor.id == member.id:
                raise ValueError("You can't change your own roles.")
            state = await self.events.call(load_state, WORKFLOW)
            current = (state or {}).get(row["key"])
            fields = ("kind", "stage", "applicant", "handler", "rev", "previous_clan")
            if current is None or row["applicant"] != member.id or any(
                current.get(field, "") != row.get(field, "") for field in fields
            ):
                raise ValueError("This application has changed. Open it again.")
            try:
                live_actor = await guild.fetch_member(actor.id)
                live_member = await guild.fetch_member(member.id)
            except discord.NotFound:
                raise ValueError("They're no longer in the server.") from None
            except discord.HTTPException:
                raise ValueError("Couldn't check roles right now.") from None
            if row["kind"] == CWL:
                if current["handler"] != live_actor.id or not can_accept_helper(live_actor):
                    raise ValueError("You can't accept this Helper CWL application.")
            else:
                if not can_decide(live_actor):
                    raise ValueError("A Core member who can manage roles needs to make that decision.")
                if row["stage"] == "proposal" and not row["review_days"]:
                    raise ValueError("Enter a whole number of days, 1 to 365.")
            add, remove = self.proposal_roles(live_member, row)
            if expected_roles is not None:
                checked = (tuple(role.id for role in add), tuple(role.id for role in remove))
                if expected_roles != checked:
                    raise ValueError("Their roles have changed. Open this application again.")
            if live_actor.id != guild.owner_id:
                for role in (*add, *remove):
                    if role >= live_actor.top_role:
                        raise ValueError(f"You can't manage the {role.name} role.")
            reason = f"{row['kind']} {row['stage']} by {actor.id}"
            owned_clan = ""
            if row["stage"] == "proposal" and any(role.id == CLANS[row["clan"]] for role in add):
                owned_clan = row["clan"]
            await self._change(live_member, add, remove, reason, undo_reason=f"Undo failed role change: {reason}")
            if persist is not None:
                try:
                    await persist(owned_clan)
                except Exception:
                    try:
                        await self._change(live_member, remove, add, f"Undo unsaved decision: {reason}",
                                           undo_reason=f"Undo failed restoration: {reason}")
                    except ValueError:
                        LOGGER.exception("Role changes for %s could not be restored after a save failed", member.id)
                        raise ValueError("The decision couldn't be saved and the roles couldn't be put back. "
                                         "Check their roles.") from None
                    raise
            return owned_clan

    def role_plan(self, member, kind: str, action: str) -> tuple[list[discord.Role], list[discord.Role]]:
        """Roles to add and remove for an internship step, from the member's roles right now."""
        if action not in ACTIONS:
            raise ValueError("Unknown internship step.")
        track = _track(kind)
        guild = member.guild
        held = _ids(member)
        elsewhere = {rid for rid in INTERN_ROLE_IDS if rid != track.intern} & held
        add: list[int] = []
        remove: list[int] = []
        if action == "start":
            if not held & {MEMBER_ROLE_ID, ELDER_ROLE_ID}:
                raise ValueError(f"They need to be a member before starting a {track.label} internship.")
            if held & {track.full, track.main}:
                raise ValueError(f"They already have a {track.label} role.")
            if track.intern in held:
                raise ValueError(f"They're already a {track.label} intern.")
            add = [track.intern, INTERN_UMBRELLA_ROLE_ID]
        else:
            if track.intern not in held:
                raise ValueError(f"They aren't a {track.label} intern.")
            remove = [track.intern]
            if not elsewhere:
                remove.append(INTERN_UMBRELLA_ROLE_ID)
            if action == "approve":
                if held & {track.full, track.main}:
                    raise ValueError(f"They already have a {track.label} role.")
                add = [track.full, SENIOR_UMBRELLA_ROLE_ID]
        roles_add = self._resolve(guild, [rid for rid in add if rid not in held])
        roles_remove = self._resolve(guild, [rid for rid in remove if rid in held])
        self._check_hierarchy(guild, roles_add + roles_remove)
        if action != "approve":
            for role in roles_add + roles_remove:
                if role.managed or role.permissions.value:
                    raise ValueError(f"The {role.name} role carries permissions, so it can't be changed here.")
        return roles_add, roles_remove

    @staticmethod
    def _resolve(guild, role_ids) -> list[discord.Role]:
        roles = []
        for role_id in role_ids:
            role = guild.get_role(role_id)
            if role is None:
                raise ValueError("A role for this step no longer exists in the server.")
            roles.append(role)
        return roles

    @staticmethod
    def _check_hierarchy(guild, roles) -> None:
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles:
            raise ValueError("The bot can't manage roles right now.")
        for role in roles:
            if role.is_default() or role.managed or role >= me.top_role:
                raise ValueError(f"The bot can't manage the {role.name} role.")

    async def apply(self, actor, member, kind: str, action: str) -> None:
        """Check the actor and applicant against live roles, then change roles one by one."""
        if action not in ACTIONS:
            raise ValueError("Unknown internship step.")
        _track(kind)
        async with self._lock:
            guild = member.guild
            if guild.id != GUILD_ID or actor.guild.id != GUILD_ID:
                raise ValueError("That isn't in this server.")
            if actor.id == member.id:
                raise ValueError("You can't change your own roles.")
            try:
                live_actor = await guild.fetch_member(actor.id)
                live_member = await guild.fetch_member(member.id)
            except discord.NotFound:
                raise ValueError("They're no longer in the server.") from None
            except discord.HTTPException:
                raise ValueError("Couldn't check roles right now.") from None
            label = _track(kind).label
            if action == "approve":
                blocker = self._approval_blocker(live_actor, live_member, kind)
                if blocker:
                    raise ValueError(blocker)
            else:
                allowed = helpers(kind) | (APPROVERS if action in ("start", "end") else frozenset())
                if not _ids(live_actor) & allowed:
                    who = f"A {label}, Co-Leader, Cross-Leader or Core member" if action in ("start", "end") else \
                        f"A {label} or Core member"
                    raise ValueError(f"{who} can do this.")
            add, remove = self.role_plan(live_member, kind, action)
            await self._change(live_member, add, remove, f"Internship {action} by {actor.id}")

    def can_approve(self, actor, member, kind: str) -> bool:
        """Whether the actor may promote this member to the full role, apart from the member's own eligibility."""
        return self._approval_blocker(actor, member, kind) is None

    @staticmethod
    def _approval_blocker(actor, member, kind: str) -> str | None:
        track = TRACKS.get(kind)
        guild = member.guild
        if track is None or actor.guild.id != guild.id:
            return "That isn't an internship."
        if actor.id == member.id:
            return "You can't change your own roles."
        if not _ids(actor) & APPROVERS:
            return "A Co-Leader, Cross-Leader or Core member can do this."
        if guild.owner_id == actor.id:
            return None
        if not actor.guild_permissions.manage_roles:
            return "You need the Manage Roles permission to approve this."
        for role_id in (track.full, SENIOR_UMBRELLA_ROLE_ID, track.intern, INTERN_UMBRELLA_ROLE_ID):
            role = guild.get_role(role_id)
            if role is None:
                return "A role for this step no longer exists in the server."
            if role >= actor.top_role:
                return f"You can't manage the {role.name} role."
        return None

    @staticmethod
    async def _change(member, add, remove, reason: str, *, undo_reason: str = "Undo failed internship change") -> None:
        """Adds first, then removes, one role at a time; undo what was done if one fails."""
        done: list[tuple[str, discord.Role]] = []
        try:
            for role in add:
                await member.add_roles(role, reason=reason, atomic=True)
                done.append(("add", role))
            for role in remove:
                await member.remove_roles(role, reason=reason, atomic=True)
                done.append(("remove", role))
        except discord.HTTPException:
            LOGGER.exception("Role change failed for %s (%s)", member.id, reason)
            undone = True
            for step, role in reversed(done):
                try:
                    if step == "add":
                        await member.remove_roles(role, reason=undo_reason, atomic=True)
                    else:
                        await member.add_roles(role, reason=undo_reason, atomic=True)
                except discord.HTTPException:
                    LOGGER.exception("Could not undo %s of role %s for %s", step, role.id, member.id)
                    undone = False
            if undone:
                raise ValueError("Discord refused a role change. Nothing was changed.") from None
            raise ValueError("Discord refused a role change and some roles could not be put back. "
                             "Check their roles.") from None
