"""Application action validation, confirmations and role decisions."""

from __future__ import annotations

import logging
import time

import discord

from elbow_helper.configuration.channels import CO_ROOM_CHANNEL, TOWN_SQUARE_CHANNEL
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.features.cwl.config import CWL_HQ_CHANNEL_ID
from elbow_helper.infrastructure.discord.interactions import warn

from . import panels
from .access import CASE_KINDS, REVIEW_STAGES, Refuse, _label
from .model import NOTE_LIMIT
from .presentation import _embed, _field, _long, _note, _show, _show_line, _timed
from .reminders import DAY, ESCALATE_AFTER
from .roles import CWL, TRACKS, _ids
from .views import MODAL_ACTIONS, NOTE_LABELS, ConfirmView, FollowUpModal

LOGGER = logging.getLogger(__name__)

PLAN_ACTIONS = frozenset(("propose", "request_appointment", "decide"))
CONFIRM_ACTIONS = frozenset(("approve", "end", "decline", "accept_helper"))
DONE = {"decline": "Follow-up stopped.", "end": "Internship ended."}


class ApplicationActionMixin:
    async def dev_click(self, interaction: discord.Interaction, key: str, rev: int, action: str) -> None:
        if action in PLAN_ACTIONS:
            await interaction.response.defer(ephemeral=True)
            try:
                row = await self._row(key)
                _, _, applicant = await self._guard(interaction, row, rev, action)
                blank, clock = await self._icons()
                await panels.open_plan(interaction, self, row, applicant, blank, clock, action)
            except ValueError as error:
                await warn(interaction, str(error))
            except discord.HTTPException:
                LOGGER.warning("Could not open leadership proposal", exc_info=True)
                await warn(interaction, "That didn't go through. Try again.")
            return
        if action in MODAL_ACTIONS:
            task = ""
            row = await self._row(key)
            try:
                await self._guard(interaction, row, rev, action, refresh=False)
            except Refuse as error:
                await warn(interaction, str(error))
                return
            if action == "mentor":
                task = row.get("task", "")
            await interaction.response.send_modal(FollowUpModal(self, key, rev, action, task))
            return
        await interaction.response.defer(ephemeral=True)
        if action in CONFIRM_ACTIONS:
            await self._ask(interaction, key, rev, action, 0)
        else:
            await self.dev_do(interaction, key, rev, action, 0)

    async def dev_after_days(self, interaction, key: str, rev: int, action: str, days: int, note: str = "") -> None:
        if action in ("start", "mentor"):
            await self._ask(interaction, key, rev, action, days, note)
        else:
            await self.dev_do(interaction, key, rev, action, days, note)

    async def _internship_receipt(self, interaction, guild, actor, applicant, row, action: str) -> None:
        embed = _embed("Internship started", member=applicant)
        embed.title = "Internship started"
        if action == "mentor":
            embed.title = f"You’re helping {applicant.display_name}"
        ticket = self._open_ticket(guild, row, actor, applicant) if row["channel"] else None
        talk = f"Talk to <@{applicant.id}> about getting started."
        if ticket is not None:
            talk = f"Talk to <@{applicant.id}> in the [ticket]({ticket.jump_url}) about getting started."
        embed.description = f"{talk} I’ll remind you on <t:{row['due']}:D>."
        blank, _ = await self._icons()
        if row.get("task"):
            _field(embed, "Agreed Task", _note("📝", row["task"], blank))
        await _show(interaction, embed)

    async def _ask(self, interaction, key: str, rev: int, action: str, days: int, note: str = "") -> None:
        try:
            row = await self._row(key)
            _, actor, applicant = await self._guard(interaction, row, rev, action)
            kind = row["kind"]
            role = TRACKS[kind].label if kind in TRACKS else ""
            blank, clock = await self._icons()
            if action == "accept_helper":
                add, remove = self.development.proposal_roles(applicant, row)
                expected = tuple(role.id for role in add), tuple(role.id for role in remove)

                async def accept(confirm_interaction):
                    await self.dev_do(confirm_interaction, key, rev, action, 0, expected_roles=expected)

                await _show(interaction, panels.accept_embed(row, applicant, blank, clock, add),
                            ConfirmView(actor.id, accept, label="Accept as CWL Helper"))
                return
            title = {
                "start": "Start internship?", "approve": f"Promote to {role}?", "end": "End without promotion?",
                "mentor": "Help this intern?",
                "decline": "Stop follow-up?",
            }[action]
            role_plan = None
            if action in ("start", "approve") or (
                action == "end" and applicant is not None and TRACKS[kind].intern in _ids(applicant)
            ):
                role_plan = self.development.role_plan(applicant, kind, action)
            added_roles = role_plan[0] if role_plan is not None else ()
            description = (
                f"This ends the internship and grants {' and '.join(item.name for item in added_roles)}."
                if action == "approve" else None
            )
            embed = _embed(title, description, member=applicant, crest=action in ("start", "mentor"))
            if action in ("approve", "end"):
                embed.title = title
            if applicant is None:
                _field(embed, "Applicant", f"👤 <@{row['applicant']}>\n​")
            deadline = int(time.time()) + days * DAY
            if action in ("start", "mentor"):
                _field(embed, "Helping", f"🎓 <@{actor.id}>")
                _field(embed, "Agreed Task", _note("📝", note, blank))
                _field(embed, "First Check-In", _timed(clock, f"<t:{deadline}:D>"))
            if role_plan is not None:
                add, remove = role_plan
                for name, roles in (("Adds", add), ("Removes", remove)):
                    if roles:
                        _field(embed, name, " ".join(role.mention for role in roles))
            if action == "decline":
                _field(embed, "Ticket", _long("🎫", "Stays open. The application leaves the list.", blank))

            async def run(confirm_interaction):
                await self.dev_do(confirm_interaction, key, rev, action, days, note, deadline)
            confirm_label = f"Promote to {role}" if action == "approve" else \
                "End without promotion" if action == "end" else None
            confirm_style = discord.ButtonStyle.danger if action == "end" else None
            await _show(interaction, embed, ConfirmView(actor.id, run, label=confirm_label, style=confirm_style))
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not ask for confirmation", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def dev_do(self, interaction, key: str, rev: int, action: str, days: int,
                     note: str = "", deadline: int = 0, *, expected_roles=None) -> None:
        try:
            async with self._dev_lock:
                row = await self._row(key)
                guild, actor, applicant = await self._guard(interaction, row, rev, action)
                row, done = await self._act(
                    actor, applicant, row, action, days, note, deadline, expected_roles=expected_roles,
                )
            if row is None:
                emoji = {"decline": "🛑", "end": "🏁", "approve": "✅", "accept_helper": "✅"}.get(action, "✅")
                await _show_line(interaction, f"{emoji} {done}")
            elif action in ("remind", "extend", "extend_candidate"):
                await _show_line(interaction, f"I’ll remind you on <t:{row['due']}:D>.")
            elif action == "request":
                await _show_line(interaction, "Sent to leadership for approval.")
            elif action in ("start", "mentor"):
                await self._internship_receipt(interaction, guild, actor, applicant, row, action)
                if done:
                    await warn(interaction, done)
            elif done:
                await _show_line(interaction, f"✅ {done}")
            else:
                await self._show_detail(interaction, guild, actor, row)
                if action == "review":
                    await warn(interaction, f"I’ve asked <@{row['handler']}> for feedback.")
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Follow-up action failed", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def _act(self, actor, applicant, row: dict, action: str, days: int, note: str = "", deadline: int = 0,
                   *, expected_roles=None):
        """Carry out one checked action. Returns (updated record or None, message when closed)."""
        kind, now = row["kind"], int(time.time())
        note = note.strip()
        if action in NOTE_LABELS and not 1 <= len(note) <= NOTE_LIMIT:
            raise Refuse(f"Enter 1 to {NOTE_LIMIT} characters.")
        if action in MODAL_ACTIONS and action != "request" and not 1 <= days <= 365:
            raise Refuse("Enter a whole number of days, 1 to 365.")
        due = deadline or now + days * DAY
        if action == "claim":
            if row["kind"] in TRACKS and row["stage"] == "intern":
                return await self._commit(
                    row, True, handler=actor.id, due=now + ESCALATE_AFTER, release_at=0, reminded=0,
                ), ""
            return await self._commit(
                row, True, stage="claimed", handler=actor.id, due=now + ESCALATE_AFTER,
                release_at=0, reminded=0,
            ), ""
        if action == "handback":
            return await self._hand_back(row, now), "Someone else can now take over."
        if action == "take_candidate":
            return await self._commit(
                row, handler=actor.id, due=now + ESCALATE_AFTER, release_at=0, reminded=0,
            ), ""
        if action in ("remind", "extend", "extend_candidate"):
            return await self._commit(row, due=due, reminded=0, release_at=0), ""
        if action == "return_proposal":
            handler = row["handler"]
            if not handler or await self._handler_lost(actor.guild, row):
                handler = 0
            stage = "candidate" if row["stage"] == "appointment" else "claimed" if handler else "open"
            updated = await self._commit(row, True, stage=stage, handler=handler, due=due, release_at=0,
                                         reminded=0, reason=note)
            if not handler:
                return updated, "Discuss further. Someone needs to take over in the Co Room."
            sent = await self._dm(
                handler,
                f"Core wants to discuss the leadership application for <@{row['applicant']}> further.\n"
                f"{_note('💬', note, None)}\nNext check-in <t:{due}:D>. "
                f"Press **Applications** in <#{CO_ROOM_CHANNEL}> to follow up.", updated,
            )
            if not sent:
                return updated, f"Discuss further with <@{handler}>. I couldn't DM them; please contact them directly."
            return updated, f"Discuss further with <@{handler}>. Next check-in <t:{due}:D>."
        if action == "accept_helper":
            if expected_roles is None:
                raise Refuse("Review the roles before accepting.")

            async def accept_and_notify():
                result = await self._apply_case(actor, applicant, row, expected_roles)
                return await self._notify_helper(result)

            if await finish_on_cancel(accept_and_notify()):
                return None, "They now have the CWL Helper role. I sent them the link to CWL HQ."
            return None, f"They now have the CWL Helper role. I couldn't DM them. Share <#{CWL_HQ_CHANNEL_ID}> in the ticket."
        if action == "request":
            return await self._commit(row, True, stage="requested", assessment=note, reason="",
                                      due=now + ESCALATE_AFTER, reminded=0, release_at=0), ""
        if action == "sendback":
            if await self._handler_lost(actor.guild, row):
                return await self._hand_back(
                    row, now,
                ), "They can’t help anymore. I’ve asked someone else to take over."
            row = await self._commit(row, True, stage="intern", due=due, reminded=0, release_at=0,
                                     assessment="", reason=note)
            sent = await self._dm(
                row["handler"],
                f"Please keep working with <@{row['applicant']}> on their {_label(kind)}.\n"
                f"{_note('💬', note, None)}\nNext check-in <t:{due}:D>. "
                f"Press **Internships** in <#{TOWN_SQUARE_CHANNEL}> to follow up.", row,
            )
            if not sent:
                return row, f"Sent back, but I couldn't DM <@{row['handler']}>. Please contact them directly."
            return row, f"Sent back to <@{row['handler']}>. Next check-in <t:{due}:D>."
        if action == "review":
            sent = await self._dm(
                row["handler"],
                f"<@{row['applicant']}> asked for a review of their {_label(kind)}. "
                f"Press the button in <#{TOWN_SQUARE_CHANNEL}> to follow up.", row,
            )
            if not sent:
                raise Refuse(f"I couldn’t DM <@{row['handler']}>. Try again later.")
            return row, ""
        if action in ("start", "mentor"):
            if action == "start":
                await self.development.apply(actor, applicant, kind, "start")
            row = await self._commit(row, stage="intern", handler=actor.id, task=note, due=due,
                                     reminded=0, release_at=0, assessment="", reason="")
            pinned_post = self._pinned_post(TOWN_SQUARE_CHANNEL)
            sent = await self._dm(
                row["applicant"],
                f"<@{actor.id}> is helping you with your {_label(kind)}. "
                f"Press **Internships** on the {pinned_post} in <#{TOWN_SQUARE_CHANNEL}> to see your task and check-in.",
            )
            if not sent:
                return row, f"I couldn’t DM them. Ask them to press **Internships** on the {pinned_post} in <#{TOWN_SQUARE_CHANNEL}>."
            return row, ""
        if action == "approve":
            await self.development.apply(actor, applicant, kind, "approve")
            await self._close(row)
            await self._dm(row["applicant"], f"You now have the {TRACKS[kind].label} role.")
            return None, f"<@{row['applicant']}> now has the {TRACKS[kind].label} role."
        if action == "end" and applicant is not None and TRACKS[kind].intern in _ids(applicant):
            await self.development.apply(actor, applicant, kind, "end")
        if action == "decline" and kind in CASE_KINDS:
            await self._commit(row, stage="finished", due=0, release_at=0, reminded=0)
            return None, DONE[action]
        await self._close(row)
        return None, DONE[action]

    async def _apply_case(self, actor, applicant, plan: dict, expected_roles) -> dict:
        """Change Discord roles and save the resulting case before updating its notice."""
        stage = plan["stage"]
        updated = None

        async def persist(owned_clan: str) -> None:
            nonlocal updated
            changes = {"stage": "accepted" if plan["kind"] == CWL else "finished", "due": 0}
            if stage == "proposal":
                changes = {
                    "stage": "candidate", "previous_clan": owned_clan,
                    "due": int(time.time()) + plan["review_days"] * DAY,
                }
            updated = {**plan, **changes, "release_at": 0, "reminded": 0, "reason": "", "rev": plan["rev"] + 1}
            await self.development.save(updated, expected_rev=plan["rev"])

        await self.development.apply_proposal(actor, applicant, plan, expected_roles=expected_roles, persist=persist)
        return await self._sync_notice(updated, True)

    async def _notify_helper(self, row: dict) -> bool:
        sent = await self._dm(row["applicant"], panels.helper_welcome())
        await self._commit(row, stage="finished")
        return sent

    async def dev_plan(self, interaction, key: str, rev: int, action: str, proposal: dict) -> None:
        try:
            async with self._dev_lock:
                row = await self._row(key)
                _, actor, applicant = await self._guard(interaction, row, rev, action)
                updates = {
                    field: proposal[field] for field in
                    ("clan", "areas", "mains", "rank", "responsibilities", "review_days", "assessment")
                    if field in proposal
                }
                if action == "decide":
                    expected = proposal.get("reviewed_roles")
                    if expected is None:
                        raise Refuse("Review the roles before confirming.")
                    plan = {**row, **updates}
                    result = await finish_on_cancel(self._apply_case(actor, applicant, plan, expected))
                else:
                    stage = "proposal" if action == "propose" else "appointment"
                    result = await self._commit(
                        row, True, **updates, stage=stage, proposed_by=actor.id, reason="", due=int(time.time()) + ESCALATE_AFTER,
                        reminded=0, release_at=0,
                    )
            if result["stage"] in REVIEW_STAGES:
                await _show(interaction, _embed("Sent for review", "Core will review your proposal.", crest=False))
            elif result["stage"] == "candidate":
                handler = result["handler"]
                text = f"Candidacy approved. Check-in <t:{result['due']}:D>."
                contact = f"<@{handler}> will check in with you" if handler else "Someone from leadership will check in with you"
                candidate_sent = await self._dm(
                    applicant.id,
                    f"Core approved your leadership candidacy. {contact} by <t:{result['due']}:D>.\n"
                    f"{_note('📝', result['responsibilities'], None)}",
                )
                if not candidate_sent:
                    text += " I couldn't DM the candidate. Please let them know."
                if handler:
                    handler_sent = await self._dm(
                        handler,
                        f"Core approved candidacy for <@{applicant.id}>. Talk to them about getting started. "
                        f"I’ll remind you on <t:{result['due']}:D>.", result,
                    )
                    if not handler_sent:
                        text += f" I couldn't DM <@{handler}>. Please contact them directly."
                else:
                    text += " Someone needs to take over in the Co Room."
                await _show(interaction, _embed("Candidacy approved", text, crest=False))
            else:
                handler = result["handler"]
                text = "Roles updated. Let them know and arrange any in-game changes."
                if handler and handler != actor.id:
                    sent = await self._dm(
                        handler,
                        f"Core approved the leadership appointment for <@{applicant.id}>. "
                        "Welcome them and arrange any in-game changes.",
                    )
                    if sent:
                        text = f"Roles updated. I asked <@{handler}> to welcome them and arrange any in-game changes."
                await _show(interaction, _embed("Appointment approved", text, crest=False))
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Leadership proposal failed", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")
