"""Persistent waiting buttons and private account selection."""

from __future__ import annotations

import discord

from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE, fail
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL, PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseTimeoutView, linked_account_option


class WaitingView(BaseTimeoutView):
    def __init__(self, code):
        super().__init__(timeout=None)
        self.code = code
        button = discord.ui.Button(
            label="I'm Waiting Too",
            custom_id=f"clan_transfers:wait:{code}",
            style=discord.ButtonStyle.success,
        )
        button.callback = self.wait
        self.add_item(button)

    async def wait(self, interaction):
        cog = interaction.client.get_cog("ClanTransfers")
        if cog is None:
            await fail(interaction)
            return
        await cog.show_transfer_request(interaction, self.code, via="button")


class TransferAccountPicker(BaseTimeoutView):
    def __init__(self, code, member_id, accounts, page=0):
        super().__init__(timeout=180)
        self.code, self.member_id, self.accounts, self.page = code, member_id, accounts, page
        select = discord.ui.Select(
            placeholder="Select one or more",
            options=[linked_account_option(account) for account in accounts[page * 25:(page + 1) * 25]],
        )
        select.max_values = len(select.options)
        select.callback = self.submit
        self.select = select
        self.add_item(select)
        for step, label in ((-1, PREV_PAGE_LABEL), (1, NEXT_PAGE_LABEL)):
            if 0 <= page + step <= (len(accounts) - 1) // 25:
                button = discord.ui.Button(label=label)
                async def turn_page(interaction, target=page + step):
                    view = TransferAccountPicker(code, member_id, accounts, target)
                    await interaction.response.edit_message(view=view)
                    view.bind_message(interaction.message)
                    self.stop()
                button.callback = turn_page
                self.add_item(button)

    async def interaction_check(self, interaction):
        return interaction.user.id == self.member_id

    async def submit(self, interaction):
        cog = interaction.client.get_cog("ClanTransfers")
        if cog is None:
            await fail(interaction)
            return
        await interaction.response.defer()
        self.stop()
        result = await cog.request_transfer(self.code, self.member_id, requested=tuple(self.select.values), via="button")
        if result.choices:
            view = TransferAccountPicker(self.code, self.member_id, result.choices)
            view.bind_message(await interaction.edit_original_response(view=view))
        else:
            await interaction.edit_original_response(content=result.reply or DEFAULT_FAILURE_MESSAGE, view=None)
