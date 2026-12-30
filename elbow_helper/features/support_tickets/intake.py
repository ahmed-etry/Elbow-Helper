"""Open private tickets from the public panels and start the appropriate workflow."""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone

import discord

from elbow_helper.configuration.channels import (
    CLAN_STRUCTURE_CHANNEL,
    EXAMINATION_TICKET_CATEGORY,
    GET_STARTED_CHANNEL,
    RECRUITMENT_TICKET_CATEGORY,
    SUPPORT_TICKET_CATEGORY,
)
from elbow_helper.configuration.roles import (
    CO_LEADER_ROLE_ID,
    CORE,
    CORE_LEADERSHIP_ROLE_ID,
    EXAMINERS,
    LEAD,
    LEAD_PLUS,
    RECRUITERS,
)
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.configuration.tickets import (
    ANSWER_END, ANSWER_START, PLAY_STYLE_FIELD, PROMOTION_TICKET_TYPES, TICKET_OPEN,
    recruitment_prefix, support_ticket_name,
)
from elbow_helper.data.events import finish_on_cancel

from .applications.access import CASE_KINDS
from .applications.intake import Facts, facts_from_starter
from .applications.roles import CWL, LEADERSHIP, TRACKS
from .config import TICKET_TOOL_ID, TICKET_TYPES
from .panels import BUTTONS, RecruitmentCloseView

LOGGER = logging.getLogger(__name__)
APPLICATIONS = CASE_KINDS | TRACKS.keys()


def _destination(kind):
    if kind == "join":
        return "recruitment", RECRUITMENT_TICKET_CATEGORY, "Recruitment"
    if kind in PROMOTION_TICKET_TYPES:
        return "examination", EXAMINATION_TICKET_CATEGORY, "Examination"
    return "panel", SUPPORT_TICKET_CATEGORY, None


@dataclass(frozen=True, slots=True)
class TicketTeam:
    """Support staff, opening mentions and additional roles with channel access."""

    support: frozenset[int]
    notify: tuple[int, ...] = ()
    additional: frozenset[int] = frozenset()


def ticket_team(kind: str) -> TicketTeam:
    if kind == "join":
        recruiter = TRACKS["recruiter"]
        return TicketTeam(LEAD | RECRUITERS, (recruiter.main, recruiter.full, recruiter.intern))
    if kind in PROMOTION_TICKET_TYPES:
        return TicketTeam(LEAD_PLUS | EXAMINERS)
    if kind in TRACKS:
        track = TRACKS[kind]
        staff = CORE if kind == "orator" else LEAD | CORE
        return TicketTeam(staff | {track.full, track.main}, (track.full, track.main))
    if kind == LEADERSHIP:
        return TicketTeam(LEAD, (CORE_LEADERSHIP_ROLE_ID, CO_LEADER_ROLE_ID), additional=CORE)
    if kind == CWL:
        return TicketTeam(LEAD | CORE, (CO_LEADER_ROLE_ID,))
    return TicketTeam(LEAD, (CO_LEADER_ROLE_ID,))


def _overwrites(guild, owner, kind):
    team = ticket_team(kind)
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True,
            embed_links=True, attach_files=True, manage_channels=True,
        ),
        owner: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
    }
    for role_id in team.support | team.additional:
        role = guild.get_role(role_id)
        if role is None:
            raise RuntimeError(f"Missing ticket role {role_id}")
        access = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        if role_id in team.support:
            if kind in PROMOTION_TICKET_TYPES:
                access.update(manage_channels=True, manage_messages=True, manage_threads=True)
            elif kind == "join":
                access.manage_channels = True
        overwrites[role] = access
    return overwrites, [guild.get_role(role_id) for role_id in team.notify]


def _ticket_name(kind: str, owner: discord.Member) -> str:
    if kind == "join":
        return recruitment_prefix(TICKET_OPEN) + owner.name
    key = "intern" if kind in TRACKS else "join_leadership" if kind == LEADERSHIP else kind
    return support_ticket_name(TICKET_TYPES[key], owner.name)


