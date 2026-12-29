"""Roster posts, page navigation, refreshes and exports."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime
from datetime import timezone as dt_timezone
import logging
import time

import discord

from elbow_helper.infrastructure.discord.file_buttons import add_file_buttons
from elbow_helper.infrastructure.discord.interactions import warn

from .config import REFRESH_COOLDOWN_SECONDS
from .models import Roster
from .services.posts import message_page
from .services.scheduling import due_window


LOGGER = logging.getLogger(__name__)


class RosterPublishingMixin:
    async def post_roster(self, roster_id: int, send,
                          *, interaction: discord.Interaction | None = None,
                          rendered=None):
        async with self._lock(roster_id):
            current = await self.service.get(roster_id)
            if current is None:
                return None
            opened = await self.service.open(current)
            message = (await self.posts.post_interaction_response(opened, interaction)
                       if interaction is not None else
                       await self.posts.post(opened, send, rendered=rendered))
            return opened, message

    async def roster_post_registered(self, roster_id: int, message_id: int) -> bool:
        posts = await asyncio.to_thread(self._repository.list_posts, roster_id)
        return any(post.message_id == message_id for post in posts)

    def roster_post_effect(self, roster: Roster,
                           *, now: datetime | None = None) -> dict[str, object]:
        now = now or datetime.now(dt_timezone.utc)
        if roster.one_off_open_ts is not None and roster.one_off_close_ts is not None:
            key = f"once:{roster.one_off_open_ts}"
            opens = (roster.one_off_open_ts <= int(now.timestamp()) < roster.one_off_close_ts
                     and roster.last_close_cycle_key != key)
            starts_cycle = (opens and (roster.last_open_cycle_key != key
                                       or not roster.active_cycle_id))
        elif roster.schedule_enabled:
            window = due_window(roster, now)
            key = window.cycle_key if window is not None else None
            opens = (window is not None and window.opens_at <= now < window.closes_at
                     and roster.last_close_cycle_key != key)
            starts_cycle = (opens and (roster.last_open_cycle_key != key
                                       or not roster.active_cycle_id))
        else:
            opens = True
            key = None
            starts_cycle = roster.active_cycle_id is None
        return {"opens": bool(opens), "starts_cycle": bool(starts_cycle),
                "clears_signups": bool(starts_cycle),
                "cycle_key": key if opens else None}

    async def preview_roster_post(self, roster: Roster) -> dict[str, object]:
        effect = self.roster_post_effect(roster)
        members = await self.service.list_members(roster)
        if effect["clears_signups"]:
            members = []
        projected = replace(
            roster, status="open" if effect["opens"] else "closed",
            last_open_cycle_key=(effect["cycle_key"]
                                 if effect["starts_cycle"] and effect["cycle_key"]
                                 else roster.last_open_cycle_key),
        )
        first = await self.posts.render(projected, members_override=members)
        pages = [first[0]]
        for page in range(1, first[2]):
            renders = await self.posts.render(
                projected, page=page, members_override=members,
            )
            pages.append(renders[0])
        return {"effect": effect, "rendered": first,
                "pages": tuple(tuple(embeds) for embeds in pages),
                "signature": tuple(tuple(repr(embed.to_dict()) for embed in embeds)
                                   for embeds in pages)}

    async def handle_refresh(self, interaction: discord.Interaction, roster_id: int) -> None:
        status = await self.refresh_roster(roster_id, on_ready=interaction.response.defer)
        if status == "cooldown":
            await warn(interaction, "This roster was just refreshed. Try again in a moment.")
        elif status == "missing":
            await warn(interaction, "That roster no longer exists.")

    async def refresh_roster(self, roster_id: int, *, on_ready=None) -> str:
        """Refresh roster profiles, roles and post for its button and the agent."""
        now = time.monotonic()
        last = self._refresh_times.get(roster_id)
        if last is not None and now - last < REFRESH_COOLDOWN_SECONDS:
            return "cooldown"
        roster = await self.service.get(roster_id)
        if roster is None:
            return "missing"
        if on_ready is not None:
            await on_ready()
        self._refresh_times[roster_id] = now
        members = await self.service.list_members(roster)
        members = await self.profiles.refresh(roster, members)
        for member_id in {row.discord_user_id for row in members}:
            await self._roles.sync(
                roster,
                member_id,
                should_have=True,
            )
        await self.posts.refresh(roster)
        return "complete"

    async def handle_page(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        action: str,
    ) -> None:
        roster = await self.service.get(roster_id)
        if roster is None:
            await warn(interaction, "That roster no longer exists.")
            return
        await interaction.response.defer()
        current_page = message_page(interaction.message, roster.id)
        if action == "first":
            page = 0
        elif action == "previous":
            page = current_page - 1
        elif action == "next":
            page = current_page + 1
        elif action == "last":
            page = None
        else:
            page = current_page
        embeds, page, page_count = await self.posts.render(roster, page)
        await interaction.edit_original_response(
            embeds=embeds,
            view=self.posts.message_view(
                roster,
                page=page,
                page_count=page_count,
            ),
        )

    async def roster_export_plan(self, roster: Roster) -> dict[str, object]:
        members = await self.service.list_members(roster)
        timestamp = datetime.now(dt_timezone.utc).strftime("%Y%m%d-%H%M%S")
        return {
            "roster": roster, "timestamp": timestamp,
            "workbook_name": self.publisher.workbook_name(roster.name, timestamp),
            "accounts": tuple(sorted((row.player_tag, row.discord_user_id)
                                     for row in members)),
        }

    async def export_roster(self, roster: Roster,
                            *, timestamp: str | None = None):
        if timestamp is None:
            return await self.publisher.export(roster)
        return await self.publisher.export(roster, timestamp=timestamp)

    async def deliver_roster_export(self, report) -> tuple[str | None, bytes | None]:
        try:
            if report.google_link:
                return report.google_link, None
            data = await asyncio.to_thread(report.workbook_path.read_bytes)
            return None, data
        finally:
            await self.publisher.discard(report)

    async def _send_roster_export(
        self,
        interaction: discord.Interaction,
        roster: Roster,
    ) -> None:
        try:
            report, warning = await self.export_roster(roster)
        except (OSError, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Roster export failed roster_id=%s", roster.id)
            await interaction.edit_original_response(
                content="I couldn't create the roster spreadsheet.",
                view=None,
            )
            return
        if report is None:
            await interaction.edit_original_response(
                content=warning or "I couldn't create the roster spreadsheet.",
                view=None,
            )
            return

        delivered = False
        try:
            view = discord.ui.View(timeout=None)
            if add_file_buttons(view, google_link=report.google_link):
                await interaction.edit_original_response(
                    content=f"Exported **{roster.name}**.",
                    view=view,
                )
                delivered = True
                return

            lines = [f"Exported **{roster.name}**."]
            if report.google_warning:
                lines.append(report.google_warning)
            attachment = discord.File(
                str(report.workbook_path),
                filename=report.workbook_name,
            )
            try:
                message = await interaction.edit_original_response(
                    content="\n".join(lines),
                    attachments=[attachment],
                    view=None,
                )
            finally:
                attachment.close()
            delivered = bool(message.attachments)
            if message.attachments:
                add_file_buttons(view, attachment_url=message.attachments[0].url)
                await message.edit(view=view)
            else:
                await message.edit(
                    content="I couldn't deliver the roster spreadsheet.",
                    view=None,
                )
        finally:
            if delivered:
                await self.publisher.discard(report)
