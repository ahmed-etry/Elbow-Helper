"""Save applicant availability and manage its Discord prompt."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

import discord

from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.domain.timezones import format_timezone_display

from .logic import (
    _build_availability_string,
    _format_availability_display,
    _format_days,
    _format_structured_availability_display,
    _format_time_range,
    _normalize_structured_windows,
    _ordered_days,
)
from .view import AvailabilityPromptView


class ExaminationAvailabilityMixin:
    @staticmethod
    def _get_normalized_availability_windows(case: Dict[str, Any]) -> List[Dict[str, Any]]:
        return _normalize_structured_windows(case.get("availability_windows") or [])

    def _update_availability_draft(
        self,
        channel_id: int,
        *,
        days: Optional[Set[str]] = None,
        timezone_text: Optional[str] = None,
        start: Optional[float] = None,
        end: Optional[float] = None,
        user_id: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        case = self._get_case(channel_id)
        if not case:
            return None
        draft = case.get("availability_draft") or {}
        if days is not None:
            draft["days"] = _ordered_days(days)
        if timezone_text is not None:
            draft["timezone"] = timezone_text
        if start is not None:
            draft["start"] = start
        if end is not None:
            draft["end"] = end
        if user_id is not None:
            draft["user_id"] = user_id
        case["availability_draft"] = draft
        self._save()
        return draft

    def _add_availability_window(self, channel_id: int, *, user_id: Optional[int] = None) -> bool:
        case = self._get_case(channel_id)
        if not case:
            return False
        draft = case.get("availability_draft") or {}
        days = set(draft.get("days") or [])
        timezone_text = draft.get("timezone")
        start = draft.get("start")
        end = draft.get("end")
        if not days or timezone_text is None or start is None or end is None:
            return False
        windows = list(case.get("availability_windows") or [])
        windows.append(
            {
                "days": _ordered_days(days),
                "start": float(start),
                "end": float(end),
                "timezone": timezone_text,
            }
        )
        case["availability_windows"] = _normalize_structured_windows(windows)
        case["availability_set_at"] = datetime.now(timezone.utc).isoformat()
        if user_id:
            case["availability_set_by"] = user_id
        case["availability_draft"] = {}
        self._save()
        return True

    def _clear_availability_draft(self, channel_id: int, *, user_id: Optional[int] = None) -> bool:
        case = self._get_case(channel_id)
        if not case:
            return False
        draft = case.get("availability_draft") or {}
        if not draft:
            return False
        case["availability_draft"] = {}
        if user_id:
            case["availability_set_by"] = user_id
        self._save()
        return True

    def _remove_availability_window(
        self,
        channel_id: int,
        index: int,
        *,
        user_id: Optional[int] = None,
    ) -> bool:
        case = self._get_case(channel_id)
        if not case:
            return False
        windows = _normalize_structured_windows(list(case.get("availability_windows") or []))
        if index < 0 or index >= len(windows):
            case["availability_windows"] = windows
            self._save()
            return False
        windows.pop(index)
        case["availability_windows"] = _normalize_structured_windows(windows)
        if user_id:
            case["availability_set_by"] = user_id
        case["availability_set_at"] = datetime.now(timezone.utc).isoformat()
        self._save()
        return True

    def _finalize_availability(self, channel_id: int, *, user_id: Optional[int] = None) -> Optional[str]:
        case = self._get_case(channel_id)
        if not case:
            return None
        windows = case.get("availability_windows") or []
        draft = case.get("availability_draft") or {}
        draft_days = set(draft.get("days") or [])
        draft_start = draft.get("start")
        draft_end = draft.get("end")
        draft_tz = draft.get("timezone")
        if draft_days and draft_start is not None and draft_end is not None and draft_tz:
            windows.append(
                {
                    "days": _ordered_days(draft_days),
                    "start": float(draft_start),
                    "end": float(draft_end),
                    "timezone": draft_tz,
                }
            )
            case["availability_draft"] = {}
        windows = _normalize_structured_windows(windows)
        if not windows:
            return None
        parts: List[str] = []
        for window in windows:
            days = set(window.get("days") or [])
            start = window.get("start")
            end = window.get("end")
            timezone_text = window.get("timezone") or "UTC"
            if not days or start is None or end is None:
                continue
            parts.append(_build_availability_string(days, float(start), float(end), timezone_text))
        if not parts:
            return None
        availability = " | ".join(parts)
        case["availability"] = availability
        case["availability_structured"] = windows
        case["availability_windows"] = windows
        case["availability_set_at"] = datetime.now(timezone.utc).isoformat()
        if user_id:
            case["availability_set_by"] = user_id
        self._save()
        return availability

    def _build_availability_prompt_embed(self, case: Dict[str, Any], opener: Optional[discord.Member]) -> discord.Embed:
        # Prompt the applicant to set availability using structured inputs.
        embed = discord.Embed(
            title="Set Availability",
            description=(
                "Add one or more times when you're available during the coming week. "
                "Choose your timezone, days, start time, and end time, then click "
                "**Add Window**. Repeat as needed and click **Finish** when you're done.\n\n"
                "Overnight times are supported. An end time earlier than the start "
                "time is treated as the following day."
            ),
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        if opener:
            embed.add_field(name="Applicant", value=opener.mention, inline=False)
        windows = _normalize_structured_windows(case.get("availability_windows") or [])
        saved_windows = _format_structured_availability_display(windows, indexed=True)
        embed.add_field(name="Saved Windows", value=saved_windows or "No availability added yet", inline=False)
        draft = case.get("availability_draft") or {}
        if not draft.get("timezone"):
            default_tz = None
            if windows:
                default_tz = windows[-1].get("timezone")
            if default_tz:
                draft["timezone"] = default_tz
                case["availability_draft"] = draft
                self._save()
        draft_days = set(draft.get("days") or [])
        draft_start = draft.get("start")
        draft_end = draft.get("end")
        draft_tz = draft.get("timezone")
        draft_parts: List[str] = []
        if draft_days:
            draft_parts.append(_format_days(draft_days))
        if draft_start is not None and draft_end is not None:
            draft_parts.append(_format_time_range(float(draft_start), float(draft_end)))
        if draft_tz:
            draft_parts.append(format_timezone_display(str(draft_tz)))
        draft_text = " ".join(draft_parts).strip() if draft_parts else "Not set"
        embed.add_field(name="Current Selection", value=draft_text, inline=False)
        return embed

    def _build_availability_confirm_embed(self, case: Dict[str, Any], opener: Optional[discord.Member]) -> discord.Embed:
        # Confirm the final availability in normalized recurring format.
        embed = discord.Embed(
            title="Availability Saved",
            description="Thanks, your availability has been saved.",
            color=discord.Color(DEFAULT_EMBED_COLOR_HEX),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
        if opener:
            embed.add_field(name="Applicant", value=opener.mention, inline=False)
        windows = case.get("availability_structured") or []
        availability = case.get("availability") or ""
        availability_text = _format_structured_availability_display(windows)
        if not availability_text:
            availability_text = _format_availability_display(availability)
        if not availability_text:
            availability_text = "Not provided"
        embed.add_field(name="Availability", value=availability_text, inline=False)
        return embed

    async def _ensure_availability_prompt(
        self,
        channel: discord.TextChannel,
        case: Dict[str, Any],
        opener: Optional[discord.Member],
    ) -> None:
        # Post or update the availability prompt in the ticket channel.
        if channel.id in self._availability_prompt_inflight:
            return
        self._availability_prompt_inflight.add(channel.id)
        try:
            view = AvailabilityPromptView(self, channel.id)
            embed = self._build_availability_prompt_embed(case, opener)
            prompt_id = case.get("availability_prompt_id")
            if prompt_id:
                try:
                    msg = await channel.fetch_message(prompt_id)
                    result = await self.bot.publishing.edit_message(msg, embed=embed, view=view)
                    if not isinstance(result.error, discord.NotFound):
                        return
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    self.logger.exception("Availability prompt update failed: channel_id=%s", channel.id)
                    return
            try:
                msg = await channel.send(embed=embed, view=view)
            except (discord.Forbidden, discord.HTTPException):
                self.logger.exception("Availability prompt send failed: channel_id=%s", channel.id)
                return
            case["availability_prompt_id"] = msg.id
            self._save()
        finally:
            self._availability_prompt_inflight.discard(channel.id)

    async def _update_availability_prompt(self, channel_id: int) -> None:
        case = self._get_case(channel_id)
        if not case:
            return
        prompt_id = case.get("availability_prompt_id")
        if not prompt_id:
            return
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        opener = None
        opener_id = case.get("opener_id")
        if opener_id and channel.guild:
            opener = channel.guild.get_member(opener_id)
        embed = self._build_availability_prompt_embed(case, opener)

        view = AvailabilityPromptView(self, channel_id)
        try:
            msg = await channel.fetch_message(prompt_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        await self.bot.publishing.edit_message(msg, embed=embed, view=view)

    async def _finalize_availability_prompt(self, channel_id: int) -> None:
        # Replace the prompt with a confirmation embed once availability is set.
        case = self._get_case(channel_id)
        if not case:
            return
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        opener = None
        opener_id = case.get("opener_id")
        if opener_id and channel.guild:
            opener = channel.guild.get_member(opener_id)
        embed = self._build_availability_confirm_embed(case, opener)
        prompt_id = case.get("availability_prompt_id")
        if prompt_id:
            try:
                msg = await channel.fetch_message(prompt_id)
                result = await self.bot.publishing.edit_message(msg, embed=embed, view=None)
                if not isinstance(result.error, discord.NotFound):
                    return
            except discord.NotFound:
                pass
            except discord.HTTPException:
                self.logger.exception("Availability prompt finalize failed: channel_id=%s", channel_id)
                return
        msg = await channel.send(embed=embed)
        case["availability_prompt_id"] = msg.id
        self._save()

    async def _clear_availability_prompt(self, channel_id: int) -> None:
        case = self._get_case(channel_id)
        if not case:
            return
        prompt_id = case.get("availability_prompt_id")
        case["availability_prompt_id"] = None
        case["availability_draft"] = {}
        self._save()
        if not prompt_id:
            return
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        try:
            msg = await channel.fetch_message(prompt_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return
        try:
            await msg.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return

    async def _maybe_route_after_availability(self, channel_id: int) -> None:
        case = self._get_case(channel_id)
        if not case or case.get("routing_message_id") or case.get("routing_inflight"):
            return
        channel = self.bot.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return
        ticket_type = case.get("type") or "clan_promo"
        await self.route_ticket(channel, ticket_type)
