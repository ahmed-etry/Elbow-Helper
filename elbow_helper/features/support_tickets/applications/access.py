"""Application visibility, permissions and safe actor checks."""

from __future__ import annotations

import logging

import discord

from elbow_helper.configuration.channels import (
    CO_ROOM_CHANNEL,
    SENATE_CHANNEL,
    SUPPORT_TICKET_CATEGORY,
    TOWN_SQUARE_CHANNEL,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import CO_APPLICANT_ROLE_ID, CORE, HELPER_CWL_BASE_ROLE_ID, LEAD
from elbow_helper.infrastructure.discord.interactions import warn

from .roles import APPROVERS, CWL, LEADERSHIP, TRACKS, _ids, can_accept_helper, can_decide, helpers

LOGGER = logging.getLogger(__name__)

SCOPES = {TOWN_SQUARE_CHANNEL: "town", CO_ROOM_CHANNEL: "co", SENATE_CHANNEL: "senate"}
REVIEW_STAGES = frozenset(("proposal", "appointment"))
DONE_STAGES = frozenset(("accepted", "finished"))
CASE_KINDS = frozenset((LEADERSHIP, CWL))


class Refuse(ValueError):
    """A safe, member-readable reason an action can't go ahead."""


def _label(kind: str) -> str:
    if kind == LEADERSHIP:
        return "Leadership application"
    if kind == CWL:
        return "CWL Helper application"
    return f"{TRACKS[kind].label} internship"


def _home(kind: str) -> int:
    return CO_ROOM_CHANNEL if kind in CASE_KINDS else TOWN_SQUARE_CHANNEL


def _needs_ticket(row: dict) -> bool:
    """Keep the initial proposal available if Core sends it back after the ticket closes."""
    return row["stage"] in ("open", "claimed") and not (row["kind"] == LEADERSHIP and row.get("clan"))


def _already_in_role(kind: str, member: discord.Member | None) -> bool:
    if member is None:
        return False
    return bool(_ids(member) & ({HELPER_CWL_BASE_ROLE_ID} if kind == CWL else LEAD | CORE))


def _candidacy_ended(row: dict, member: discord.Member) -> bool:
    return row["stage"] in ("candidate", "appointment") and CO_APPLICANT_ROLE_ID not in _ids(member)


def _can_post(channel: discord.TextChannel, member: discord.Member) -> bool:
    permissions = channel.permissions_for(member)
    return permissions.view_channel and permissions.read_message_history and permissions.send_messages


def _owner_can_write(channel: discord.TextChannel, owner: discord.Member | None) -> bool:
    """False once the applicant has left or the ticket was closed on them."""
    return owner is not None and channel.permissions_for(owner).send_messages


def _allowed(row: dict, actor: discord.Member, approvable: bool) -> set[str]:
    kind, stage, handler = row["kind"], row["stage"], row["handler"]
    ids = _ids(actor)
    if actor.id == row["applicant"]:
        return {"review"} if stage == "intern" and handler else set()
    helper, core, lead = bool(ids & helpers(kind)), bool(ids & CORE), bool(ids & APPROVERS)
    volunteer = bool(ids & APPROVERS)
    mine = handler == actor.id and (helper or (kind not in CASE_KINDS and volunteer))
    if kind in CASE_KINDS:
        if stage == "open" and helper:
            return {"claim"}
        if stage == "claimed":
            out = {"handback", "decline"} if mine or core else set()
            if mine:
                out.add("remind")
                if kind == LEADERSHIP:
                    out.add("propose")
                elif can_accept_helper(actor):
                    out.add("accept_helper")
            return out
        if stage == "candidate":
            if not handler:
                return {"take_candidate"} if helper else set()
            out = {"handback"} if mine or core else set()
            if mine:
                out.update(("extend_candidate", "request_appointment"))
            return out
        if stage in REVIEW_STAGES and can_decide(actor):
            return {"decide", "return_proposal"}
        return set()
    out: set[str] = set()
    if (helper or volunteer) and stage == "open":
        out.add("claim")
    if (helper or volunteer) and stage == "intern" and not handler:
        track = TRACKS[kind]
        if volunteer and not ids & {track.full, track.main}:
            out.add("claim")
        else:
            out.add("mentor")
    if stage == "claimed" and (mine or core):
        out |= {"handback", "decline"}
    if stage == "claimed" and mine:
        out.add("remind")
        out.add("start")
    if stage == "intern":
        if handler and (mine or core):
            out.add("handback")
        if mine:
            out.add("extend")
            if not row.get("task"):
                out.add("mentor")
        if mine and not approvable:
            out.add("request")
        if (mine or core) and approvable:
            out.add("approve")
    if stage == "requested" and lead:
        out.add("sendback")
        if approvable:
            out.add("approve")
    if stage in ("intern", "requested") and (mine or core):
        out.add("end")
    return out


def _visible(row: dict, actor: discord.Member, scope: str) -> bool:
    """Whether the row belongs in this person's list for the room they pressed the button in."""
    kind, stage = row["kind"], row["stage"]
    ids = _ids(actor)
    if stage in DONE_STAGES:
        return False
    if stage in REVIEW_STAGES:
        if scope == "senate":
            return can_decide(actor)
        return scope == "co" and row["handler"] == actor.id and bool(ids & helpers(kind))
    if scope == "senate":
        return False
    if kind in CASE_KINDS:
        if scope != "co" or not ids & helpers(kind):
            return False
        return stage != "candidate" or not row["handler"] or row["handler"] == actor.id or can_decide(actor)
    volunteer = bool(ids & APPROVERS)
    specialist = bool(ids & {TRACKS[kind].full, TRACKS[kind].main})
    unassigned = stage == "open" or (stage == "intern" and not row["handler"])
    if scope in ("town", "co") and row["handler"] == actor.id and ids & (helpers(kind) | APPROVERS):
        return True
    if scope == "town":
        return bool(ids & helpers(kind)) or (volunteer and unassigned)
    if not ids & APPROVERS:
        return False
    if stage == "requested":
        return True
    return row["reminded"] == 2 and unassigned and (specialist or volunteer)


class ApplicationAccessMixin:
    def _actor(self, interaction: discord.Interaction):
        guild, user = interaction.guild, interaction.user
        if guild is None:
            guild = interaction.client.get_guild(GUILD_ID)
            if guild is not None:
                user = guild.get_member(interaction.user.id) or user
        if guild is None or guild.id != GUILD_ID or guild.me is None or not (
            isinstance(user, discord.Member) or interaction.guild is None and isinstance(user, discord.User)
        ):
            raise Refuse("This isn't available here.")
        return guild, user

    async def dev_open_dm(self, interaction: discord.Interaction, key: str, recipient_id: int) -> None:
        try:
            guild = self.bot.get_guild(GUILD_ID)
            if guild is None or interaction.guild is not None or interaction.user.id != recipient_id:
                raise Refuse("That isn't available any more. Open the list again.")
            actor = guild.get_member(recipient_id)
            if actor is None:
                actor = await guild.fetch_member(recipient_id)
            row = await self._row(key)
            if row is None:
                raise Refuse("That isn't available any more. Open the list again.")
            if not self._dm_application_visible(guild, actor, row):
                raise Refuse("That isn't available any more. Open the list again.")
            await self._show_detail(interaction, guild, actor, row)
        except Refuse as error:
            await warn(interaction, str(error))
        except discord.NotFound:
            await warn(interaction, "That isn't available any more. Open the list again.")
        except discord.HTTPException:
            LOGGER.warning("Could not open a follow-up from DM", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def dev_open_notice(self, interaction: discord.Interaction, notice_id: int, recipient_id: int) -> None:
        try:
            guild = self.bot.get_guild(GUILD_ID)
            if (
                guild is None or interaction.guild is None or interaction.guild.id != GUILD_ID
                or interaction.user.id != recipient_id or interaction.message is None
                or interaction.message.id != notice_id
            ):
                raise Refuse("That isn't available any more. Open the list again.")
            actor = guild.get_member(recipient_id)
            if actor is None:
                actor = await guild.fetch_member(recipient_id)
            row = next((item for item in await self.development.list() if item["notice"] == notice_id), None)
            if (
                row is None or row["handler"] != recipient_id
                or interaction.channel_id != _home(row["kind"])
                or not self._dm_application_visible(guild, actor, row)
            ):
                raise Refuse("That isn't available any more. Open the list again.")
            await self._show_detail(interaction, guild, actor, row)
        except Refuse as error:
            await warn(interaction, str(error))
        except discord.NotFound:
            await warn(interaction, "That isn't available any more. Open the list again.")
        except discord.HTTPException:
            LOGGER.warning("Could not open a follow-up from room notice", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    def _ticket(self, guild: discord.Guild, channel_id: int, actor: discord.Member):
        """A support ticket channel if the person and the bot can both use it."""
        channel = guild.get_channel(channel_id)
        if (
            not isinstance(channel, discord.TextChannel) or channel.category_id != SUPPORT_TICKET_CATEGORY
            or not _can_post(channel, actor) or not _can_post(channel, guild.me)
        ):
            return None
        return channel

    def _seen(self, guild, actor, row, scope) -> bool:
        if actor.id == row["applicant"]:
            return scope == "town" and row["kind"] in TRACKS and row["stage"] in ("intern", "requested")
        if not _visible(row, actor, scope):
            return False
        return not _needs_ticket(row) or self._open_ticket(guild, row, actor) is not None

    def _dm_application_visible(self, guild, actor, row) -> bool:
        if (
            row["handler"] != actor.id or row["stage"] not in ("claimed", "candidate", "intern")
            or not _ids(actor) & (helpers(row["kind"]) | APPROVERS)
        ):
            return False
        room = guild.get_channel(_home(row["kind"]))
        if not isinstance(room, discord.TextChannel):
            return False
        permissions = room.permissions_for(actor)
        if not permissions.view_channel or not permissions.read_message_history:
            return False
        scope = "co" if row["kind"] in CASE_KINDS else "town"
        return self._seen(guild, actor, row, scope)

    def _open_ticket(self, guild: discord.Guild, row: dict, actor: discord.Member, applicant=None):
        """The ticket if the person and the bot can use it and it is still open to the applicant."""
        applicant = applicant or guild.get_member(row["applicant"])
        channel = guild.get_channel(row["channel"])
        if (
            not isinstance(channel, discord.TextChannel) or channel.category_id != SUPPORT_TICKET_CATEGORY
            or not _can_post(channel, actor) or guild.me is None or not _can_post(channel, guild.me)
            or not _owner_can_write(channel, applicant)
        ):
            return None
        return channel

    def _can(self, guild: discord.Guild, row: dict, actor: discord.Member) -> set[str]:
        """What this person may do with the record right now, asking development whether they can approve."""
        member = guild.get_member(row["applicant"])
        approvable = (
            member is not None and row["kind"] in TRACKS
            and self.development.can_approve(actor, member, row["kind"])
        )
        return _allowed(row, actor, approvable)

    async def _guard(self, interaction, row: dict | None, rev: int, action: str, *, refresh=True):
        guild, actor = self._actor(interaction)
        if not isinstance(actor, discord.Member):
            try:
                actor = await guild.fetch_member(actor.id)
            except discord.NotFound:
                raise Refuse("This application is no longer available.") from None
        if row is None or row["rev"] != rev:
            raise Refuse("That changed. Open the list again.")
        if interaction.guild is None and not self._dm_application_visible(guild, actor, row):
            raise Refuse("That isn't available any more. Open the list again.")
        applicant = guild.get_member(row["applicant"])
        if row["kind"] in CASE_KINDS:
            scope = "co" if interaction.guild is None else SCOPES.get(interaction.channel_id)
            if refresh:
                try:
                    actor = await guild.fetch_member(actor.id)
                    applicant = await guild.fetch_member(row["applicant"])
                except discord.NotFound:
                    raise Refuse("This application is no longer available.") from None
            if not _visible(row, actor, scope) or (
                action in ("decide", "return_proposal") and scope != "senate"
            ):
                raise Refuse("You can't do that here.")
            if _already_in_role(row["kind"], applicant):
                raise Refuse("They already have a role for this application.")
            if applicant is not None and _candidacy_ended(row, applicant):
                raise Refuse("That changed. Open the list again.")
        elif row["kind"] in TRACKS:
            scope = SCOPES.get(interaction.channel_id) if interaction.guild is not None else "town"
            if scope not in ("town", "co") or not self._seen(guild, actor, row, scope):
                raise Refuse("You can't do that here.")
        if interaction.guild is None and not self._dm_application_visible(guild, actor, row):
            raise Refuse("That isn't available any more. Open the list again.")
        if action not in self._can(guild, row, actor):
            raise Refuse("You can't do that here.")
        if action == "claim" and row["kind"] in TRACKS and row["stage"] == "intern":
            if applicant is None:
                try:
                    applicant = await guild.fetch_member(row["applicant"])
                except discord.NotFound:
                    raise Refuse("They're no longer in the server.") from None
            if TRACKS[row["kind"]].intern not in _ids(applicant):
                raise Refuse("They no longer have this internship role.")
        if _needs_ticket(row) and self._open_ticket(guild, row, actor, applicant) is None:
            raise Refuse("You can't use this ticket.")
        if action in ("start", "approve", "mentor", "request", "sendback", "extend") and applicant is None:
            raise Refuse("They're no longer in the server.")
        if action in ("mentor", "request", "sendback", "extend") and TRACKS[row["kind"]].intern not in _ids(applicant):
            raise Refuse("They no longer have this internship role.")
        return guild, actor, applicant
