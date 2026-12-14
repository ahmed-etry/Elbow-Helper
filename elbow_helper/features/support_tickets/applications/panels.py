"""Leadership proposals and CWL Helper decision panels."""

from __future__ import annotations

import discord

from elbow_helper.configuration.channels import LEADERSHIP_STRUCTURE_CHANNEL, SPECIALISATIONS_CHANNEL
from elbow_helper.configuration.clans import CLAN_NAMES
from elbow_helper.features.cwl.config import CWL_HQ_CHANNEL_ID
from elbow_helper.infrastructure.discord.interactions import warn

from . import presentation, views
from .access import Refuse
from .model import NOTE_LIMIT
from .roles import AREAS, CLANS, CWL, MAINS, TRACKS

RANK_LABELS = {"co": "Co-Leader", "cross": "Cross-Leader", "": "Let Core decide"}

AREA_HINTS = {
    "War": "War plans, attacks and trial reviews",
    "HR": "Member support, events and announcements",
    "Hybrid": "Recruitment, diplomacy and other cross-clan work",
}

CASE_TITLES = {
    "proposal": "Candidacy Proposal",
    "candidate": "Leadership Candidacy",
    "appointment": "Final Leadership Proposal",
}

CASE_BUTTONS = {
    "propose": ("Propose candidacy", discord.ButtonStyle.primary),
    "take_candidate": ("Follow up", discord.ButtonStyle.primary),
    "extend_candidate": ("Extend candidacy", discord.ButtonStyle.secondary),
    "request_appointment": ("Request finalisation", discord.ButtonStyle.primary),
    "decide": ("Review", discord.ButtonStyle.primary),
    "return_proposal": ("Discuss further", discord.ButtonStyle.secondary),
    "accept_helper": ("Accept as CWL Helper", discord.ButtonStyle.success),
}

CASE_ROWS = {
    "open": (("ticket", "claim"),),
    "claimed": (("ticket", "roles", "propose", "accept_helper"), ("remind", "handback", "decline")),
    "candidate": (("ticket", "roles", "request_appointment", "take_candidate"), ("extend_candidate", "handback")),
    "proposal": (("ticket", "decide", "return_proposal"),),
    "appointment": (("ticket", "decide", "return_proposal"),),
}


def _main_label(key: str) -> str:
    return f"Main {TRACKS[key].label}" if key in TRACKS else "Main Engineer"


def _add_applicant(embed: discord.Embed, row: dict, member) -> None:
    if member is None:
        presentation._field(embed, "Applicant", f"👤 <@{row['applicant']}>\n\u200b")


def _plan_fields(embed: discord.Embed, row: dict, blank: str | None, clock: str | None, *,
                 final: bool, show_notes: bool = False, show_days: bool = False) -> None:
    clan = row.get("clan")
    if clan in CLANS:
        presentation._field(embed, "Clan", f"🏠 {CLAN_NAMES[clan]}")
    if row.get("areas"):
        presentation._field(embed, "Areas", f"🧭 {', '.join(row['areas'])}")
    if final:
        presentation._field(embed, "Rank", f"🔑 {RANK_LABELS[row.get('rank', '')]}")
        if row.get("mains"):
            presentation._field(embed, "Main Specialisations", "\n".join(f"🔹 {_main_label(key)}" for key in row["mains"]))
    if show_notes:
        key, label = ("assessment", "Assessment") if final else ("responsibilities", "Agreed Responsibilities")
        if row.get(key):
            presentation._field(embed, label, presentation._note("📝", row[key], blank))
    if show_days and (days := row.get("review_days")):
        word = "day" if days == 1 else "days"
        presentation._field(embed, "First Check-In", presentation._timed(clock, f"`{days}` {word} after approval"))


