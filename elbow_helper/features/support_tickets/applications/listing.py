"""Private application lists and detail navigation."""

from __future__ import annotations

import logging
import time

import discord

from elbow_helper.configuration.channels import SENATE_CHANNEL, TOWN_SQUARE_CHANNEL
from elbow_helper.configuration.roles import CORE
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.interactions import warn

from .access import CASE_KINDS, REVIEW_STAGES, SCOPES, Refuse
from .presentation import _detail_embed, _embed, _field, _long, _own_embed, _show, _state_lines
from .reminders import ESCALATE_AFTER
from .roles import CWL, LEADERSHIP, TRACKS, _ids, can_decide

LOGGER = logging.getLogger(__name__)
from . import panels
from .views import MAX_OPTIONS, ChooseView, DetailView, FindMentorView, _add_import


class ApplicationListMixin:
    async def dev_list(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            guild, actor = self._actor(interaction)
            scope = SCOPES.get(interaction.channel_id)
            if scope is None:
                raise Refuse("This isn't available here.")
            if scope == "senate" and not can_decide(actor):
                raise Refuse("Only Core can review these applications.")
            rows = await self.development.list()
        except Refuse as error:
            await warn(interaction, str(error))
            return
        own, shown = [], []
        for row in rows:
            if self._seen(guild, actor, row, scope):
                (own if row["applicant"] == actor.id else shown).append(row)
        shown.sort(key=lambda row: row["created"])
        ids = _ids(actor)
        core = scope != "senate" and bool(ids & CORE)
        title = {"co": "Applications", "town": "Internships", "senate": "Reviews"}[scope]
        if scope == "town":
            # A role with no ticket is a private choice, never a record until the intern asks for help.
            recorded = {row["kind"] for row in rows if row["applicant"] == actor.id}
            own.extend(
                {"key": f"role:{kind}", "kind": kind, "stage": "legacy"}
                for kind, track in TRACKS.items() if track.intern in ids and kind not in recorded
            )
        if not own and not shown:
            empty = "No applications waiting for review." if scope == "senate" else "No applications right now."
            if scope == "town" and not core:
                areas = [track.label for track in TRACKS.values() if ids & {track.full, track.main}]
                if areas:
                    empty = f"No applications for your specialisations right now ({', '.join(areas)})."
            if core:
                await _show(interaction, _embed("Applications", empty, crest=False), ChooseView(self, [], True))
            else:
                await interaction.followup.send(empty, ephemeral=True)
            return
        if own:
            await self._choices(interaction, guild, own, "Your Internships", core and not shown, own=True)
        if shown:
            await self._choices(interaction, guild, shown, title, core)

    async def _choices(self, interaction, guild, rows, title, core, *, own=False):
        if len(rows) == 1:
            await self.dev_open(interaction, rows[0]["key"], include_import=core)
            return
        blank, _ = await self._icons()
        indent = f"\n{blank} " if blank else "\n"
        for start in range(0, len(rows), MAX_OPTIONS):
            options = []
            prompt = "Choose an internship to see your progress." if own else "Choose an application to see the next step."
            card = _embed(title, prompt, member=interaction.user if own else None)
            chunk = rows[start:start + MAX_OPTIONS]
            for row in chunk:
                kind = row["kind"]
                role = {LEADERSHIP: "Leadership", CWL: "CWL Helper"}.get(kind) or TRACKS[kind].label
                if own:
                    label = role
                    status = ["Ask for help"] if row["stage"] == "legacy" else _state_lines(row)
                    value = "🎓 " + indent.join(status)
                else:
                    member = guild.get_member(row["applicant"])
                    name = member.display_name if member else f"Member {row['applicant']}"
                    label = f"{name} · {role}"
                    value = indent.join([f"👤 <@{row['applicant']}>", *_state_lines(row)])
                _field(card, role, value)
                options.append(discord.SelectOption(label=label[:100], value=row["key"]))
            await _show(interaction, card, ChooseView(self, options, core and start == 0, own=own))

    async def dev_find_mentor(self, interaction: discord.Interaction, kind: str) -> None:
        """Record an existing intern's own internship so a mentor can take it. Only the intern's own press does this."""
        await interaction.response.defer(ephemeral=True)
        try:
            guild, actor = self._actor(interaction)
            if interaction.channel_id != TOWN_SQUARE_CHANNEL or kind not in TRACKS:
                raise Refuse("This isn't available here.")
            live = await guild.fetch_member(actor.id)
            async with self._dev_lock:
                rows = await self.development.list()
                if TRACKS[kind].intern not in _ids(live):
                    raise Refuse(f"You don't have the {TRACKS[kind].label} intern role.")
                if any(row["applicant"] == actor.id and row["kind"] == kind for row in rows):
                    raise Refuse("You're already on the list.")
                now = int(time.time())
                row = {
                    "key": f"existing:{actor.id}:{kind}", "channel": 0, "applicant": actor.id, "kind": kind,
                    "stage": "intern", "handler": 0, "due": now + ESCALATE_AFTER, "created": now,
                    "notice": 0, "reminded": 0, "rev": 0,
                }
                await self.development.save(row)
                row = await self._sync_notice(row)
            await self._show_detail(interaction, guild, actor, row)
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not record an internship", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def dev_open(self, interaction: discord.Interaction, key: str, *, include_import=False) -> None:
        if interaction.guild is None:
            await self.dev_open_dm(interaction, key, interaction.user.id)
            return
        try:
            guild, actor = self._actor(interaction)
            scope = SCOPES.get(interaction.channel_id)
            if key.startswith("role:"):
                kind = key.removeprefix("role:")
                if scope != "town" or kind not in TRACKS or TRACKS[kind].intern not in _ids(actor):
                    raise Refuse("That internship isn't available any more.")
                rows = await self.development.list()
                if any(row["applicant"] == actor.id and row["kind"] == kind for row in rows):
                    raise Refuse("This internship has changed. Press **Internships** again.")
                card = _embed(f"Your {TRACKS[kind].label} internship", member=actor)
                _field(card, "Already working with someone?", "🤝 Keep working together.\n​")
                blank, _ = await self._icons()
                _field(card, "Need help?", _long("🎓", "Press **Ask for help** to find someone to work with.", blank))
                view = FindMentorView(self, kind)
                if include_import and _ids(actor) & CORE:
                    _add_import(view, self)
                await _show(interaction, card, view)
                return
            row = await self._row(key)
            if row is None or scope is None or not self._seen(guild, actor, row, scope):
                raise Refuse("That isn't available any more. Open the list again.")
            await self._show_detail(interaction, guild, actor, row, include_import=include_import)
        except discord.HTTPException:
            LOGGER.warning("Could not open a follow-up", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")
        except Refuse as error:
            await warn(interaction, str(error))

    async def _show_detail(self, interaction, guild, actor, row, *, include_import=False) -> None:
        own = actor.id == row["applicant"]
        actions = self._can(guild, row, actor)
        blank, clock = await self._icons()
        member = guild.get_member(row["applicant"])
        if row["kind"] in CASE_KINDS:
            channel = self._ticket(guild, row["channel"], actor)
            ticket_url = channel.jump_url if channel is not None else None
            if row["stage"] in REVIEW_STAGES and interaction.channel_id != SENATE_CHANNEL:
                actions -= {"decide", "return_proposal"}
            view = panels.CaseView(self, row, actions, ticket_url)
            if include_import and _ids(actor) & CORE:
                _add_import(view, self)
            private = not own and (row["handler"] == actor.id or can_decide(actor))
            await _show(interaction, panels.case_embed(
                row, member, blank, clock, private=private, is_handler=row["handler"] == actor.id,
                ticket_url=ticket_url, actions=actions,
            ), view)
            return
        links = []
        if row["stage"] in ("open", "claimed"):
            channel = self._open_ticket(guild, row, actor)
            if channel is not None:
                async for first in channel.history(limit=1, oldest_first=True):
                    links.append(("Ticket", first.jump_url))
        view = DetailView(self, row, actions, links, own=own)
        if include_import and _ids(actor) & CORE:
            _add_import(view, self)
        if own:
            embed = _own_embed(row, actor, blank, clock)
        else:
            reviewer = row["handler"] == actor.id or bool(actions & {"sendback", "approve"})
            embed = _detail_embed(row, member, blank, clock, review_notes=reviewer)
        await _show(interaction, embed, view)

    async def _icons(self) -> tuple[str | None, str | None]:
        """The bot's blank emoji (aligns wrapped lines) and Clock emoji, each None when it has none."""
        if not callable(getattr(self.bot, "fetch_application_emojis", None)):
            return None, None
        catalog = await get_application_emoji_provider(self.bot).get(required_names=("blank", "Clock"))
        return catalog.get("blank"), catalog.get("Clock")
