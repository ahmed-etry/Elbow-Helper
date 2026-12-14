"""Persistent list controls and private application views."""

from __future__ import annotations

import time

import discord

from elbow_helper.configuration.channels import LEADERSHIP_STRUCTURE_CHANNEL, SPECIALISATIONS_CHANNEL
from elbow_helper.configuration.roles import CORE
from elbow_helper.infrastructure.discord.interactions import deny, warn

from .model import NOTE_LIMIT
from .presentation import _link_url
from .roles import TRACKS, _ids

LIST_ID = "support:dev:list"

MAX_OPTIONS = 25

BUTTONS = {
    "claim": ("Follow up", discord.ButtonStyle.primary),
    "mentor": ("Help this intern", discord.ButtonStyle.primary),
    "start": ("Start internship", discord.ButtonStyle.success),
    "request": ("Request approval", discord.ButtonStyle.primary),
    "approve": ("Approve", discord.ButtonStyle.secondary),
    "review": ("Request review", discord.ButtonStyle.primary),
    "remind": ("Remind me", discord.ButtonStyle.secondary),
    "extend": ("Extend internship", discord.ButtonStyle.secondary),
    "handback": ("Ask someone else to take over", discord.ButtonStyle.secondary),
    "sendback": ("Discuss further", discord.ButtonStyle.secondary),
    "decline": ("Stop follow-up", discord.ButtonStyle.danger),
    "end": ("End without promotion", discord.ButtonStyle.danger),
}

ROW_PLANS = {
    "open": (("link", "role", "claim"),),
    "claimed": (("link", "role", "start"), ("remind", "handback", "decline")),
    "intern": (("review", "mentor", "role", "approve", "request", "extend"), ("handback", "end")),
    "requested": (("role", "approve", "sendback"), ("end",)),
}

MODAL_ACTIONS = {
    "remind": ("Reminder", "Days from today until reminder"),
    "extend": ("Check-in", "Days from today until check-in"),
    "start": ("Start internship", "Days from today until first check-in"),
    "mentor": ("Help this intern", "Days from today until first check-in"),
    "request": ("Request approval", None),
    "sendback": ("Discuss further", "Days from today until next check-in"),
    "extend_candidate": ("Extend candidacy", "Days from today until next check-in"),
    "return_proposal": ("Discuss further", "Days from today until next check-in"),
}

NOTE_LABELS = {
    "start": "Agreed task",
    "mentor": "Agreed task",
    "request": "Why are they ready for the role?",
    "sendback": "What should they work on together?",
    "return_proposal": "What needs to change?",
}