def case_embed(row: dict, member=None, blank: str | None = None, clock: str | None = None, *,
               private: bool = False, is_handler: bool = False, ticket_url: str | None = None,
               actions: set[str] | None = None) -> discord.Embed:
    stage, handler, due = row["stage"], row["handler"], row["due"]
    helper = row["kind"] == CWL
    can_propose = bool(is_handler and ticket_url and actions and "propose" in actions)
    title = "CWL Helper Application" if helper else CASE_TITLES.get(stage, "Leadership Application")
    embed = presentation._embed(title, member=member)
    _add_applicant(embed, row, member)
    if stage == "open":
        presentation._field(embed, "Status", "🆕 Unclaimed")
        presentation._field(embed, "Opened", presentation._timed(clock, f"<t:{row['created']}:R>"))
    elif stage in ("proposal", "appointment"):
        presentation._field(embed, "Status", presentation._timed(clock, "Waiting for Core"))
    elif not handler:
        presentation._field(embed, "Status", "🤝 Looking for someone to follow up")
    if handler:
        presentation._field(embed, "Following Up", f"🙋 <@{handler}>")
    if due and stage in ("claimed", "candidate"):
        label = "Reminder" if stage == "claimed" else "Check-In"
        presentation._field(embed, label, presentation._timed(clock, f"<t:{due}:R>"))
    if member is not None:
        last = embed.fields[-1]
        embed.set_field_at(len(embed.fields) - 1, name=last.name, value=f"{last.value}\n\u200b", inline=False)

    if helper:
        presentation._field(embed, "Discuss", presentation._long(
            "💬", "Availability, transfers, defensive CCs and rotations.", blank,
        ))
        presentation._field(embed, "Getting Started", presentation._long(
            "🤝", "Decide who they’ll work with for their first CWL."
            + (" After you talk, come back here to choose the next step." if stage == "claimed" and private else ""), blank,
        ))
    elif stage in ("open", "claimed"):
        linked_handler = bool(ticket_url and actions)
        if stage == "open" and linked_handler and "claim" in actions:
            guidance = "Press **View application** to read their answers. If you have time to talk with them and check back in, press **Follow up**."
        elif stage == "claimed" and can_propose:
            guidance = (
                "Talk with them in the ticket about what they’d like to help with and what they have time for. "
                "If a specialisation fits better, use **Explore roles**. If leading a clan makes sense, agree on a clan, "
                "what they’ll do and when you’ll check in. Then use **Propose candidacy** to send it to Core."
            )
        else:
            guidance = (
                "Discuss whether leadership is a good fit for them. If so, talk through which clan they’d help and what they’d take on. "
                + ("After you talk, come back here to choose the next step." if private else "")
            )
        presentation._field(embed, "Getting Started", presentation._long(
            "💬", guidance, blank,
        ))
        if stage == "claimed" and not can_propose:
            presentation._field(embed, "Internship", presentation._long(
                "🧭", "Use **Explore roles** if they’d like to try a specialisation first.", blank,
            ))
    elif private:
        _plan_fields(embed, row, blank, clock, final=stage == "appointment", show_notes=True,
                     show_days=stage == "proposal")
        if stage == "candidate":
            presentation._field(embed, "Check-In Conversation", presentation._long(
                "💬", "Ask what they’ve learned, what’s been difficult and whether they feel ready. "
                "Talk through which roles they’d like to take on.", blank,
            ))
    if private and row.get("reason") and stage in ("claimed", "candidate"):
        presentation._field(embed, "More to discuss", presentation._note("💬", row["reason"], blank))
    if row.get("release_at"):
        presentation._field(embed, "Open to others", presentation._timed(clock, f"<t:{row['release_at']}:R>"))
    return embed


class CaseView(discord.ui.View):
    def __init__(self, cog, row: dict, actions: set[str], ticket_url: str | None):
        super().__init__(timeout=900)
        helper = row["kind"] == CWL
        items = {}
        if ticket_url:
            label = "Ticket" if helper else "View application"
            items["ticket"] = discord.ui.Button(label=label, url=ticket_url)
        if not helper and row["stage"] in ("claimed", "candidate"):
            items["roles"] = discord.ui.Button(label="Explore roles", url=presentation._link_url(SPECIALISATIONS_CHANNEL))
        for action in actions:
            if action in CASE_BUTTONS:
                label, style = CASE_BUTTONS[action]
                button = discord.ui.Button(label=label, style=style)

                async def pressed(interaction, selected=action):
                    await cog.dev_click(interaction, row["key"], row["rev"], selected)

                button.callback = pressed
            else:
                button = views.ActionButton(cog, row["key"], row["rev"], action)
            items[action] = button
        for index, line in enumerate(CASE_ROWS[row["stage"]]):
            for name in line:
                if name in items:
                    items[name].row = index
                    self.add_item(items[name])