def _welcome(owner, kind, roles):
    member = owner.mention
    contacts = [role.mention for role in roles]
    if kind == "join":
        main, recruiter, intern = contacts
        return (
            f"{member} Welcome, **{main}** **{recruiter}** {intern} will be with you soon "
            "to assist you with joining our clan family.",
            "You can expect a response within the next 24 hours.\n\n"
            f"In the meantime, please link your account in <#{GET_STARTED_CHANNEL}> if you haven't already.",
        )
    if kind in PROMOTION_TICKET_TYPES:
        promotion = PROMOTION_TICKET_TYPES[kind]["title"].lower()
        return (
            f"{member} Welcome! We will soon check with you regarding your {promotion}!",
            "Your guided walkthrough will start right below." if kind == "clan_promo" else None,
        )
    if kind == LEADERSHIP:
        core, co = contacts
        return (
            f"Thanks for your interest in joining our leadership {member}!\n{core} **{co}** will assist you.",
            f"If you haven't already, feel free to check out the internships in <#{CLAN_STRUCTURE_CHANNEL}>. "
            "They're a great way to get to know the team, ease into the responsibilities and gradually "
            "work your way up. :)",
        )
    if kind == CWL:
        return (
            f"Thanks for your interest in helping out with CWL {member}!\n|| {contacts[0]} ||",
            "One of our team members will be with you shortly to discuss how you can get involved "
            "and answer any questions you have.",
        )
    if kind in TRACKS:
        full, main = contacts
        return (
            f"{member} Welcome, **{full}** **{main}** will be with you soon to assist you with the internship process.",
            None,
        )
    return f"{member} Welcome, a **{contacts[0]}** will be with you soon to help you with your question.", None


def _opening_embeds(kind, guidance, pace, answers):
    if kind == "question":
        (question, answer), = answers.items()
        if "```" not in answer:
            answer = f"{ANSWER_START}{answer}{ANSWER_END}"
        return [
            discord.Embed(description="You will receive a response in the next 24h.", color=0x1EC45C),
            discord.Embed(description=f"**{question}** {answer}"),
        ]

    if kind == "join":
        form = discord.Embed(title="Clan Application", color=DEFAULT_EMBED_COLOR_HEX)
        answers = {PLAY_STYLE_FIELD: pace, **answers}
    else:
        title = {
            LEADERSHIP: "Leadership Application",
            CWL: "CWL Helper Application",
        }.get(kind, BUTTONS[kind][0])
        if kind in TRACKS:
            title += " Application"
        form = discord.Embed(title=title, description=guidance, color=DEFAULT_EMBED_COLOR_HEX)
    for question, answer in answers.items():
        if "```" not in answer:
            boxed = f"{ANSWER_START}{answer}{ANSWER_END}"
            if len(boxed) <= 1024:
                answer = boxed
        form.add_field(name=question, value=answer, inline=False)
    if kind == "join":
        return [discord.Embed(description=guidance, color=0x1EC45C), form]
    return [form]


def _opening(cog, owner, kind, pace, answers, roles):
    content, guidance = _welcome(owner, kind, roles)
    return {
        "content": content,
        "embeds": _opening_embeds(kind, guidance, pace, answers),
        "view": RecruitmentCloseView(cog) if kind == "join" else cog.build_close_view(),
        "allowed_mentions": discord.AllowedMentions(users=[owner], roles=roles, everyone=False),
    }


async def _unregistered_ticket(category, owner, kind, registered):
    """Cover existing Ticket Tool channels and an interrupted Discord create."""
    for channel in category.text_channels:
        if str(channel.id) in registered:
            continue
        if not channel.overwrites_for(owner).view_channel or not channel.permissions_for(owner).send_messages:
            continue
        if channel.topic == _topic(owner, kind):
            return channel
        async for message in channel.history(limit=1, oldest_first=True):
            if message.author.id != TICKET_TOOL_ID or owner.id not in message.raw_mentions:
                continue
            if kind == "join":
                return channel
            if kind in APPLICATIONS:
                facts = facts_from_starter(message)
                if facts and facts.kind == kind:
                    return channel
            elif TICKET_TYPES[kind]["trigger"] in message.content.casefold():
                return channel
    return None


def _topic(owner, kind):
    return f"{BUTTONS[kind][0]} · {owner.mention}"


