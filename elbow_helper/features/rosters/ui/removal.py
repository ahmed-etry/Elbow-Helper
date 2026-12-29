"""Member filtering and account removal for roster leads."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord

from elbow_helper.infrastructure.discord.pagination import ADAPTIVE_JUMP_THRESHOLD
from elbow_helper.infrastructure.discord.pagination import FIRST_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import format_page_footer
from elbow_helper.infrastructure.discord.pagination import LAST_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL
from elbow_helper.infrastructure.discord.pagination import PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseTimeoutView
from ..config import ROSTER_SELECTOR_PAGE_SIZE
from ..models import RosterMember

if TYPE_CHECKING:
    from ..cog import Rosters


class RosterRemovalSelect(discord.ui.Select):
    def __init__(
        self,
        members: list[RosterMember],
        display_names: dict[int, str],
        selected_tags: set[str],
    ):
        options = []
        for member in members:
            discord_name = display_names.get(
                member.discord_user_id,
                str(member.discord_user_id),
            )
            clan = member.clan_code or "No clan"
            townhall = f"TH{member.townhall}" if member.townhall else "TH unknown"
            options.append(
                discord.SelectOption(
                    label=f"{member.player_name} ({member.player_tag})"[:100],
                    value=member.player_tag,
                    description=f"{discord_name} • {clan} • {townhall}"[:100],
                    default=member.player_tag in selected_tags,
                )
            )
        super().__init__(
            placeholder="Select accounts to remove",
            min_values=0,
            max_values=len(options),
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, RosterRemovalView):
            await view.update_selection(interaction, list(self.values))


class RosterRemovalMemberSelect(discord.ui.UserSelect):
    def __init__(self):
        super().__init__(
            placeholder="Filter by member",
            min_values=0,
            max_values=1,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, RosterRemovalView):
            member_id = self.values[0].id if self.values else None
            await view.filter_member(interaction, member_id)


class RosterRemovalView(BaseTimeoutView):
    def __init__(
        self,
        cog: "Rosters",
        roster_id: int,
        members: list[RosterMember],
        display_names: dict[int, str],
        *,
        page: int = 0,
        selected_tags: set[str] | None = None,
        member_filter_id: int | None = None,
    ):
        super().__init__(timeout=180)
        self.cog = cog
        self.roster_id = roster_id
        self.members = members
        self.display_names = display_names
        self.selected_tags = set(selected_tags or ())
        self.member_filter_id = member_filter_id
        self.filtered_members = (
            [member for member in members if member.discord_user_id == member_filter_id]
            if member_filter_id is not None
            else members
        )
        self.add_item(RosterRemovalMemberSelect())
        self.page_count = max(
            1,
            (len(self.filtered_members) + ROSTER_SELECTOR_PAGE_SIZE - 1)
            // ROSTER_SELECTOR_PAGE_SIZE,
        )
        self.page = min(max(page, 0), self.page_count - 1)
        start = self.page * ROSTER_SELECTOR_PAGE_SIZE
        if self.filtered_members:
            self.add_item(
                RosterRemovalSelect(
                    self.filtered_members[start:start + ROSTER_SELECTOR_PAGE_SIZE],
                    display_names,
                    self.selected_tags,
                )
            )

        if self.page_count > 1:
            if self.page_count > ADAPTIVE_JUMP_THRESHOLD:
                first = discord.ui.Button(
                    label=FIRST_PAGE_LABEL,
                    style=discord.ButtonStyle.secondary,
                    disabled=self.page == 0,
                    row=2,
                )
                first.callback = self.first_page
                self.add_item(first)
            previous = discord.ui.Button(
                label=PREV_PAGE_LABEL,
                style=discord.ButtonStyle.secondary,
                disabled=self.page == 0,
                row=2,
            )
            previous.callback = self.previous_page
            self.add_item(previous)
            self.add_item(
                discord.ui.Button(
                    label=format_page_footer(self.page + 1, self.page_count),
                    style=discord.ButtonStyle.secondary,
                    disabled=True,
                    row=2,
                )
            )
            following = discord.ui.Button(
                label=NEXT_PAGE_LABEL,
                style=discord.ButtonStyle.secondary,
                disabled=self.page >= self.page_count - 1,
                row=2,
            )
            following.callback = self.next_page
            self.add_item(following)
            if self.page_count > ADAPTIVE_JUMP_THRESHOLD:
                last = discord.ui.Button(
                    label=LAST_PAGE_LABEL,
                    style=discord.ButtonStyle.secondary,
                    disabled=self.page >= self.page_count - 1,
                    row=2,
                )
                last.callback = self.last_page
                self.add_item(last)

        remove = discord.ui.Button(
            label="Remove",
            style=discord.ButtonStyle.danger,
            disabled=not self.selected_tags,
            row=3,
        )
        remove.callback = self.confirm
        self.add_item(remove)
        deselect = discord.ui.Button(
            label="Deselect",
            style=discord.ButtonStyle.secondary,
            disabled=not self.selected_tags and self.member_filter_id is None,
            row=3,
        )
        deselect.callback = self.deselect
        self.add_item(deselect)

    async def update_selection(
        self,
        interaction: discord.Interaction,
        player_tags: list[str],
    ) -> None:
        start = self.page * ROSTER_SELECTOR_PAGE_SIZE
        page_tags = {
            member.player_tag
            for member in self.filtered_members[start:start + ROSTER_SELECTOR_PAGE_SIZE]
        }
        selected = self.selected_tags - page_tags
        selected.update(player_tags)
        await interaction.response.edit_message(
            view=RosterRemovalView(
                self.cog,
                self.roster_id,
                self.members,
                self.display_names,
                page=self.page,
                selected_tags=selected,
                member_filter_id=self.member_filter_id,
            )
        )

    async def filter_member(
        self,
        interaction: discord.Interaction,
        member_id: int | None,
    ) -> None:
        selected = self.selected_tags
        if member_id is not None:
            allowed = {
                member.player_tag
                for member in self.members
                if member.discord_user_id == member_id
            }
            if not allowed:
                await interaction.response.edit_message(
                    content="That member has no signups.",
                    view=RosterRemovalView(
                        self.cog,
                        self.roster_id,
                        self.members,
                        self.display_names,
                        selected_tags=selected,
                    ),
                )
                return
            selected &= allowed
        view = RosterRemovalView(
            self.cog,
            self.roster_id,
            self.members,
            self.display_names,
            selected_tags=selected,
            member_filter_id=member_id,
        )
        await interaction.response.edit_message(
            content=None,
            view=view,
        )

    async def confirm(self, interaction: discord.Interaction) -> None:
        await self.cog.remove_roster_players(
            interaction,
            self.roster_id,
            sorted(self.selected_tags),
        )

    async def deselect(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content=None,
            view=RosterRemovalView(
                self.cog,
                self.roster_id,
                self.members,
                self.display_names,
                page=self.page,
            )
        )

    async def first_page(self, interaction: discord.Interaction) -> None:
        await self._change_page(interaction, 0)

    async def previous_page(self, interaction: discord.Interaction) -> None:
        await self._change_page(interaction, self.page - 1)

    async def next_page(self, interaction: discord.Interaction) -> None:
        await self._change_page(interaction, self.page + 1)

    async def last_page(self, interaction: discord.Interaction) -> None:
        await self._change_page(interaction, self.page_count - 1)

    async def _change_page(
        self,
        interaction: discord.Interaction,
        page: int,
    ) -> None:
        await interaction.response.edit_message(
            view=RosterRemovalView(
                self.cog,
                self.roster_id,
                self.members,
                self.display_names,
                page=page,
                selected_tags=self.selected_tags,
                member_filter_id=self.member_filter_id,
            )
        )