def helper_welcome() -> str:
    url = presentation._link_url(CWL_HQ_CHANNEL_ID)
    return (
        f"Welcome to the CWL team! Head to [CWL HQ]({url}) to meet the helpers and see how a season runs. "
        "You can team up with a helper for your first CWL. When monthly picks open, use **Pick My Clans** to choose "
        "where you’ll help."
    )


def _role_fields(embed: discord.Embed, add, remove, keep=()) -> None:
    for label, roles in (("Adds", add), ("Removes", remove), ("Keeps", keep)):
        if roles:
            presentation._field(embed, label, "\n".join(role.mention for role in roles))
    if not add and not remove:
        presentation._field(embed, "Roles", "🔑 No roles change.")


def accept_embed(row, member, blank, clock, roles) -> discord.Embed:
    embed = presentation._embed("Accept as CWL Helper?", member=member, crest=False)
    _add_applicant(embed, row, member)
    _role_fields(embed, roles, ())
    presentation._field(embed, "First CWL", presentation._long(
        "🤝", "Decide who they’ll work with for their first CWL.", blank,
    ))
    return embed


class PlanView(discord.ui.View):
    def __init__(self, actor_id: int):
        super().__init__(timeout=900)
        self.actor_id = actor_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.actor_id == interaction.user.id:
            return True
        await warn(interaction, "Open the application to make your own review.")
        return False

    def button(self, label: str, callback, *, style=discord.ButtonStyle.secondary, row=1, disabled=False) -> None:
        item = discord.ui.Button(label=label, style=style, row=row, disabled=disabled)
        item.callback = callback
        self.add_item(item)