class PanelIntakeMixin:
    def _option_lock(self, owner_id, kind):
        return self._intake_locks.setdefault((owner_id, kind), asyncio.Lock())

    async def _existing_ticket(self, category, owner, kind):
        for key, info in tuple(self.ticket_state.state.items()):
            if (info.get("owner") != owner.id or info.get("kind") != kind
                    or info.get("_status", "open") != "open"):
                continue
            channel = category.guild.get_channel(int(key))
            if channel is None:
                try:
                    channel = await category.guild.fetch_channel(int(key))
                except discord.NotFound:
                    await self.ticket_state.channel_deleted(int(key))
                    continue
            return channel
        return await _unregistered_ticket(category, owner, kind, self.ticket_state.state)

    async def open_panel_ticket(self, interaction, kind, pace, answers):
        guild, owner = interaction.guild, interaction.user
        source, category_id, workflow_name = _destination(kind)
        category = guild.get_channel(category_id)
        workflow = self.bot.get_cog(workflow_name) if workflow_name else None
        if not isinstance(category, discord.CategoryChannel) or (workflow_name and workflow is None):
            await interaction.edit_original_response(content="I couldn’t open this ticket. Please contact leadership.")
            return
        lock = self._option_lock(owner.id, kind)
        async with lock, self._dev_lock if kind in APPLICATIONS else nullcontext():
            existing = await self._existing_ticket(category, owner, kind)
            if existing is not None:
                text = (f"You already have a ticket open in {existing.mention}."
                        if existing.permissions_for(owner).view_channel else "You already have a ticket open.")
                await interaction.edit_original_response(content=text)
                return
            if kind in APPLICATIONS and await self.native_guidance_issue(kind, owner):
                await interaction.edit_original_response(
                    content="You already have this role or an application for it.",
                )
                return

            channel, starter = await finish_on_cancel(
                self._create_panel_ticket(category, owner, kind, source, pace, answers)
            )
            if kind in APPLICATIONS:
                await self._start_panel_workflow(channel, starter, kind, owner.id)

        try:
            await interaction.edit_original_response(content=f"Your ticket is ready in {channel.mention}.")
        except discord.HTTPException:
            LOGGER.warning("Could not return the link to ticket %s", channel.id)
        if workflow is not None:
            await self._start_panel_workflow(channel, starter, kind, owner.id)

    async def _create_panel_ticket(self, category, owner, kind, source, pace, answers):
        guild = category.guild
        overwrites, roles = _overwrites(guild, owner, kind)
        opening = _opening(self, owner, kind, pace, answers, roles)
        channel = await guild.create_text_channel(
            _ticket_name(kind, owner), category=category, topic=_topic(owner, kind), overwrites=overwrites,
        )
        try:
            registration = {
                "owner": owner.id, "source": source, "kind": kind, "panel": BUTTONS[kind][0],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "_intake_pending": kind in APPLICATIONS or source != "panel",
            }
            if kind == "join":
                registration["_application"] = {
                    "play_style": pace,
                    "answers": [{"question": question, "answer": answer} for question, answer in answers.items()],
                }
            saved = await self.ticket_state.register(channel.id, registration, actor_id=owner.id, via="button")
            if not saved:
                raise RuntimeError("Ticket registration already exists")
            starter = await channel.send(**opening)
        except Exception:
            try:
                await self.ticket_state.delete_channel(channel, actor_id=owner.id)
            except discord.HTTPException:
                LOGGER.exception("Incomplete ticket %s could not be removed", channel.id)
            raise
        return channel, starter

    async def _start_panel_workflow(self, channel, starter, kind, owner_id):
        try:
            if kind in APPLICATIONS:
                if await self._row(str(channel.id)) is None:
                    row = await self._create(channel, Facts(kind, owner_id))
                    if row is None:
                        LOGGER.warning("No application created for ticket %s", channel.id)
                        return
            else:
                workflow = self.bot.get_cog(_destination(kind)[2])
                if workflow is None:
                    return
                if kind == "join":
                    info = self.ticket_state.registration(channel.id)
                    if not info or not info.get("_intake_pending"):
                        return
                    await workflow.start_native_ticket(channel, starter, application=info.get("_application"))
                else:
                    await workflow.start_native_ticket(channel, starter)
            await self.ticket_state.finish_intake(channel.id)
        except Exception:
            # Keep the submitted answers and pending handoff if a workflow is unavailable.
            LOGGER.exception("Could not start %s workflow for ticket %s", kind, channel.id)

    async def resume_panel_intake(self):
        for key, info in tuple(self.ticket_state.state.items()):
            if not info.get("_intake_pending") or info.get("_status", "open") != "open":
                continue
            kind = info["kind"]
            channel = self.bot.get_channel(int(key))
            if channel is None or channel.category_id != _destination(kind)[1]:
                continue
            try:
                async with self._dev_lock if kind in APPLICATIONS else nullcontext():
                    async for message in channel.history(limit=10, oldest_first=True):
                        if (message.author.id == self.bot.user.id and info["owner"] in message.raw_mentions
                                and (info.get("_application") or message.embeds)):
                            await self._start_panel_workflow(channel, message, kind, info["owner"])
                            break
            except discord.HTTPException:
                LOGGER.exception("Could not read the opener for ticket %s", channel.id)
