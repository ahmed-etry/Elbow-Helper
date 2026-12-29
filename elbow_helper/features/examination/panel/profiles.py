"""Examiner profile validation, registration and roster entries."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

import discord

from elbow_helper.configuration.clans import CLAN_LEADERSHIP_ROLE_IDS
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import EXAMINERS, LEAD

from ..availability import (
    _canonicalize_availability_text,
    _format_availability_display,
    parse_availability_windows,
    parse_timezone_offset,
)
from ..config import TH_COVERAGE_OPTIONS, TIMEZONE_SELECT_OPTIONS

HOURS_ERROR = ("Enter availability like `Daily 10:00-22:00`, `Mon-Fri 07:00-17:00`, "
               "or `Sat-Sun 12:00-18:00`.")


class ExaminerProfileInputError(ValueError):
    """A profile choice error with the field and available panel choices."""

    def __init__(self, message: str, *, field: str, choices: tuple[str, ...]):
        super().__init__(message)
        self.field = field
        self.choices = choices


def _new_profile(member: discord.Member) -> Dict[str, Any]:
    return {
        "name": member.display_name,
        "th_levels": [],
        "availability": "",
        "status": "Active",
        "timezone": "UTC",
        "updated_at": None,
        "availability_valid": False,
        "profile_complete": False,
    }


class ExaminerProfilesMixin:
    def _has_exam_permissions(self, member: discord.Member) -> bool:
        # Allow examiners and leadership to update the panel.
        if any(role.id in EXAMINERS for role in member.roles):
            return True
        if any(role.id in LEAD for role in member.roles):
            return True
        if any(role.id in CLAN_LEADERSHIP_ROLE_IDS.values() for role in member.roles):
            return True
        return False

    def can_edit_examiner_profile(self, member: discord.Member) -> bool:
        return self._has_exam_permissions(member)

    def has_examiner_profile(self, member: discord.Member) -> bool:
        return str(member.id) in self._get_examiner_roster()

    def examiner_profile_snapshot(self, member: discord.Member) -> Dict[str, Any]:
        """Read a member's current panel profile without creating it."""
        profile = self._get_examiner_roster().get(str(member.id))
        return copy.deepcopy(profile) if profile else _new_profile(member)

    def examiner_roster_snapshot(self) -> tuple[Dict[str, Any], ...]:
        """Read the roster shown by the board's View Roster control: the board's examiners."""
        return tuple(copy.deepcopy(entry) for entry in self._get_roster_entries())

    def _eligible_examiner_ids(self) -> Set[str]:
        """Saved profiles of people who hold an examiner role in the server now."""
        guild = self.bot.get_guild(GUILD_ID)
        return {str(member.id) for member in self._collect_examiners(guild)} if guild else set()

    def prepare_examiner_profile_change(self, member: discord.Member,
                                        changes: Dict[str, Any]) -> Dict[str, Any]:
        """Validate and show one panel profile change."""
        allowed = {"th_levels", "status", "timezone", "availability"}
        if not changes or any(key not in allowed for key in changes):
            raise ValueError("Choose examiner profile settings to change.")
        if "th_levels" in changes and changes["th_levels"] != self.examiner_profile_snapshot(member).get("th_levels"):
            levels = changes["th_levels"]
            valid_levels = {int(option.value) for option in TH_COVERAGE_OPTIONS}
            if (not isinstance(levels, list) or len(levels) > len(valid_levels)
                    or any(not isinstance(value, int) or value not in valid_levels
                           for value in levels)):
                choices = tuple(option.label for option in TH_COVERAGE_OPTIONS)
                raise ExaminerProfileInputError(
                    "Town Hall coverage is invalid. Choose from: "
                    + ", ".join(choices) + ".", field="th_levels", choices=choices,
                )
        if "status" in changes and changes["status"] not in {"Active", "Away"}:
            raise ExaminerProfileInputError("Choose Active or Away.", field="status",
                                            choices=("Active", "Away"))
        profile = self.examiner_profile_snapshot(member)
        # A value that matches what is saved needs no check, so a saved fixed offset can be kept.
        if "timezone" in changes and changes["timezone"] != profile.get("timezone") and changes["timezone"] not in {
                option.value for option in TIMEZONE_SELECT_OPTIONS}:
            choices = tuple(option.value for option in TIMEZONE_SELECT_OPTIONS)
            raise ExaminerProfileInputError(
                "Timezone is invalid. Choose one of: " + ", ".join(choices) + ".",
                field="timezone", choices=choices,
            )
        if "availability" in changes:
            raw_availability = str(changes["availability"]).strip()
            canonical = _canonicalize_availability_text(
                raw_availability,
                str(changes.get("timezone", profile.get("timezone") or "UTC")),
                allow_input_timezone=False,
            ) if raw_availability else ""
            if raw_availability and not canonical:
                raise ValueError(HOURS_ERROR)
            changes = {**changes, "availability": canonical}
        profile.update(changes)
        self._refresh_examiner_profile(profile)
        return profile

    async def change_examiner_profile(self, member: discord.Member,
                                      changes: Dict[str, Any]) -> Dict[str, Any]:
        """Save one panel profile change for controls and the agent."""
        prepared = self.prepare_examiner_profile_change(member, changes)
        profile = self._ensure_examiner_profile(member)
        profile.update({key: prepared[key] for key in ("name", "th_levels", "status", "timezone", "availability")})
        self._refresh_examiner_profile(profile, touched=True)
        self._save()
        await self.refresh_availability_board()
        return copy.deepcopy(profile)

    async def leave_examiner_roster(self, member: discord.Member) -> bool:
        """Remove the member's profile for its button and the agent."""
        roster = self._get_examiner_roster()
        if roster.pop(str(member.id), None) is None:
            return False
        self._save()
        await self.refresh_availability_board()
        return True

    def _collect_examiners(self, guild: discord.Guild) -> List[discord.Member]:
        # Only include examiners that registered on the panel.
        members: List[discord.Member] = []
        roster = self._get_examiner_roster()
        for user_id in roster.keys():
            try:
                member = guild.get_member(int(user_id))
            except (TypeError, ValueError):
                continue
            if not member:
                continue
            if any(role.id in EXAMINERS for role in member.roles):
                members.append(member)
        return list({member.id: member for member in members}.values())

    def _ensure_examiner_profile(self, member: discord.Member) -> Dict[str, Any]:
        # Create a default profile entry for the examiner.
        roster = self._get_examiner_roster()
        profile = roster.get(str(member.id))
        if not profile:
            profile = _new_profile(member)
            roster[str(member.id)] = profile
        else:
            profile["name"] = member.display_name
        self._refresh_examiner_profile(profile)
        return profile

    @staticmethod
    def _normalize_examiner_status(status_raw: Optional[str]) -> str:
        value = (status_raw or "").strip().lower()
        if value == "away":
            return "Away"
        return "Active"

    def _refresh_examiner_profile(self, profile: Dict[str, Any], *, touched: bool = False) -> None:
        # Keep profile metadata consistent for panel analytics and routing quality.
        profile["name"] = (profile.get("name") or "Unknown").strip() or "Unknown"
        profile["th_levels"] = sorted({int(v) for v in (profile.get("th_levels") or []) if str(v).isdigit()})
        profile["status"] = self._normalize_examiner_status(profile.get("status"))
        timezone_text = (profile.get("timezone") or "UTC").strip() or "UTC"
        profile["timezone"] = timezone_text
        availability_raw = (profile.get("availability") or "").strip()
        canonical = (
            _canonicalize_availability_text(
                availability_raw,
                timezone_text,
                allow_input_timezone=False,
            )
            if availability_raw
            else None
        )
        if canonical:
            availability_raw = canonical
        profile["availability"] = availability_raw
        windows = parse_availability_windows(availability_raw) if availability_raw else []
        raw_tz = parse_timezone_offset(availability_raw) if availability_raw else None
        profile_tz = parse_timezone_offset(timezone_text)
        profile["availability_valid"] = bool(windows) and (raw_tz is not None or profile_tz is not None)
        profile["profile_complete"] = bool(
            profile["th_levels"] and profile["availability_valid"] and timezone_text
        )
        if touched:
            profile["updated_at"] = datetime.now(timezone.utc).isoformat()

    def _get_roster_entries(self) -> List[Dict[str, Any]]:
        # Build a sorted roster list for pagination.
        roster = self._get_examiner_roster()
        eligible = self._eligible_examiner_ids()
        entries: List[Dict[str, Any]] = []
        for user_id, saved in roster.items():
            if user_id not in eligible:
                continue
            # Reading never changes a saved profile.
            profile = copy.deepcopy(saved)
            self._refresh_examiner_profile(profile)
            name = profile.get("name") or f"<@{user_id}>"
            ths = ", ".join(map(str, profile.get("th_levels") or [])) or "None"
            raw_availability = profile.get("availability") or ""
            availability = _format_availability_display(raw_availability)
            if not availability:
                availability = "Not set"
            status = self._normalize_examiner_status(profile.get("status"))
            entries.append(
                {
                    "id": user_id,
                    "name": name,
                    "ths": ths,
                    "availability": availability,
                    "status": status,
                    "timezone": profile.get("timezone") or "UTC",
                    "availability_raw": raw_availability,
                    "has_th_levels": bool(profile.get("th_levels")),
                    "availability_valid": bool(profile.get("availability_valid")),
                    "profile_complete": bool(profile.get("profile_complete")),
                    "updated_at": profile.get("updated_at"),
                }
            )
        status_rank = {"Active": 0, "Away": 1}
        entries.sort(key=lambda item: (status_rank.get(item["status"], 9), item["name"].lower()))
        return entries
