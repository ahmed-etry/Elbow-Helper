"""Examiner availability board, profiles, roster, and matching logic."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Set, Tuple

import discord
from elbow_helper.infrastructure.discord.pagination import ADAPTIVE_JUMP_THRESHOLD
from elbow_helper.infrastructure.discord.pagination import FIRST_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import format_page_footer
from elbow_helper.infrastructure.discord.pagination import LAST_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseErrorModal
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

from elbow_helper.configuration.channels import EXAMINATION_AVAILABILITY_CHANNEL
from elbow_helper.configuration.clans import CLAN_LEADERSHIP_ROLE_IDS
from elbow_helper.configuration.clans import CLAN_MEMBER_ROLE_IDS
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import EXAMINERS, LEAD
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.domain.timezones import format_timezone_display

from .availability import _canonicalize_availability_text
from .availability import _format_availability_display
from .availability import parse_availability_windows
from .availability import parse_timezone_offset
from .availability import availability_matches
from .availability import availability_matches_structured
from .config import ROSTER_PAGE_SIZE
from .config import TIMEZONE_SELECT_OPTIONS
from .config import TH_COVERAGE_OPTIONS

if TYPE_CHECKING:
    from .cog import Examination


BOARD_AUTHOR = "Brown Elbow Clan Family"
BOARD_TITLE = "Examiner Availability"
BOARD_HINT = "Press **My Profile** to set your Town Halls and hours."
HOURS_ERROR = ("Enter availability like `Daily 10:00-22:00`, `Mon-Fri 07:00-17:00`, "
               "or `Sat-Sun 12:00-18:00`.")
FIELD_LIMIT = 1024


def format_town_halls(levels: Iterable[int]) -> str:
    """Show Town Hall levels as ranges, such as `TH11-14, TH16`."""
    values = sorted({int(level) for level in levels})
    parts: List[str] = []
    index = 0
    while index < len(values):
        end = index
        while end + 1 < len(values) and values[end + 1] == values[end] + 1:
            end += 1
        if end - index >= 1:
            parts.append(f"TH{values[index]}-{values[end]}")
        else:
            parts.append(f"TH{values[index]}")
        index = end + 1
    return ", ".join(parts)


def local_hours(profile: Dict[str, Any]) -> List[str]:
    """Each saved window without its timezone label, which the profile shows once."""
    zone = str(profile.get("timezone") or "UTC")
    windows = [part.strip() for part in str(profile.get("availability") or "").split("|") if part.strip()]
    return [window[: -len(zone)].rstrip() if window.endswith(f" {zone}") else window for window in windows]


class ExaminerProfileInputError(ValueError):
    """A profile choice error with the field and available panel choices."""

    def __init__(self, message: str, *, field: str, choices: tuple[str, ...]):
        super().__init__(message)
        self.field = field
        self.choices = choices


class ExaminationPanelMixin:
    def can_edit_examiner_profile(self, member: discord.Member) -> bool:
        return self._has_panel_permissions(member)

    def has_examiner_profile(self, member: discord.Member) -> bool:
        return str(member.id) in self._get_examiner_roster()

    def examiner_profile_snapshot(self, member: discord.Member) -> Dict[str, Any]:
        """Read a member's current panel profile without creating it."""
        profile = self._get_examiner_roster().get(str(member.id))
        return copy.deepcopy(profile) if profile else {
            "name": member.display_name, "th_levels": [], "availability": "",
            "status": "Active", "timezone": "UTC", "updated_at": None,
            "availability_valid": False, "profile_complete": False,
        }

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

    async def refresh_availability_board(self) -> None:
        """Bring the board up to date; a request made mid-refresh is folded into the running one."""
        self._board_dirty = True
        if self._board_lock.locked():
            return
        async with self._board_lock:
            while self._board_dirty:
                self._board_dirty = False
                try:
                    await self._publish_board()
                except (discord.Forbidden, discord.HTTPException):
                    self.logger.exception("Examiner availability board update failed")

    async def _board_channel(self) -> Optional[discord.TextChannel]:
        channel = self.bot.get_channel(EXAMINATION_AVAILABILITY_CHANNEL)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(EXAMINATION_AVAILABILITY_CHANNEL)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                self.logger.warning("Examiner availability channel unavailable: channel_id=%s",
                                    EXAMINATION_AVAILABILITY_CHANNEL)
                return None
        return channel if isinstance(channel, discord.TextChannel) else None

    async def _find_board_message(self, channel: discord.TextChannel) -> Optional[discord.Message]:
        """The board already in the channel, or None when there is none. Other failures raise."""
        message_id = self.state.get("board_message_id")
        if message_id:
            try:
                return await channel.fetch_message(message_id)
            except discord.NotFound:
                pass
        # Adopt a board whose saved id was lost, so a second one is never posted.
        async for message in channel.history(limit=50):
            if (message.author.id == self.bot.user.id
                    and any(embed.title == BOARD_TITLE and embed.author.name == BOARD_AUTHOR
                            for embed in message.embeds)):
                self.state["board_message_id"] = message.id
                self._save()
                return message
        return None

    def _board_lines(self, guild: discord.Guild) -> Tuple[List[str], List[str]]:
        roster = self._get_examiner_roster()
        active: List[str] = []
        away: List[str] = []
        for member in sorted(self._collect_examiners(guild), key=lambda item: item.display_name.lower()):
            profile = roster.get(str(member.id)) or {}
            levels = format_town_halls(profile.get("th_levels") or []) or "No Town Halls"
            line = f"{member.mention} `{levels}`"
            target = away if self._normalize_examiner_status(profile.get("status")) == "Away" else active
            target.append(line)
        return active, away

    @staticmethod
    def _add_board_field(embed: discord.Embed, name: str, lines: List[str], empty: str) -> None:
        chunks: List[str] = []
        current = ""
        for line in lines or [empty]:
            if current and len(current) + len(line) + 1 > FIELD_LIMIT:
                chunks.append(current)
                current = ""
            current = f"{current}\n{line}" if current else line
        chunks.append(current)
        for index, chunk in enumerate(chunks):
            embed.add_field(name=name if index == 0 else "​", value=chunk, inline=False)

    async def _publish_board(self) -> None:
        channel = await self._board_channel()
        if channel is None:
            return
        active, away = self._board_lines(channel.guild)
        embed = discord.Embed(title=BOARD_TITLE, description=BOARD_HINT,
                              color=discord.Color(DEFAULT_EMBED_COLOR_HEX))
        embed.set_author(name=BOARD_AUTHOR, icon_url=DEFAULT_THUMBNAIL_URL)
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        self._add_board_field(embed, "🟢 Active", active, "No active examiners.")
        if away:
            self._add_board_field(embed, "💤 Away", away, "")
        message = await self._find_board_message(channel)
        if message is not None:
            result = await self.bot.publishing.edit_message(message, embed=embed, view=self.panel_view)
            if result or not isinstance(result.error, discord.NotFound):
                return
        message = await channel.send(embed=embed, view=self.panel_view)
        self.state["board_message_id"] = message.id
        self._save()

    def _ensure_examiner_profile(self, member: discord.Member) -> Dict[str, Any]:
        # Create a default profile entry for the examiner.
        roster = self._get_examiner_roster()
        profile = roster.get(str(member.id))
        if not profile:
            profile = {
                "name": member.display_name,
                "th_levels": [],
                "availability": "",
                "status": "Active",
                "timezone": "UTC",
                "updated_at": None,
                "availability_valid": False,
                "profile_complete": False,
            }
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

    def _has_panel_permissions(self, member: discord.Member) -> bool:
        # Allow examiners and leadership to update the panel.
        if any(role.id in EXAMINERS for role in member.roles):
            return True
        if any(role.id in LEAD for role in member.roles):
            return True
        if any(role.id in CLAN_LEADERSHIP_ROLE_IDS.values() for role in member.roles):
            return True
        return False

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

    def _build_roster_page(self, entries: List[Dict[str, Any]], index: int) -> discord.Embed:
        # Build a paginated roster page with multiple examiners.
        if not entries:
            embed = discord.Embed(
                title="Examiner Roster",
                description="No examiner profiles yet.",
                color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
                timestamp=datetime.now(timezone.utc),
            )
            embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
            return embed
        total_pages = (len(entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE
        safe_index = max(0, min(index, total_pages - 1))
        start = safe_index * ROSTER_PAGE_SIZE
        page_entries = entries[start : start + ROSTER_PAGE_SIZE]
        embed = discord.Embed(
            title="Examiner Roster",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        for entry in page_entries:
            # Every saved window is shown, not only the first.
            availability_text = entry.get("availability") or "Not set"
            if len(availability_text) > 600:
                availability_text = f"{availability_text[:597]}..."
            embed.add_field(
                name=entry["name"],
                value=(
                    f"Town Halls: {entry['ths']} • "
                    f"Timezone: {format_timezone_display(str(entry['timezone']))} • "
                    f"Status: {entry['status']}\n"
                    f"Availability: {availability_text}"
                ),
                inline=False,
            )
        embed.set_footer(text=format_page_footer(safe_index + 1, total_pages))
        return embed

    def _has_exam_permissions(self, member: discord.Member) -> bool:
        return self._has_panel_permissions(member)


class ExaminerHoursModal(BaseErrorModal):
    """Local hours in the member's saved timezone, prefilled with what they have."""

    def __init__(self, cog: Examination, profile_view: "ExaminerProfileView"):
        super().__init__(title="Set Your Hours")
        self.cog = cog
        self.profile_view = profile_view
        self.hours = discord.ui.TextInput(
            label="Hours in your timezone",
            style=discord.TextStyle.paragraph,
            placeholder="Daily 10:00-22:00 | Sat-Sun 12:00-18:00",
            default=" | ".join(profile_view.shown()[2]) or None,
            required=True,
            max_length=400,
        )
        self.add_item(self.hours)

    async def on_submit(self, interaction: discord.Interaction):
        member = interaction.user
        if not isinstance(member, discord.Member) or not self.cog._has_panel_permissions(member):
            await interaction.response.send_message("You don't have permission to edit this.", ephemeral=True)
            return
        text = self.hours.value.strip()
        zone = self.profile_view.shown()[1]
        try:
            prepared = self.cog.prepare_examiner_profile_change(member, {"availability": text, "timezone": zone})
        except ValueError:
            await interaction.response.send_message(HOURS_ERROR, ephemeral=True)
            return
        if not prepared.get("availability_valid"):
            await interaction.response.send_message(HOURS_ERROR, ephemeral=True)
            return
        await interaction.response.defer()
        await self.profile_view.commit(interaction, {"availability": text})


class ExaminerProfileView(BaseTimeoutView):
    """A member's own profile: shows it without saving, and each control saves one change."""

    def __init__(self, cog: Examination, member: discord.Member):
        super().__init__(timeout=600)
        self.cog = cog
        self.member = member
        self.leaving = False
        self.left = False
        # First setup stays here until every choice is made, then saves once.
        self.draft: Dict[str, Any] = {"th_levels": [], "timezone": None, "availability": ""}
        self.reload()

    def shown(self) -> Tuple[List[int], Optional[str], List[str]]:
        """Town Halls, timezone (None until chosen) and local hours, saved or drafted."""
        source = self.profile if self.exists else self.draft
        levels = [int(value) for value in source.get("th_levels") or []]
        zone = (str(source.get("timezone") or "UTC") if self.exists else source.get("timezone"))
        return levels, zone, local_hours({"timezone": zone or "UTC", "availability": source.get("availability")})

    def reload(self) -> None:
        self.exists = self.cog.has_examiner_profile(self.member)
        self.profile = self.cog.examiner_profile_snapshot(self.member)
        levels, zone_choice, _ = self.shown()
        zone = zone_choice or "UTC"
        self.zone_chosen = zone_choice is not None
        self.clear_items()
        if self.left:
            return
        if self.leaving:
            keep = discord.ui.Button(label="Keep Profile", style=discord.ButtonStyle.secondary)
            keep.callback = self._keep
            leave = discord.ui.Button(label="Leave Roster", style=discord.ButtonStyle.danger)
            leave.callback = self._confirm_leave
            self.add_item(keep)
            self.add_item(leave)
            return
        chosen = set(levels)
        th_select = discord.ui.Select(
            placeholder="Town Halls you can examine", min_values=1, max_values=len(TH_COVERAGE_OPTIONS),
            options=[discord.SelectOption(label=option.label, value=option.value,
                                          default=int(option.value) in chosen)
                     for option in TH_COVERAGE_OPTIONS],
            row=0,
        )
        th_select.callback = self._pick_town_halls
        options = [discord.SelectOption(label=option.label, value=option.value, description=option.description,
                                        default=self.zone_chosen and option.value == zone)
                   for option in TIMEZONE_SELECT_OPTIONS]
        if self.zone_chosen and zone not in {option.value for option in options}:
            # A saved timezone outside the menu, such as a fixed UTC offset, stays selected.
            options = [discord.SelectOption(label=format_timezone_display(zone)[:100], value=zone,
                                            default=True), *options[:24]]
        zone_select = discord.ui.Select(placeholder="Your timezone", min_values=1, max_values=1,
                                        options=options, row=1)
        zone_select.callback = self._pick_timezone
        self.add_item(th_select)
        self.add_item(zone_select)
        hours = discord.ui.Button(label="Set Hours", style=discord.ButtonStyle.primary,
                                  disabled=not self.zone_chosen, row=2)
        hours.callback = self._open_hours
        self.add_item(hours)
        if self.exists:
            away = self.cog._normalize_examiner_status(self.profile.get("status")) == "Away"
            status = discord.ui.Button(label="Set Active" if away else "Set Away",
                                       style=discord.ButtonStyle.secondary, row=2)
            status.callback = self._toggle_status
            self.add_item(status)
            leave = discord.ui.Button(label="Leave Roster", style=discord.ButtonStyle.secondary, row=2)
            leave.callback = self._ask_leave
            self.add_item(leave)

    def embed(self) -> discord.Embed:
        embed = discord.Embed(title="Your Examiner Profile", color=discord.Color(DEFAULT_EMBED_COLOR_HEX))
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        if self.left:
            embed.description = "You left the examiner roster."
            return embed
        if self.leaving:
            embed.description = "Leave the examiner roster? Your Town Halls and hours are deleted."
            return embed
        levels, zone, hours = self.shown()
        if self.exists:
            embed.add_field(name="Status", value=self.cog._normalize_examiner_status(self.profile.get("status")),
                            inline=False)
        embed.add_field(name="Town Halls", value=format_town_halls(levels) or "Not set", inline=False)
        embed.add_field(name="Timezone", value=format_timezone_display(zone) if zone else "Not set", inline=False)
        embed.add_field(name="Hours", value="\n".join(hours) or "Not set", inline=False)
        hours_ok = bool(hours) and (self.profile.get("availability_valid") if self.exists else True)
        if not levels:
            step = "Pick the Town Halls you can examine."
        elif zone is None:
            step = "Pick your timezone."
        elif not hours_ok:
            step = ("Press Set Hours. Your saved hours couldn't be read." if hours
                    else "Press Set Hours to enter when you're free.")
        else:
            step = ""
        if step:
            embed.add_field(name="Next Step", value=step, inline=False)
            if not self.exists:
                embed.description = "Your profile saves once all three are set."
        else:
            embed.description = "Your profile is saved."
        return embed

    async def _guard(self, interaction: discord.Interaction) -> Optional[discord.Member]:
        member = interaction.user
        if not isinstance(member, discord.Member):
            await interaction.response.send_message(
                "I couldn't load your member details. Please try again.", ephemeral=True)
            return None
        if not self.cog._has_panel_permissions(member):
            await interaction.response.send_message("You don't have permission to edit this.", ephemeral=True)
            return None
        self.member = member
        return member

    async def _show(self, interaction: discord.Interaction) -> None:
        self.reload()
        await interaction.edit_original_response(embed=self.embed(), view=self)

    async def commit(self, interaction: discord.Interaction, changes: Dict[str, Any]) -> None:
        """Save a change at once for a saved profile; keep it in the draft until a first setup is complete."""
        try:
            if self.exists:
                await self.cog.change_examiner_profile(self.member, changes)
            else:
                self.draft.update(changes)
                levels, zone, _ = self.shown()
                if levels and zone is not None and str(self.draft.get("availability") or "").strip():
                    await self.cog.change_examiner_profile(self.member, {
                        "th_levels": levels, "timezone": zone, "availability": self.draft["availability"]})
        except ValueError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
        await self._show(interaction)

    async def _change(self, interaction: discord.Interaction, changes: Dict[str, Any]) -> None:
        if await self._guard(interaction) is None:
            return
        await interaction.response.defer()
        await self.commit(interaction, changes)

    async def _pick_town_halls(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values") or []
        await self._change(interaction, {"th_levels": sorted({int(value) for value in values})})

    async def _pick_timezone(self, interaction: discord.Interaction) -> None:
        values = interaction.data.get("values") or []
        await self._change(interaction, {"timezone": values[0]})

    async def _toggle_status(self, interaction: discord.Interaction) -> None:
        away = self.cog._normalize_examiner_status(self.profile.get("status")) == "Away"
        await self._change(interaction, {"status": "Active" if away else "Away"})

    async def _open_hours(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction) is None:
            return
        await interaction.response.send_modal(ExaminerHoursModal(self.cog, self))

    async def _ask_leave(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction) is None:
            return
        self.leaving = True
        self.reload()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _keep(self, interaction: discord.Interaction) -> None:
        self.leaving = False
        self.reload()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _confirm_leave(self, interaction: discord.Interaction) -> None:
        if await self._guard(interaction) is None:
            return
        await interaction.response.defer()
        await self.cog.leave_examiner_roster(self.member)
        self.leaving = False
        self.left = True
        await self._show(interaction)


class ExaminerPanelView(BaseTimeoutView):
    """The board's two buttons: a personal profile and the private roster."""

    def __init__(self, cog: Examination):
        super().__init__(timeout=None)
        self.cog = cog

    def _check(self, interaction: discord.Interaction) -> bool:
        if not isinstance(interaction.user, discord.Member):
            return False
        return self.cog._has_panel_permissions(interaction.user)

    @discord.ui.button(
        label="My Profile",
        style=discord.ButtonStyle.primary,
        custom_id="exam_panel_view_profile",
    )
    async def view_profile(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._check(interaction):
            await interaction.response.send_message("You don't have permission to view this.", ephemeral=True)
            return
        view = ExaminerProfileView(self.cog, interaction.user)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
        view.bind_message(await interaction.original_response())

    @discord.ui.button(
        label="View Roster",
        style=discord.ButtonStyle.secondary,
        custom_id="exam_panel_roster",
    )
    async def roster(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._check(interaction):
            try:
                await interaction.response.send_message("You don't have permission to view this.", ephemeral=True)
            except discord.NotFound:
                return
            return
        try:
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True)
        except discord.NotFound:
            # Interaction expired before we could acknowledge it.
            return
        entries = self.cog._get_roster_entries()
        embed = self.cog._build_roster_page(entries, 0)
        total_pages = (len(entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE
        view = ExaminerRosterView(self.cog, entries, 0) if total_pages > 1 else None
        try:
            if view is None:
                await interaction.followup.send(embed=embed, ephemeral=True)
                return
            message = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)
            view.bind_message(message)
        except discord.NotFound:
            # Expired interaction token / stale button click.
            return


class ExaminerRosterView(BaseTimeoutView):
    def __init__(self, cog: Examination, entries: List[Dict[str, Any]], index: int = 0):
        super().__init__(timeout=180)
        self.cog = cog
        self.entries = entries
        self.page_index = index
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        total_pages = max(1, (len(self.entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE)
        jump_visible = total_pages > ADAPTIVE_JUMP_THRESHOLD
        for button in (self.first, self.last):
            if jump_visible and button not in self.children:
                self.add_item(button)
            elif not jump_visible and button in self.children:
                self.remove_item(button)
        if hasattr(self, "first"):
            self.first.disabled = self.page_index <= 0
        if hasattr(self, "prev"):
            self.prev.disabled = self.page_index <= 0
        if hasattr(self, "next"):
            self.next.disabled = self.page_index >= total_pages - 1
        if hasattr(self, "last"):
            self.last.disabled = self.page_index >= total_pages - 1

    async def _update(self, interaction: discord.Interaction) -> None:
        embed = self.cog._build_roster_page(self.entries, self.page_index)
        self._sync_buttons()
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label=FIRST_PAGE_LABEL, style=discord.ButtonStyle.secondary)
    async def first(self, interaction: discord.Interaction, button: discord.ui.Button):
        total_pages = max(1, (len(self.entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE)
        if total_pages <= ADAPTIVE_JUMP_THRESHOLD:
            await self._update(interaction)
            return
        self.page_index = 0
        await self._update(interaction)

    @discord.ui.button(label=PREV_PAGE_LABEL, style=discord.ButtonStyle.secondary)
    async def prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.page_index > 0:
            self.page_index -= 1
        await self._update(interaction)

    @discord.ui.button(label=NEXT_PAGE_LABEL, style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        total_pages = max(1, (len(self.entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE)
        if self.page_index < total_pages - 1:
            self.page_index += 1
        await self._update(interaction)

    @discord.ui.button(label=LAST_PAGE_LABEL, style=discord.ButtonStyle.secondary)
    async def last(self, interaction: discord.Interaction, button: discord.ui.Button):
        total_pages = max(1, (len(self.entries) + ROSTER_PAGE_SIZE - 1) // ROSTER_PAGE_SIZE)
        if total_pages <= ADAPTIVE_JUMP_THRESHOLD:
            await self._update(interaction)
            return
        self.page_index = total_pages - 1
        await self._update(interaction)
