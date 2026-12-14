"""Opt-in import of existing Support tickets."""

from __future__ import annotations

import logging
import re

import discord

from elbow_helper.configuration.roles import CORE
from elbow_helper.infrastructure.discord.interactions import warn

from .access import CASE_KINDS, DONE_STAGES, Refuse, _already_in_role, _ids, _label, _owner_can_write
from .intake import Facts, facts_from_starter
from .presentation import _embed, _show
from .views import ConfirmView

LOGGER = logging.getLogger(__name__)
MAX_IMPORT = 10


class ApplicationImportMixin:
    async def _import_check(self, guild: discord.Guild, actor: discord.Member, text: str):
        found, problems = [], []
        tracked = await self.development.list()
        known = {row["key"] for row in tracked}
        applications = {Facts(row["kind"], row["applicant"]) for row in tracked if row["stage"] not in DONE_STAGES}
        ids = dict.fromkeys(re.findall(r"\d{15,20}", text))
        if len(ids) > MAX_IMPORT:
            raise Refuse(f"Import up to {MAX_IMPORT} tickets at a time.")
        for raw in ids:
            channel = guild.get_channel(int(raw))
            if self._ticket(guild, int(raw), actor) is None:
                problems.append(f"{raw}: not a support ticket you can use")
            elif raw in known:
                problems.append(f"{channel.mention}: already followed")
            else:
                facts = None
                async for message in channel.history(limit=30, oldest_first=True):
                    facts = facts_from_starter(message)
                    if facts is not None:
                        break
                applicant = None
                if facts:
                    if facts.kind in CASE_KINDS:
                        try:
                            applicant = await guild.fetch_member(facts.applicant)
                        except discord.NotFound:
                            pass
                    else:
                        applicant = guild.get_member(facts.applicant)
                if facts is None or facts.applicant == actor.id or not _owner_can_write(channel, applicant):
                    problems.append(f"{channel.mention}: can't be followed")
                elif facts.kind in CASE_KINDS and _already_in_role(facts.kind, applicant):
                    problems.append(f"{channel.mention}: already has the role")
                elif facts in applications:
                    problems.append(f"{channel.mention}: already following this application")
                else:
                    applications.add(facts)
                    found.append((channel, facts))
        return found, problems

    async def dev_import_ask(self, interaction: discord.Interaction, text: str) -> None:
        try:
            guild, actor = self._actor(interaction)
            actor = await guild.fetch_member(actor.id)
            if not _ids(actor) & CORE:
                raise Refuse("Only Core can import tickets.")
            found, problems = await self._import_check(guild, actor, text)

            async def run(confirm_interaction):
                await self._import_run(confirm_interaction, " ".join(str(channel.id) for channel, _ in found))
            lines = [f"{channel.mention} · {_label(facts.kind)}" for channel, facts in found]
            body = "\n".join(lines + problems) or "Nothing to import."
            view = ConfirmView(actor.id, run) if found else None
            await _show(interaction, _embed("Import tickets", body[:4000], crest=False), view)
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not check tickets to import", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def _import_run(self, interaction: discord.Interaction, text: str) -> None:
        try:
            guild, actor = self._actor(interaction)
            actor = await guild.fetch_member(actor.id)
            if not _ids(actor) & CORE:
                raise Refuse("Only Core can import tickets.")
            async with self._dev_lock:
                found, _ = await self._import_check(guild, actor, text)
                count = 0
                for channel, facts in found:
                    if await self._create(channel, facts) is not None:
                        count += 1
            await _show(interaction, _embed("Import tickets", f"Following {count} ticket{'s' if count != 1 else ''}.", crest=False))
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not import tickets", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")