class ProposalFlow:
    def __init__(self, cog, row, member, blank, clock, action, actor_id):
        self.cog, self.row, self.member, self.action = cog, row, member, action
        self.blank, self.clock, self.actor_id = blank, clock, actor_id
        self.deciding = action == "decide"
        self.final = action == "request_appointment" or row["stage"] == "appointment"
        self.steps = ("clan", "areas", "mains", "rank") if self.final else ("clan", "areas")
        self.draft = {
            "clan": row.get("clan", ""),
            "areas": list(row.get("areas", ())),
            "mains": list(row.get("mains", ())) if self.final else [],
            "rank": row.get("rank", "") if self.final else "",
            "responsibilities": row.get("responsibilities", ""),
            "review_days": row.get("review_days", 0),
            "assessment": row.get("assessment", "") if self.final else "",
        }

    async def begin(self, interaction: discord.Interaction) -> None:
        if self.deciding:
            await self.preview(interaction, self.draft, checked=True)
        else:
            await self.choose(interaction, 0, self.draft)

    async def _back(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        await self.cog.dev_open(interaction, self.row["key"])

    async def _show(self, interaction: discord.Interaction, embed: discord.Embed, view: PlanView) -> None:
        if interaction.message is not None and interaction.message.flags.ephemeral:
            edit = interaction.edit_original_response if interaction.response.is_done() else interaction.response.edit_message
            await edit(content=None, embed=embed, view=view, allowed_mentions=presentation.NO_MENTIONS)
        elif interaction.response.is_done():
            await presentation._show(interaction, embed, view)
        else:
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True, allowed_mentions=presentation.NO_MENTIONS)

    async def choose(self, interaction: discord.Interaction, index: int, draft: dict, *, rank_only=False) -> None:
        step = self.steps[index]
        view = PlanView(self.actor_id)
        option_for_core = "core"
        if step == "clan":
            embed = presentation._embed("Leadership Clan", "Which clan will they help lead?", self.member, crest=False)
            items = [(key, CLAN_NAMES[key], key) for key in CLANS]
            selected = {draft["clan"]}
        elif step == "areas":
            embed = presentation._embed("Areas of Responsibility", "Which areas will they help with?", self.member, crest=False)
            items = [(key, key, AREA_HINTS[key]) for key in AREAS]
            selected = set(draft["areas"])
        elif step == "mains":
            embed = presentation._embed("Main Specialisations", "Choose any specialisations they’ll lead.", self.member, crest=False)
            items = [(key, _main_label(key), area) for key, (area, _) in MAINS.items() if area in draft["areas"]]
            selected = set(draft["mains"])
        else:
            embed = presentation._embed("Leadership Rank", member=self.member, crest=False)
            _add_applicant(embed, self.row, self.member)
            presentation._field(embed, "Co-Leader", presentation._long(
                "👑", "Leads a clan with wider Discord permissions and a role in family planning.", self.blank,
            ))
            presentation._field(embed, "Cross-Leader", presentation._long(
                "🛡️", "Shares the same clan responsibilities with narrower Discord access.", self.blank,
            ))
            items = [(key, RANK_LABELS[key], None) for key in ("co", "cross")]
            if not self.deciding:
                items.append((option_for_core, RANK_LABELS[""], None))
            selected = {draft["rank"] or option_for_core} if draft.get("rank") or draft.get("rank_chosen") else set()
        if step != "rank":
            _add_applicant(embed, self.row, self.member)

        async def next_step(pressed):
            if rank_only:
                await self.preview(pressed, draft)
            elif index + 1 == len(self.steps):
                await pressed.response.send_modal(ProposalNotes(self, draft))
            else:
                await self.choose(pressed, index + 1, draft)

        async def back(pressed):
            if rank_only or (index == 0 and self.deciding):
                await self.preview(pressed, draft)
            elif index == 0:
                await self._back(pressed)
            else:
                await self.choose(pressed, index - 1, draft)

        if items:
            multi = step in ("areas", "mains")
            options = [
                discord.SelectOption(label=label, value=key, description=hint, default=key in selected)
                for key, label, hint in items
            ]
            menu = discord.ui.Select(
                placeholder={
                    "clan": "Choose a clan", "areas": "Choose one or more areas", "mains": "Choose Main roles (optional)",
                    "rank": "Choose a rank",
                }[step],
                min_values=0 if step == "mains" else 1, max_values=len(options) if multi else 1,
                options=options, row=0,
            )

            async def picked(selection):
                values = [option.value for option in options if option.value in menu.values]
                revised = dict(draft)
                if multi:
                    revised[step] = values
                    if step == "areas":
                        revised["mains"] = [key for key in revised["mains"] if MAINS[key][0] in values]
                elif values:
                    revised[step] = "" if values[0] == option_for_core else values[0]
                    if step == "rank":
                        revised["rank_chosen"] = True
                await self.choose(selection, index, revised, rank_only=rank_only)

            menu.callback = picked
            view.add_item(menu)
        elif step == "mains":
            embed.description = "No Main specialisations match these areas."

        ready = step == "mains" or any(key in selected for key, _, _ in items)
        label = "Continue" if index + 1 < len(self.steps) else "Add assessment" if self.final else "Add details"
        if rank_only:
            label = "Review changes"
        view.button(label, next_step, style=discord.ButtonStyle.primary, disabled=not ready)
        view.button("Back", back)
        if step == "rank":
            view.add_item(discord.ui.Button(
                label="Leadership structure", url=presentation._link_url(LEADERSHIP_STRUCTURE_CHANNEL), row=1,
            ))
        await self._show(interaction, embed, view)

    async def preview(self, interaction: discord.Interaction, draft: dict, *, checked: bool = False) -> None:
        member = self.member
        if not checked:
            await interaction.response.defer(ephemeral=True)
            try:
                row = await self.cog._row(self.row["key"])
                _, _, member = await self.cog._guard(interaction, row, self.row["rev"], self.action)
            except Refuse as error:
                await warn(interaction, str(error))
                return
            except discord.HTTPException:
                await warn(interaction, "Couldn't check the application right now. Try again.")
                return
        label = "Final Leadership Proposal" if self.final else "Candidacy Proposal"
        embed = presentation._embed(label, member=member)
        _add_applicant(embed, self.row, member)
        _plan_fields(embed, draft, self.blank, self.clock, final=self.final, show_notes=True, show_days=not self.final)
        can_submit = True
        reviewed = None
        if self.deciding:
            if self.final and not draft["rank"]:
                embed.description = "Choose a rank to review the role changes."
                can_submit = False
            else:
                try:
                    add, remove = self.cog.development.proposal_roles(member, {**self.row, **draft})
                    removed = {role.id for role in remove}
                    retained = set(CLANS.values()) - removed if self.final else set()
                    kept = [role for role in member.roles if role.id in retained]
                    _role_fields(embed, add, remove, kept)
                    reviewed = (tuple(role.id for role in add), tuple(role.id for role in remove))
                except ValueError as error:
                    presentation._field(embed, "Approval Blocked", str(error))
                    can_submit = False
        else:
            embed.description = "Check the details before sending this to Core."

        view = PlanView(self.actor_id)

        async def submit(pressed):
            await pressed.response.defer(ephemeral=True)
            proposal = {key: draft[key] for key in self.draft}
            if reviewed is not None:
                proposal["reviewed_roles"] = reviewed
            await self.cog.dev_plan(pressed, self.row["key"], self.row["rev"], self.action, proposal)

        async def edit(pressed):
            await self.choose(pressed, 0, draft)

        async def choose_rank(pressed):
            await self.choose(pressed, self.steps.index("rank"), draft, rank_only=True)

        async def send_back(pressed):
            await self.cog.dev_click(pressed, self.row["key"], self.row["rev"], "return_proposal")

        if can_submit:
            label = "Confirm appointment" if self.final else "Confirm candidacy"
            if not self.deciding:
                label = "Send to Core"
            view.button(label, submit, style=discord.ButtonStyle.success, row=0)
        elif self.final and not draft["rank"]:
            view.button("Choose rank", choose_rank, style=discord.ButtonStyle.primary, row=0)
        view.button("Edit proposal", edit, row=0)
        if self.deciding:
            view.button("Discuss further", send_back, row=1)
        view.button("Back to application", self._back, row=1)
        await self._show(interaction, embed, view)


