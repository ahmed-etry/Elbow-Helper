"""Examiner profile controls and roster navigation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

import discord

from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.domain.timezones import format_timezone_display
from elbow_helper.infrastructure.discord.pagination import (
    ADAPTIVE_JUMP_THRESHOLD,
    FIRST_PAGE_LABEL,
    LAST_PAGE_LABEL,
    NEXT_PAGE_LABEL,
    PREV_PAGE_LABEL,
)
from elbow_helper.infrastructure.discord.views import BaseErrorModal, BaseTimeoutView

from ..config import TH_COVERAGE_OPTIONS, TIMEZONE_SELECT_OPTIONS
from .board import format_town_halls, roster_page_count
from .profiles import HOURS_ERROR

if TYPE_CHECKING:
    from ..cog import Examination


def local_hours(profile: Dict[str, Any]) -> List[str]:
    """Each saved window without its timezone label, which the profile shows once."""
    zone = str(profile.get("timezone") or "UTC")
    windows = [part.strip() for part in str(profile.get("availability") or "").split("|") if part.strip()]
    return [window[: -len(zone)].rstrip() if window.endswith(f" {zone}") else window for window in windows]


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
        if not isinstance(member, discord.Member) or not self.cog._has_exam_permissions(member):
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
        if not self.cog._has_exam_permissions(member):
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
        return self.cog._has_exam_permissions(interaction.user)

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
        total_pages = roster_page_count(entries)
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
        total_pages = max(1, roster_page_count(self.entries))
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
        total_pages = max(1, roster_page_count(self.entries))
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
        total_pages = max(1, roster_page_count(self.entries))
        if self.page_index < total_pages - 1:
            self.page_index += 1
        await self._update(interaction)

    @discord.ui.button(label=LAST_PAGE_LABEL, style=discord.ButtonStyle.secondary)
    async def last(self, interaction: discord.Interaction, button: discord.ui.Button):
        total_pages = max(1, roster_page_count(self.entries))
        if total_pages <= ADAPTIVE_JUMP_THRESHOLD:
            await self._update(interaction)
            return
        self.page_index = total_pages - 1
        await self._update(interaction)
