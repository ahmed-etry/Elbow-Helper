"""Private clan and account selection from the monthly helper post."""

import asyncio
from collections import Counter

import discord

from elbow_helper.configuration.roles import CORE, HELPER_CWL_BASE_ROLE_ID, LEAD_CWL_ROLE_ID
from elbow_helper.infrastructure.discord.interactions import (
    DEFAULT_FAILURE_MESSAGE, deny, fail, is_unknown_interaction_error, log_interaction_error,
)
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL, PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseTimeoutView


MENU_TIMEOUT_SECONDS = 14 * 60
MAX_CLANS = 4
SELECT_LIMIT = 25


class _ShownMessage:
    """Edits the message an interaction showed, for as long as its token lives."""

    def __init__(self, interaction):
        self.interaction = interaction

    async def edit(self, **kwargs):
        await self.interaction.edit_original_response(**kwargs)


def text_view(text):
    return discord.ui.LayoutView(timeout=None).add_item(discord.ui.TextDisplay(text))


class _EditorView(discord.ui.LayoutView):
    def __init__(self, interaction):
        super().__init__(timeout=MENU_TIMEOUT_SECONDS)
        self.shown = _ShownMessage(interaction)

    async def on_error(self, interaction, error, item, /):
        log_interaction_error(interaction, error, source=f'{self.__class__.__name__}.{item.__class__.__name__}')
        if not is_unknown_interaction_error(error):
            await fail(interaction)

    async def on_timeout(self):
        for child in self.walk_children():
            if hasattr(child, 'disabled'):
                child.disabled = True
        try:
            await self.shown.edit(view=self)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


def _emoji(catalog, name):
    token = catalog.get(name) if name else None
    return discord.PartialEmoji.from_str(token) if token else None


def may_move_helpers(actor):
    return bool(actor.get_role(LEAD_CWL_ROLE_ID) or any(actor.get_role(role_id) for role_id in CORE))