def _application_dm_view(row: dict, member_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(OpenApplicationButton(row["key"], member_id))
    return view


class ListView(discord.ui.View):
    """The persistent button on notices and intros; the list it opens is private."""

    def __init__(self, cog, label: str = "Internships"):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(self._button(label))

    def _button(self, label: str) -> discord.ui.Button:
        button = discord.ui.Button(label=label, style=discord.ButtonStyle.primary, custom_id=LIST_ID, row=0)
        button.callback = self._pressed
        return button

    async def _pressed(self, interaction: discord.Interaction):
        await self.cog.dev_list(interaction)


class IntroView(ListView):
    def __init__(self, cog):
        super().__init__(cog)
        self.add_item(discord.ui.Button(label="Roles", url=_link_url(SPECIALISATIONS_CHANNEL), row=0))
        self.add_item(discord.ui.Button(label="Structure", url=_link_url(LEADERSHIP_STRUCTURE_CHANNEL), row=0))


class ActionButton(discord.ui.Button):
    def __init__(self, cog, key: str, rev: int, action: str, label: str | None = None):
        text, style = BUTTONS[action]
        super().__init__(label=label or text, style=style)
        self.cog, self.key, self.rev, self.action = cog, key, rev, action

    async def callback(self, interaction: discord.Interaction):
        await self.cog.dev_click(interaction, self.key, self.rev, self.action)


class OpenApplicationButton(discord.ui.DynamicItem[discord.ui.Button],
                            template=r"support:application:(?P<key>(?:[0-9]{15,20}|existing:[0-9]{15,20}:[a-z_]+)):(?P<member>[0-9]{15,20})"):
    def __init__(self, key: str, member_id: int):
        self.key, self.member_id = key, member_id
        super().__init__(discord.ui.Button(label="Open application", style=discord.ButtonStyle.primary,
                                           custom_id=f"support:application:{key}:{member_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["key"], int(match["member"]))

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.member_id or interaction.guild is not None:
            await interaction.response.defer(ephemeral=True)
            return
        cog = interaction.client.get_cog("SupportActions")
        if cog is None:
            await warn(interaction, "That isn't available here.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await cog.dev_open_dm(interaction, self.key, self.member_id)


class ApplicationNoticeButton(discord.ui.DynamicItem[discord.ui.Button],
                              template=r"support:app-notice:(?P<member>[0-9]{15,20})"):
    def __init__(self, member_id: int):
        self.member_id = member_id
        super().__init__(discord.ui.Button(
            label="Open application", style=discord.ButtonStyle.primary,
            custom_id=f"support:app-notice:{member_id}",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["member"]))

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.member_id:
            await interaction.response.defer(ephemeral=True)
            return
        cog = interaction.client.get_cog("SupportActions")
        if cog is None:
            await warn(interaction, "That isn't available here.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if interaction.message is None:
            await warn(interaction, "That isn't available any more. Open the list again.")
            return
        await cog.dev_open_notice(interaction, interaction.message.id, self.member_id)


def _application_notice_view(member_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ApplicationNoticeButton(member_id))
    return view


def _role_button(kind: str) -> discord.ui.Button:
    return discord.ui.Button(
        label="Role details", url=_link_url(SPECIALISATIONS_CHANNEL, TRACKS[kind].role_post),
    )


def _add_import(view: discord.ui.View, cog) -> None:
    button = discord.ui.Button(label="Import tickets", style=discord.ButtonStyle.secondary, row=4)

    async def pressed(interaction: discord.Interaction):
        if not (isinstance(interaction.user, discord.Member) and _ids(interaction.user) & CORE):
            await deny(interaction, action="use this")
            return
        await interaction.response.send_modal(ImportModal(cog))

    button.callback = pressed
    view.add_item(button)


class DetailView(discord.ui.View):
    def __init__(self, cog, row: dict, actions, links, *, own: bool = False):
        super().__init__(timeout=900)
        items: dict[str, discord.ui.Button] = {}
        if links:
            items["link"] = discord.ui.Button(label=links[0][0], url=links[0][1])
        if row["kind"] in TRACKS and (own or row["stage"] in ("open", "claimed") or "mentor" in actions):
            items["role"] = _role_button(row["kind"])
        for action in actions:
            label = None
            if action == "approve":
                label = f"Promote to {TRACKS[row['kind']].label}"
            elif action == "extend" and row["due"] > time.time():
                label = "Change check-in"
            items[action] = ActionButton(cog, row["key"], row["rev"], action, label)
        plan = ROW_PLANS.get(row["stage"], ())
        rows = [[name for name in line if name in items] for line in plan]
        rows.append([name for name in items if not any(name in line for line in plan)])
        for number, line in enumerate(line for line in rows if line):
            for name in line:
                items[name].row = number
                self.add_item(items[name])


class FindMentorView(discord.ui.View):
    def __init__(self, cog, kind: str):
        super().__init__(timeout=900)
        button = discord.ui.Button(label="Ask for help", style=discord.ButtonStyle.primary)

        async def pressed(interaction: discord.Interaction):
            await cog.dev_find_mentor(interaction, kind)
        button.callback = pressed
        self.add_item(button)
        self.add_item(_role_button(kind))


class ChooseView(discord.ui.View):
    def __init__(self, cog, options: list[discord.SelectOption], core: bool, *, own: bool = False):
        super().__init__(timeout=900)
        self.cog = cog
        if options:
            prompt = "Choose an internship" if own else "Choose an application"
            self.select = discord.ui.Select(placeholder=prompt, options=options)
            self.select.callback = self._picked
            self.add_item(self.select)
        if core:
            _add_import(self, cog)

    async def _picked(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.cog.dev_open(interaction, self.select.values[0])


class ConfirmView(discord.ui.View):
    def __init__(self, user_id: int, run, *, label: str | None = None,
                 style: discord.ButtonStyle | None = None):
        super().__init__(timeout=600)
        self.user_id, self.run = user_id, run
        if label:
            self.confirm.label = label
        if style:
            self.confirm.style = style

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await deny(interaction, action="use this")
            return
        self.stop()
        await interaction.response.defer(ephemeral=True)
        await self.run(interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", embed=None, view=None)


class FollowUpModal(discord.ui.Modal):
    def __init__(self, cog, key: str, rev: int, action: str, task: str = ""):
        title, label = MODAL_ACTIONS[action]
        super().__init__(title=title, timeout=900)
        self.note = self.days = None
        if action in NOTE_LABELS:
            self.note = discord.ui.TextInput(
                label=NOTE_LABELS[action], style=discord.TextStyle.paragraph,
                default=task or None, min_length=1, max_length=NOTE_LIMIT,
            )
            self.add_item(self.note)
        if label:
            self.days = discord.ui.TextInput(label=label, placeholder="7", min_length=1, max_length=3)
            self.add_item(self.days)
        self.cog, self.key, self.rev, self.action = cog, key, rev, action

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        note = self.note.value.strip() if self.note is not None else ""
        if self.note is not None and not note:
            await warn(interaction, "Please fill in the text box.")
            return
        days = 0
        if self.days is not None:
            text = self.days.value.strip()
            if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 365):
                await warn(interaction, "Enter a whole number of days, 1 to 365.")
                return
            days = int(text)
        await self.cog.dev_after_days(interaction, self.key, self.rev, self.action, days, note)


class ImportModal(discord.ui.Modal, title="Import tickets"):
    ids = discord.ui.TextInput(label="Ticket channel IDs", style=discord.TextStyle.paragraph, max_length=600)

    def __init__(self, cog):
        super().__init__(timeout=900)
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.cog.dev_import_ask(interaction, self.ids.value)
