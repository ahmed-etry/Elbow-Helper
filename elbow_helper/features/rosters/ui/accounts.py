"""Account selection for signups, opt-outs and bulk additions."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.views import BaseTimeoutView
from elbow_helper.infrastructure.discord.views import linked_account_option
from ..config import ROSTER_SELECTOR_PAGE_SIZE
from ..models import LinkedAccount

if TYPE_CHECKING:
    from ..cog import Rosters


class AccountSelect(discord.ui.Select):
    def __init__(
        self,
        accounts: list[LinkedAccount],
        *,
        mode: str,
        row: int,
    ):
        options = [
            linked_account_option(account)
            for account in accounts[:ROSTER_SELECTOR_PAGE_SIZE]
        ]
        super().__init__(
            placeholder=(
                "Select accounts to remove"
                if mode == "remove"
                else "Select accounts"
            ),
            min_values=1,
            max_values=len(options),
            options=options,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, AccountPickerView):
            if view.lead_override:
                await view.select_accounts(interaction, list(self.values))
            else:
                await view.submit(interaction, list(self.values))


class AccountPickerMemberSelect(discord.ui.UserSelect):
    def __init__(self):
        super().__init__(
            placeholder="Select another member",
            min_values=1,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if not isinstance(view, AccountPickerView):
            return
        member = self.values[0]
        await view.cog.show_account_picker(
            interaction,
            view.roster_id,
            mode=view.mode,
            member_id=member.id,
            lead_override=True,
            edit_response=True,
        )


class AccountPickerView(BaseTimeoutView):
    def __init__(
        self,
        cog: "Rosters",
        roster_id: int,
        *,
        member_id: int,
        accounts: list[LinkedAccount],
        mode: str,
        lead_override: bool,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.roster_id = roster_id
        self.member_id = member_id
        self.mode = mode
        self.lead_override = lead_override
        accounts = sorted(
            accounts,
            key=lambda account: (
                -account.townhall,
                -account.hero_sum,
                account.player_name.casefold(),
                account.player_tag,
            ),
        )
        self.accounts = {account.player_tag: account for account in accounts}
        self.selected_tags: set[str] = set()
        if lead_override:
            self.add_item(AccountPickerMemberSelect())
        self.account_select = AccountSelect(
            accounts,
            mode=mode,
            row=1 if lead_override else 0,
        )
        self.add_item(self.account_select)
        if lead_override:
            self.confirm_button = discord.ui.Button(
                label="Add",
                style=discord.ButtonStyle.success,
                disabled=True,
                row=2,
            )
            self.confirm_button.callback = self.confirm
            self.add_item(self.confirm_button)
            self.deselect_button = discord.ui.Button(
                label="Deselect",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=2,
            )
            self.deselect_button.callback = self.deselect
            self.add_item(self.deselect_button)
            bulk_add = discord.ui.Button(
                label="Bulk add",
                style=discord.ButtonStyle.secondary,
                row=2,
            )
            bulk_add.callback = self.bulk_add
            self.add_item(bulk_add)

    async def select_accounts(
        self,
        interaction: discord.Interaction,
        player_tags: list[str],
    ) -> None:
        self.selected_tags = set(player_tags)
        for option in self.account_select.options:
            option.default = option.value in self.selected_tags
        self.confirm_button.disabled = not self.selected_tags
        self.deselect_button.disabled = not self.selected_tags
        await interaction.response.edit_message(view=self)

    async def deselect(self, interaction: discord.Interaction) -> None:
        self.selected_tags.clear()
        for option in self.account_select.options:
            option.default = False
        self.confirm_button.disabled = True
        self.deselect_button.disabled = True
        await interaction.response.edit_message(view=self)

    async def bulk_add(self, interaction: discord.Interaction) -> None:
        if not self.cog.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.send_modal(
            BulkRosterAddModal(self.cog, self.roster_id)
        )

    async def confirm(self, interaction: discord.Interaction) -> None:
        await self.submit(interaction, sorted(self.selected_tags))

    async def submit(self, interaction: discord.Interaction, player_tags: list[str]) -> None:
        if interaction.user.id != self.member_id and not (
            self.lead_override and self.cog.is_lead(interaction.user)
        ):
            await deny(interaction, action="change these signups")
            return
        await self.cog.apply_account_selection(
            interaction,
            self.roster_id,
            member_id=self.member_id,
            player_tags=player_tags,
            mode=self.mode,
            account_snapshots=self.accounts,
            bypass_min_townhall=self.lead_override,
        )


class BulkRosterAddModal(discord.ui.Modal, title="Bulk add accounts"):
    player_tags = discord.ui.TextInput(
        label="Player tags",
        placeholder="#PYLQ2 #G8R9V",
        style=discord.TextStyle.paragraph,
        max_length=2000,
    )

    def __init__(self, cog: "Rosters", roster_id: int):
        super().__init__()
        self.cog = cog
        self.roster_id = roster_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.bulk_add_roster_accounts(
            interaction,
            self.roster_id,
            str(self.player_tags.value),
        )


class RosterTargetMemberSelect(discord.ui.UserSelect):
    def __init__(self):
        super().__init__(placeholder="Select a member", min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, RosterTargetMemberView):
            member = self.values[0]
            await view.cog.show_account_picker(
                interaction,
                view.roster_id,
                mode="signup",
                member_id=member.id,
                lead_override=True,
                edit_response=True,
            )


class RosterTargetMemberView(BaseTimeoutView):
    def __init__(self, cog: "Rosters", roster_id: int):
        super().__init__(timeout=180)
        self.cog = cog
        self.roster_id = roster_id
        self.add_item(RosterTargetMemberSelect())
        bulk_add = discord.ui.Button(
            label="Bulk add",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        bulk_add.callback = self.bulk_add
        self.add_item(bulk_add)

    async def bulk_add(self, interaction: discord.Interaction) -> None:
        if not self.cog.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.send_modal(BulkRosterAddModal(self.cog, self.roster_id))