class HelperPostView(BaseTimeoutView):
    def __init__(self, cog, emojis=None, *, is_open=True):
        super().__init__(timeout=None)
        self.cog = cog
        if not is_open:
            self.pick.disabled = True
            self.pick.style = discord.ButtonStyle.secondary
        if emojis is not None:
            self.pick.emoji = _emoji(emojis, 'war_sword')
            self.change.emoji = _emoji(emojis, 'war_shield')

    @discord.ui.button(label='Pick My Clans', style=discord.ButtonStyle.success, custom_id='cwl:helpers:pick')
    async def pick(self, interaction, button):
        await self._begin(interaction, change=False)

    @discord.ui.button(label='Manage Helpers', style=discord.ButtonStyle.secondary, custom_id='cwl:helpers:change')
    async def change(self, interaction, button):
        await self._begin(interaction, change=True)

    async def _begin(self, interaction, *, change):
        season = self.cog._latest_helper_signup()
        if season is None or interaction.message.id != self.cog._helper_state(season).get('message_id'):
            return await interaction.response.send_message(DEFAULT_FAILURE_MESSAGE, ephemeral=True)
        if change and not may_move_helpers(interaction.user):
            return await deny(interaction)
        if not change and not interaction.user.get_role(HELPER_CWL_BASE_ROLE_ID):
            return await deny(interaction, action="pick helper clans")
        if not self.cog._may_edit_helper_picks(interaction.user, season, interaction.user.id, allow_move=change):
            return await interaction.response.send_message(DEFAULT_FAILURE_MESSAGE, ephemeral=True)
        if change:
            helpers = _helper_choices(self.cog, interaction.guild, season)
            if not helpers:
                return await interaction.response.send_message('No CWL helpers found.', ephemeral=True)
            view = HelperChooserView(self.cog, season, interaction, helpers)
            return await interaction.response.send_message(view=view, ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await HelperPickFlow(self.cog, season, interaction.user.id, allow_move=False).start(interaction)


def _is_helper_choice(cog, season, member):
    return bool(member.get_role(HELPER_CWL_BASE_ROLE_ID)
                or str(member.id) in cog._helper_state(season)['members'])


def _helper_choices(cog, guild, season):
    return sorted((member for member in guild.members if _is_helper_choice(cog, season, member)),
                  key=lambda member: (member.display_name.casefold(), member.id))


class HelperChooserView(BaseTimeoutView):
    """Private list of CWL helpers for a lead to open in the editor."""

    def __init__(self, cog, season, interaction, helpers):
        super().__init__(timeout=MENU_TIMEOUT_SECONDS)
        self.bind_message(_ShownMessage(interaction))
        self.cog = cog
        self.season = season
        self.helpers = helpers
        self.page = 0
        self._build()

    def _build(self):
        self.clear_items()
        pages = -(-len(self.helpers) // SELECT_LIMIT)
        self.page = min(self.page, pages - 1)
        shown = self.helpers[self.page * SELECT_LIMIT:(self.page + 1) * SELECT_LIMIT]
        repeated = {name for name, count in Counter(
            member.display_name.casefold() for member in self.helpers).items() if count > 1}
        menu = discord.ui.Select(placeholder='Choose a CWL helper', options=[
            discord.SelectOption(
                label=member.display_name[:100], value=str(member.id),
                description=member.name[:100] if member.display_name.casefold() in repeated else None,
            ) for member in shown
        ])
        menu.callback = self._selected
        self.add_item(menu)
        for label, destination in ((PREV_PAGE_LABEL, self.page - 1), (NEXT_PAGE_LABEL, self.page + 1)):
            if 0 <= destination < pages:
                button = discord.ui.Button(label=label)
                button.callback = self._turn(destination)
                self.add_item(button)

    def _turn(self, destination):
        async def callback(interaction):
            if not may_move_helpers(interaction.user):
                self.stop()
                return await deny(interaction)
            self.page = destination
            self._build()
            await interaction.response.edit_message(view=self)
        return callback

    async def _selected(self, selection):
        self.stop()
        if not may_move_helpers(selection.user):
            return await deny(selection)
        member = selection.guild.get_member(int(selection.data['values'][0]))
        if (member is None or self.cog._latest_helper_signup() != self.season
                or not _is_helper_choice(self.cog, self.season, member)):
            return await selection.response.edit_message(content=DEFAULT_FAILURE_MESSAGE, view=None)
        await selection.response.defer()
        subject = None if member.id == selection.user.id else member.display_name
        await HelperPickFlow(self.cog, self.season, member.id, subject=subject).start(selection)


class HelperPickFlow:
    """One private editor. Nothing is stored until Save."""

    def __init__(self, cog, season, member_id, *, allow_move=True, subject=None):
        self.cog = cog
        self.season = season
        self.member_id = member_id
        self.allow_move = allow_move
        self.subject_name = subject
        self.subject = subject and discord.utils.escape_mentions(discord.utils.escape_markdown(subject))
        self.original = {code: list(pick) for code, pick in cog._helper_state(season)['members'].get(
            str(member_id), {}).items()}
        self.accounts = []
        self.clans = ()
        self.assign = {}
        self.pages = {}
        self.picks = {}
        self._order = ()
        self._view = None
        self._lock = asyncio.Lock()

    async def start(self, interaction):
        options = self.cog._helper_clan_options()
        if not options or not self._may_edit(interaction):
            return await self._finish(interaction, DEFAULT_FAILURE_MESSAGE)
        self.accounts = await self.cog._linked_helper_accounts(self.member_id)
        self._order = tuple(option.value for option in options)
        self.clans = tuple(code for code in self._order if code in self.original)
        linked = {account.player_tag for account in self.accounts}
        self.assign = {}
        for code in self.clans:
            tag = self.original[code][0]
            self.assign[code] = tag if tag in linked and tag not in self.assign.values() else None
        await self._render(interaction)

    def _may_edit(self, interaction):
        return self.cog._may_edit_helper_picks(
            interaction.user, self.season, self.member_id, allow_move=self.allow_move,
        )

    def _say(self, you, other):
        return you if self.subject is None else other.replace('{name}', self.subject)

    def _ready(self):
        if not self.clans:
            return bool(self.original)
        return all(self.assign.get(code) for code in self.clans)

    def _set_clans(self, values):
        selected = set(values)
        self.clans = tuple(code for code in self._order if code in selected)
        linked = {account.player_tag for account in self.accounts}
        assign = {code: self.assign[code] for code in self.clans if code in self.assign}
        for code in self.clans:
            if code not in assign:
                tag = self.original.get(code, [None])[0]
                assign[code] = tag if tag in linked and tag not in assign.values() else None
        self.assign = assign

    def _set_account(self, code, tag):
        if tag not in {account.player_tag for account in self.accounts}:
            return
        for other, other_tag in self.assign.items():
            if other != code and other_tag == tag:
                self.assign[other] = self.assign.get(code)
        self.assign[code] = tag

    def _handler(self, view, apply):
        async def callback(interaction):
            await interaction.response.defer()
            async with self._lock:
                if view is not self._view:
                    return
                if not self._may_edit(interaction):
                    return await self._finish(interaction, DEFAULT_FAILURE_MESSAGE)
                apply()
                await self._render(interaction)
        return callback

    async def _finish(self, interaction, text):
        if self._view is not None:
            self._view.stop()
            self._view = None
        await interaction.edit_original_response(view=text_view(text), allowed_mentions=discord.AllowedMentions.none())

    def _account_options(self, code):
        assigned = self.assign.get(code)
        repeated = {name for name, count in Counter(
            account.player_name.casefold() for account in self.accounts).items() if count > 1}
        pages = 1
        accounts = self.accounts
        page = 0
        if len(accounts) > SELECT_LIMIT:
            current = next((account for account in accounts if account.player_tag == assigned), None)
            others = [account for account in accounts if account is not current]
            size = SELECT_LIMIT - (current is not None)
            pages = -(-len(others) // size)
            page = min(self.pages.get(code, 0), pages - 1)
            accounts = ([current] if current else []) + others[page * size:(page + 1) * size]

        def option(account):
            details = [f'TH{account.townhall}'] if account.townhall else []
            if account.player_name.casefold() in repeated:
                details.append(account.player_tag)
            return discord.SelectOption(
                label=account.player_name[:100], value=account.player_tag,
                description=' · '.join(details)[:100] or None, default=account.player_tag == assigned,
            )
        return [option(account) for account in accounts], page, pages

    async def _render(self, interaction):
        view = _EditorView(interaction)
        no_accounts = self._say('You have no linked Clash accounts.', '{name} has no linked Clash accounts.')
        if not self.accounts and not self.original:
            view.add_item(discord.ui.TextDisplay(no_accounts))
        else:
            view.add_item(discord.ui.TextDisplay(
                self._say('Where will you help this CWL?', 'Where will {name} help this CWL?')))
            if not self.accounts:
                view.add_item(discord.ui.TextDisplay(no_accounts))
            options = self.cog._helper_clan_options()
            for option in options:
                option.default = option.value in self.clans
            limit = max(1, min(MAX_CLANS, len(options), max(len(self.accounts), len(self.clans))))
            placeholder = 'Choose your clans' if self.subject is None else f"Choose {self.subject_name}'s clans"
            menu = discord.ui.Select(placeholder=placeholder[:150], min_values=0, max_values=limit,
                                     options=options)
            menu.callback = self._handler(view, lambda: self._set_clans(menu.values))
            view.add_item(discord.ui.ActionRow(menu))
            if self.accounts:
                for code in self.clans:
                    self._add_account_rows(view, code)
            if self.clans or self.original:
                save = discord.ui.Button(label='Save', style=discord.ButtonStyle.success, disabled=not self._ready())
                save.callback = self._save(view)
                view.add_item(discord.ui.ActionRow(save))
        if self._view is not None:
            self._view.stop()
        self._view = view
        await interaction.edit_original_response(view=view, allowed_mentions=discord.AllowedMentions.none())

    def _add_account_rows(self, view, code):
        options, page, pages = self._account_options(code)
        view.add_item(discord.ui.TextDisplay(f'**{self.cog._helper_clan_name(code)}**'))
        menu = discord.ui.Select(placeholder='Choose an account', options=options)
        menu.callback = self._handler(view, lambda: self._set_account(code, menu.values[0]))
        view.add_item(discord.ui.ActionRow(menu))
        buttons = []
        for label, destination in ((PREV_PAGE_LABEL, page - 1), (NEXT_PAGE_LABEL, page + 1)):
            if 0 <= destination < pages:
                button = discord.ui.Button(label=label)
                button.callback = self._handler(view, lambda target=destination: self.pages.__setitem__(code, target))
                buttons.append(button)
        if buttons:
            view.add_item(discord.ui.ActionRow(*buttons))

    def _save(self, view):
        async def callback(interaction):
            await interaction.response.defer()
            async with self._lock:
                if view is not self._view or not self._ready():
                    return
                if not self._may_edit(interaction):
                    return await self._finish(interaction, DEFAULT_FAILURE_MESSAGE)
                names = {account.player_tag: account.player_name for account in self.accounts}
                self.picks = {code: (self.assign[code], names[self.assign[code]]) for code in self.clans}
                self._view = None
                view.stop()
                await self.cog._save_helper_picks(interaction, self)
        return callback
