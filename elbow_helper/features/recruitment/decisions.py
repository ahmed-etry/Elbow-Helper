"""Recruitment decisions and messages shared by commands and the agent."""

from __future__ import annotations

import sqlite3
import time

import discord

from elbow_helper.configuration.channels import GET_STARTED_CHANNEL
from elbow_helper.configuration.channels import SERVER_RULES
from elbow_helper.configuration.channels import TICKETS_LOG
from elbow_helper.configuration.roles import ALLIANCE_MEMBER_ROLE_ID
from elbow_helper.configuration.roles import MEMBER_ROLE_ID
from elbow_helper.configuration.roles import TRIAL_ROLE_ID
from elbow_helper.configuration.tickets import TICKET_ACCEPTED, TICKET_TRIAL_ENDED
from elbow_helper.infrastructure.discord.renames import rename_notice

from .config import DECLINED_TICKET_PREFIXES
from .config import TICKET_CLOSE_DELAY_SECONDS
from .helpers import is_application_ticket, new_ticket_name
from .state import decision_event
from .statements import CHECKUP_TEMPLATE
from .statements import DECLINE_TEMPLATE
from .statements import RARE_STATEMENTS

RARE_STATEMENT_NAMES = {
    "under16": "Under 16",
    "hyperactive": "Hyperactive",
}


