"""Private clan and account selection from the monthly helper post."""

import discord

from elbow_helper.configuration.roles import CORE, HELPER_CWL_BASE_ROLE_ID, LEAD_CWL_ROLE_ID
from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE, deny
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL, PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseTimeoutView


MENU_TIMEOUT_SECONDS = 14 * 60


class _ShownMessage:
    """Edits the message an interaction showed, for as long as its token lives."""

    def __init__(self, interaction):
        self.interaction = interaction

    async def edit(self, **kwargs):
        await self.interaction.edit_original_response(**kwargs)


def _menu_view(interaction):
    return BaseTimeoutView(timeout=MENU_TIMEOUT_SECONDS).bind_message(_ShownMessage(interaction))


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
            self.change.emoji = _emoji(emojis, 'refresh')

    @discord.ui.button(label='Pick My Clans', style=discord.ButtonStyle.success, custom_id='cwl:helpers:pick')
    async def pick(self, interaction, button):
        await self._begin(interaction, change=False)

    @discord.ui.button(label='Change a Clan', style=discord.ButtonStyle.secondary, custom_id='cwl:helpers:change')
    async def change(self, interaction, button):
        await self._begin(interaction, change=True)

    async def _begin(self, interaction, *, change):
        season = self.cog._latest_helper_signup()
        if season is None or interaction.message.id != self.cog._helper_state(season).get('message_id'):
            return await interaction.response.send_message(DEFAULT_FAILURE_MESSAGE, ephemeral=True)
        lead = change and may_move_helpers(interaction.user)
        if change and not lead and self.cog._open_helper_season() != season:
            return await deny(interaction)
        if not self.cog._may_edit_helper_picks(interaction.user, season, interaction.user.id, allow_move=change):
            return await interaction.response.send_message(DEFAULT_FAILURE_MESSAGE, ephemeral=True)
        if lead:
            view = _menu_view(interaction)
            menu = discord.ui.UserSelect()

            async def select_member(selection):
                member = menu.values[0]
                view.stop()
                if (not isinstance(member, discord.Member) or not (
                    member.get_role(HELPER_CWL_BASE_ROLE_ID)
                    or str(member.id) in self.cog._helper_state(season)['members']
                )):
                    return await selection.response.edit_message(content=DEFAULT_FAILURE_MESSAGE, view=None)
                await HelperPickFlow(self.cog, season, member.id).show_clans(selection, edit=True)

            menu.callback = select_member
            view.add_item(menu)
            return await interaction.response.send_message(view=view, ephemeral=True)
        await HelperPickFlow(self.cog, season, interaction.user.id, allow_move=change).show_clans(interaction)


class HelperPickFlow:
    def __init__(self, cog, season, member_id, *, allow_move=True):
        self.cog = cog
        self.season = season
        self.member_id = member_id
        self.allow_move = allow_move
        self.original = cog._helper_state(season)['members'].get(str(member_id), {})
        self.clans = ()
        self.accounts = []
        self.picks = {}

    async def show_clans(self, interaction, *, edit=False):
        options = self.cog._helper_clan_options()
        if not options or not self.cog._may_edit_helper_picks(
            interaction.user, self.season, self.member_id, allow_move=self.allow_move,
        ):
            if edit:
                return await interaction.response.edit_message(content=DEFAULT_FAILURE_MESSAGE, view=None)
            return await interaction.response.send_message(DEFAULT_FAILURE_MESSAGE, ephemeral=True)
        for option in options:
            option.default = option.value in self.original
        self.clans = tuple(option.value for option in options if option.default)
        menu = discord.ui.Select(placeholder='Pick your clans', min_values=0,
                                 max_values=min(4, len(options)), options=options)
        view = _menu_view(interaction).add_item(menu)

        async def select_clans(selection):
            selected = set(menu.values)
            self.clans = tuple(option.value for option in options if option.value in selected)
            await selection.response.defer()
            view.stop()
            if not self.clans:
                await self.cog._save_helper_picks(selection, self)
                return
            self.accounts = await self.cog._linked_helper_accounts(self.member_id)
            if len(self.accounts) < len(self.clans):
                return await selection.edit_original_response(content=DEFAULT_FAILURE_MESSAGE, view=None)
            await self._show_account(selection, 0)

        menu.callback = select_clans
        question = 'Where will you help this CWL?'
        if edit:
            await interaction.response.edit_message(content=question, view=view)
        else:
            await interaction.response.send_message(question, view=view, ephemeral=True)

    async def _show_account(self, interaction, index, page=0):
        code = self.clans[index]
        if not self.cog._may_edit_helper_picks(
            interaction.user, self.season, self.member_id, allow_move=self.allow_move,
        ):
            return await interaction.edit_original_response(content=DEFAULT_FAILURE_MESSAGE, view=None)
        chosen = {tag for tag, _ in self.picks.values()}
        accounts = [account for account in self.accounts if account.player_tag not in chosen]
        available = {account.player_tag: account.player_name for account in accounts}
        view = _menu_view(interaction)
        menu = discord.ui.Select(placeholder='Choose an account', options=[
            discord.SelectOption(label=account.player_name, value=account.player_tag,
                                 description=f'TH{account.townhall}' if account.townhall else None)
            for account in accounts[page * 25:(page + 1) * 25]
        ])

        async def select_account(selection):
            await selection.response.defer()
            view.stop()
            tag = menu.values[0]
            self.picks[code] = (tag, available[tag])
            if len(self.picks) == len(self.clans):
                await self.cog._save_helper_picks(selection, self)
            else:
                await self._show_account(selection, index + 1)

        menu.callback = select_account
        view.add_item(menu)
        for label, destination in ((PREV_PAGE_LABEL, page - 1), (NEXT_PAGE_LABEL, page + 1)):
            if 0 <= destination < (len(accounts) + 24) // 25:
                button = discord.ui.Button(label=label)

                async def turn(selection, target=destination):
                    await selection.response.defer()
                    view.stop()
                    await self._show_account(selection, index, target)

                button.callback = turn
                view.add_item(button)
        clan = self.cog._helper_clan_name(code)
        await interaction.edit_original_response(
            content=f'Which account will be in {clan}? ({index + 1} of {len(self.clans)})', view=view,
        )