class ProposalNotes(discord.ui.Modal):
    def __init__(self, flow: ProposalFlow, draft: dict):
        super().__init__(title="Leadership assessment" if flow.final else "Candidacy details")
        self.flow, self.draft = flow, draft
        key = "assessment" if flow.final else "responsibilities"
        self.note = discord.ui.TextInput(
            label="Why are they ready for this role?" if flow.final else "What did they agree to take on?",
            placeholder=None if flow.final else "Shared with the applicant after approval",
            style=discord.TextStyle.paragraph, default=draft[key], max_length=NOTE_LIMIT,
        )
        self.add_item(self.note)
        if not flow.final:
            days = draft["review_days"]
            self.days = discord.ui.TextInput(
                label="Days after approval until first check-in", default=str(days) if days else None,
                min_length=1, max_length=3,
            )
            self.add_item(self.days)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.flow.actor_id != interaction.user.id:
            await warn(interaction, "Open the application to make your own review.")
            return
        note = self.note.value.strip()
        if not note:
            await warn(interaction, "Enter an assessment." if self.flow.final else "Enter the agreed responsibilities.")
            return
        draft = dict(self.draft)
        if self.flow.final:
            draft["assessment"] = note
        else:
            days = self.days.value.strip()
            if not days.isascii() or not days.isdecimal() or not 1 <= int(days) <= 365:
                await warn(interaction, "Enter a whole number of days, 1 to 365.")
                return
            draft.update(responsibilities=note, review_days=int(days))
        await self.flow.preview(interaction, draft)


async def open_plan(interaction, cog, row, member, blank, clock, action) -> None:
    await ProposalFlow(cog, row, member, blank, clock, action, interaction.user.id).begin(interaction)