class RecruitmentDecisionMixin:
    async def record_decision(self, kind: str, channel_id: int, applicant_id: int, *,
                              actor_id: int | None, via: str, detail: dict | None = None) -> None:
        """Keep the decision's history once the decision is applied; a failed save never undoes it."""
        try:
            await self.recruitment_state.record_event(decision_event(
                kind, channel_id, applicant_id, actor_id=actor_id, via=via, detail=detail))
        except (OSError, sqlite3.Error, TypeError, ValueError):
            self.logger.exception("Recruitment %s history was not saved for ticket %s", kind, channel_id)

    async def prepare_finalize(self, applicant: discord.Member,
                         channel: discord.TextChannel | None,
                         guild: discord.Guild) -> dict[str, object]:
        if not isinstance(channel, discord.TextChannel):
            return {"issue": "Run this command in a server text channel."}
        current_name = await self.bot.channel_renames.name(channel)
        new_name = new_ticket_name(current_name, [(TICKET_TRIAL_ENDED, TICKET_ACCEPTED)]) or current_name
        trial_role = guild.get_role(TRIAL_ROLE_ID) if TRIAL_ROLE_ID else None
        member_role = guild.get_role(MEMBER_ROLE_ID) if MEMBER_ROLE_ID else None
        alliance_role = (guild.get_role(ALLIANCE_MEMBER_ROLE_ID)
                         if ALLIANCE_MEMBER_ROLE_ID else None)
        remove_roles = (trial_role,) if trial_role and trial_role in applicant.roles else ()
        add_roles = tuple(role for role in (member_role, alliance_role)
                          if role and role not in applicant.roles)
        return {"issue": None, "applicant": applicant, "channel": channel,
                "old_name": current_name, "new_name": new_name,
                "remove_roles": remove_roles, "add_roles": add_roles,
                "closes_ticket": is_application_ticket(self.bot, channel)}

    def _build_finalize_confirmation_embed(self, prepared: dict[str, object]) -> discord.Embed:
        embed = discord.Embed(
            title="Confirm Trial Finalization",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Recruit", value=prepared["applicant"].mention, inline=True)
        embed.add_field(name="Ticket", value=prepared["channel"].mention, inline=True)
        if prepared["old_name"] != prepared["new_name"]:
            embed.add_field(name="New Ticket Name", value=prepared["new_name"], inline=False)
        if prepared["closes_ticket"]:
            embed.add_field(
                name="After 24 Hours",
                value=f"Transcript saved in <#{TICKETS_LOG}> and ticket deleted",
                inline=False,
            )
        return embed

    async def post_finalize(self, prepared: dict[str, object], *, actor_id: int | None = None,
                            via: str = "command") -> str:
        applicant = prepared["applicant"]
        channel = prepared["channel"]
        new_name = prepared["new_name"]
        roles_changed: list[str] = []
        role_update_failed = False
        try:
            for role in prepared["remove_roles"]:
                await applicant.remove_roles(role)
                roles_changed.append(f"Removed {role.name}")
            for role in prepared["add_roles"]:
                await applicant.add_roles(role)
                roles_changed.append(f"Added {role.name}")
        except discord.Forbidden:
            role_update_failed = True
        await self.record_decision("finalized", channel.id, applicant.id, actor_id=actor_id, via=via)
        # A finalized member's trial-end reminder is done, as if its button had been pressed.
        await self._mark_trial_reminder_resolved(
            ticket_channel_id=channel.id, applicant_id=applicant.id, resolver_id=actor_id, via=via)
        closure_due_at = None
        closure_warning = None
        if prepared["closes_ticket"]:
            try:
                closure_due_at = await self.schedule_ticket_closure(channel.id, applicant.id)
            except (OSError, sqlite3.Error):
                self.logger.exception("Ticket closure was not scheduled for ticket %s", channel.id)
                closure_warning = "Couldn't schedule the transcript and channel deletion."
        # Discord rate-limits renames, so this runs last; the rest of the trial is already saved.
        name_changed = False
        rename_failed = False
        rename_due = None
        try:
            if new_name != prepared["old_name"]:
                rename_due = await self.bot.channel_renames.rename(channel, new_name)
                name_changed = rename_due is None
        except discord.Forbidden:
            rename_failed = True
        lines = [f"Completed {applicant.display_name}'s trial."]
        if name_changed:
            lines.append(f"Renamed the channel to {new_name}.")
        if rename_due:
            lines.append(rename_notice(channel, rename_due))
        if roles_changed:
            lines.append(f"Updated roles: {', '.join(roles_changed)}.")
        if closure_due_at is not None:
            lines.append(f"The transcript will be saved and the channel deleted <t:{closure_due_at}:R>.")
        if rename_failed:
            lines.append("Couldn't rename the channel — check permissions.")
        if role_update_failed:
            lines.append("Couldn't update roles — check permissions.")
        if closure_warning:
            lines.append(closure_warning)
        return "\n".join(lines)

    async def schedule_ticket_closure(self, channel_id: int, applicant_id: int) -> int:
        """Save the ticket to close after its delay; finalizing again replaces the entry, so its transcript is saved again."""
        due_at = int(time.time()) + TICKET_CLOSE_DELAY_SECONDS

        def edit(state):
            state.setdefault("closures", {})[str(channel_id)] = {
                "applicant_id": applicant_id, "due_at": due_at,
            }
            return ()
        async with self._ticket_closure_lock:
            await self.recruitment_state.change(edit)
        return due_at

    async def prepare_decline(self, applicant: discord.Member,
                        channel: discord.TextChannel | None,
                        additional_notes: str | None = None) -> dict[str, object]:
        if not isinstance(channel, discord.TextChannel):
            return {"issue": "Run this command in a server text channel."}
        notes = f"\n\n**Additional Notes:** {additional_notes}" if additional_notes else ""
        message = DECLINE_TEMPLATE.format(
            user_mention=applicant.mention, additional_notes=notes,
        )
        current_name = await self.bot.channel_renames.name(channel)
        rename_candidate = new_ticket_name(current_name, DECLINED_TICKET_PREFIXES)
        return {"issue": None, "applicant": applicant, "channel": channel,
                "message": message, "old_name": current_name,
                "rename_candidate": rename_candidate}

    async def post_decline(self, prepared: dict[str, object], *, actor_id: int | None = None,
                           via: str = "command") -> str:
        applicant = prepared["applicant"]
        channel = prepared["channel"]
        candidate = prepared["rename_candidate"]
        await channel.send(prepared["message"])
        await self.record_decision("declined", channel.id, applicant.id, actor_id=actor_id, via=via)
        # Discord rate-limits renames, so this runs last; the decline is already sent and recorded.
        rename_failed = False
        rename_due = None
        if candidate and candidate != await self.bot.channel_renames.name(channel):
            if len(candidate) > 100:
                rename_failed = True
            else:
                try:
                    rename_due = await self.bot.channel_renames.rename(channel, candidate)
                except (discord.Forbidden, discord.HTTPException):
                    rename_failed = True
        lines = [f"Declined {applicant.display_name}. Message sent to {channel.mention}."]
        if rename_due:
            lines.append(rename_notice(channel, rename_due))
        if rename_failed:
            lines.append("Couldn't rename the channel — check permissions.")
        return "\n".join(lines)

    def prepare_checkup(self, applicant: discord.Member, account_linked: bool,
                        channel: discord.TextChannel | None,
                        additional_notes: str | None = None) -> dict[str, object]:
        account_link_line = ""
        if not account_linked:
            account_link_line = f"Also, please link all of your accounts in <#{GET_STARTED_CHANNEL}>.\n"

        if account_linked:
            followup_question = "Once you've read them, what questions do you have about the rules or expectations?"
        else:
            followup_question = (
                "Once you've read the rules and completed the setup above, what questions do you have about "
                "the rules or expectations?"
            )
        additional_notes_block = f"\n\n**Additional Notes:** {additional_notes}" if additional_notes else ""
        message = CHECKUP_TEMPLATE.format(
            user_mention=applicant.mention,
            server_rules=SERVER_RULES,
            account_link_line=account_link_line,
            followup_question=followup_question,
            additional_notes=additional_notes_block,
        )
        if not isinstance(channel, discord.TextChannel):
            return {"issue": "Run this command in a server text channel."}
        confirmation = (
            f"Recruitment conversation started with {applicant.display_name} in {channel.mention}.\n"
            f"All Clash accounts linked: {'Yes' if account_linked else 'No'}"
        )
        return {"issue": None, "channel": channel, "message": message,
                "confirmation": confirmation, "applicant_id": applicant.id}

    async def post_checkup(self, prepared: dict[str, object], *, actor_id: int | None = None,
                           via: str = "command") -> str:
        await prepared["channel"].send(prepared["message"])
        await self.record_decision("checkup_sent", prepared["channel"].id, prepared["applicant_id"],
                                   actor_id=actor_id, via=via)
        return str(prepared["confirmation"])

    def prepare_recstatement(self, template_key: str,
                             applicant: discord.Member,
                             channel: discord.TextChannel,
                             additional_notes: str | None = None) -> dict[str, object]:
        if not isinstance(channel, discord.TextChannel):
            return {"issue": "Run this command in a server text channel."}
        statement = RARE_STATEMENTS.get(template_key)
        name = RARE_STATEMENT_NAMES.get(template_key)
        if not statement or not name:
            return {"issue": "That recruitment message is no longer available. Choose another message from the list."}
        statement_text = statement.format(user=applicant.mention)
        if additional_notes:
            statement_text += f"\n\n**Additional Notes:** {additional_notes}"
        return {"issue": None, "channel": channel,
                "message": statement_text, "name": name,
                "applicant": applicant}

    async def post_recstatement(self, prepared: dict[str, object]) -> str:
        channel = prepared["channel"]
        await channel.send(prepared["message"])
        return (f"Sent **{prepared['name']}** to {prepared['applicant'].display_name} "
                f"in {channel.mention}.")
