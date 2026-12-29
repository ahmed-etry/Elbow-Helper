"""Match examiners to applicants by Town Hall, hours and clan."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

import discord

from elbow_helper.configuration.clans import CLAN_MEMBER_ROLE_IDS

from ..availability import availability_matches, availability_matches_structured


class ExaminerMatchingMixin:
    def _match_examiners(
        self,
        examiners: List[discord.Member],
        roster: Dict[str, Any],
        th_level: Optional[int],
        availability: str,
        *,
        applicant_windows: Optional[List[Dict[str, Any]]] = None,
        clan_codes: Optional[List[str]] = None,
        ignore_ids: Optional[Set[int]] = None,
    ) -> List[discord.Member]:
        # Filter by role settings, TH match, availability, and clan roles if needed.
        ignore_ids = ignore_ids or set()
        matches: List[discord.Member] = []
        for member in examiners:
            if member.id in ignore_ids:
                continue
            profile = roster.get(str(member.id))
            if not profile:
                continue
            status_raw = (profile.get("status") or "").strip()
            if status_raw and status_raw.lower() != "active":
                continue
            ths = profile.get("th_levels") or []
            if th_level is not None:
                if not ths or th_level not in ths:
                    continue
            if availability or applicant_windows:
                if not profile.get("availability"):
                    continue
                timezone_text = profile.get("timezone") or "UTC"
                if applicant_windows:
                    if not availability_matches_structured(
                        applicant_windows,
                        profile.get("availability", ""),
                        timezone_text,
                    ):
                        continue
                else:
                    if not availability_matches(availability, profile.get("availability", ""), timezone_text):
                        continue
            if clan_codes:
                member_roles = {role.id for role in member.roles}
                if not any(CLAN_MEMBER_ROLE_IDS.get(code) in member_roles for code in clan_codes):
                    continue
            matches.append(member)
        return matches

    def _select_clan_promo_examiners(
        self,
        examiners: List[discord.Member],
        roster: Dict[str, Any],
        th_level: Optional[int],
        availability: str,
        *,
        applicant_windows: Optional[List[Dict[str, Any]]] = None,
        ignore_ids: Optional[Set[int]] = None,
        min_count: int = 2,
    ) -> Tuple[List[discord.Member], bool]:
        # Pick exact TH matches, then expand to +1/+2 to reach the minimum.
        if th_level is None or not availability:
            return [], False
        ignore_ids = ignore_ids or set()
        selected: List[discord.Member] = []
        used_fallback = False
        exact = self._match_examiners(
            examiners,
            roster,
            th_level,
            availability,
            applicant_windows=applicant_windows,
            ignore_ids=ignore_ids,
        )
        if exact:
            selected.extend(exact)
        def _add_unique(source: List[discord.Member]) -> None:
            existing_ids = {member.id for member in selected}
            for member in source:
                if member.id not in existing_ids:
                    selected.append(member)
                    existing_ids.add(member.id)
        if len(selected) < min_count:
            plus_one = self._match_examiners(
                examiners,
                roster,
                min(th_level + 1, 20),
                availability,
                applicant_windows=applicant_windows,
                ignore_ids=ignore_ids,
            )
            if plus_one:
                _add_unique(plus_one)
                used_fallback = True
        if len(selected) < min_count:
            plus_two = self._match_examiners(
                examiners,
                roster,
                min(th_level + 2, 20),
                availability,
                applicant_windows=applicant_windows,
                ignore_ids=ignore_ids,
            )
            if plus_two:
                _add_unique(plus_two)
                used_fallback = True
        return selected, used_fallback
