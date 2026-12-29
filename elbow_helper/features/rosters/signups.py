"""Account selection, bulk signups and removals."""

from __future__ import annotations

import asyncio
import re

import discord

from elbow_helper.domain.player_tags import normalize_player_tag
from elbow_helper.infrastructure.discord.application_emojis import loading_status
from elbow_helper.infrastructure.discord.interactions import deny

from .models import LinkedAccount
from .models import Roster
from .ui.accounts import AccountPickerView
from .ui.accounts import RosterTargetMemberView
from .ui.removal import RosterRemovalView


class RosterSignupsMixin:
    async def show_account_picker(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        *,
        mode: str,
        member_id: int | None = None,
        lead_override: bool = False,
        edit_response: bool = False,
    ) -> None:
        if edit_response:
            await interaction.response.edit_message(
                content=await loading_status(self.bot, "Loading accounts"),
                view=None,
            )
        else:
            await interaction.response.defer(ephemeral=True, thinking=True)
        target_id = member_id or interaction.user.id
        result = await self.membership.account_picker(
            roster_id,
            target_id,
            mode=mode,
            for_other_member=lead_override,
        )
        if result.message is not None:
            view = (
                RosterTargetMemberView(self, roster_id)
                if edit_response and result.return_to_member_picker
                else None
            )
            await interaction.edit_original_response(
                content=result.message,
                view=view,
            )
            return
        view = AccountPickerView(
            self,
            roster_id,
            member_id=target_id,
            accounts=list(result.accounts),
            mode=mode,
            lead_override=lead_override,
        )
        await interaction.edit_original_response(content=None, view=view)

    async def apply_account_selection(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        *,
        member_id: int,
        player_tags: list[str],
        mode: str,
        account_snapshots: dict[str, LinkedAccount],
        bypass_min_townhall: bool = False,
    ) -> None:
        label = "Adding accounts" if mode == "signup" else "Removing accounts"
        await interaction.response.edit_message(
            content=await loading_status(self.bot, label),
            view=None,
        )
        result = await self.change_roster_accounts(
            roster_id,
            member_id=member_id,
            player_tags=player_tags,
            mode=mode,
            account_snapshots=account_snapshots,
            bypass_min_townhall=bypass_min_townhall,
        )
        await interaction.edit_original_response(content=result.message, view=None)

    async def prepare_roster_account_selection(self, roster_id: int,
                                               member_id: int, *, mode: str,
                                               for_other_member: bool):
        """Return the accounts a roster picker would offer to this member."""
        roster = await self.service.get(roster_id)
        if roster is None:
            return None, None
        picker = await self.membership.account_picker(
            roster_id, member_id, mode=mode,
            for_other_member=for_other_member,
        )
        return roster, picker

    async def change_roster_accounts(self, roster_id: int, *, member_id: int,
                                     player_tags: list[str], mode: str,
                                     account_snapshots: dict[str, LinkedAccount],
                                     bypass_min_townhall: bool = False):
        """Apply an account selection for the panel and agent."""
        return await self.membership.apply_selection(
            roster_id, member_id=member_id, player_tags=player_tags,
            mode=mode, account_snapshots=account_snapshots,
            bypass_min_townhall=bypass_min_townhall,
        )

    async def roster_signup_role_changes(self, roster: Roster, member_id: int,
                                         *, should_have: bool) -> bool:
        return await self._roles.will_change(roster, member_id, should_have=should_have)

    @staticmethod
    def resolve_roster_account_choices(accounts: tuple[LinkedAccount, ...],
                                       requested: list[str]) -> tuple[list[str], str | None]:
        """Resolve names or tags exactly as one roster picker selection."""
        selected: list[str] = []
        for value in requested:
            tag = normalize_player_tag(value)
            matches = [account for account in accounts
                       if account.player_tag == tag
                       or account.player_name.casefold() == value.strip().casefold()]
            if len(matches) != 1:
                return [], ("More than one Clash account matches that name. Use a player tag."
                            if matches else "That Clash account isn't available for this roster.")
            if matches[0].player_tag not in selected:
                selected.append(matches[0].player_tag)
        return selected, None

    async def bulk_add_roster_accounts(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        raw_tags: str,
    ) -> None:
        if not self.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.bulk_add_roster_tags(roster_id, raw_tags)
        await interaction.edit_original_response(content=result.message, view=None)

    async def bulk_add_roster_preview(self, roster_id: int,
                                      raw_tags: str) -> dict[str, object]:
        """Resolve every tag and affected member before a bulk add."""
        roster = await self.service.get(roster_id)
        if roster is None or roster.status != "open" or roster.active_cycle_id is None:
            raise ValueError("This roster is closed.")
        tags = []
        for value in re.split(r"[\s,;]+", raw_tags.strip()):
            if not value:
                continue
            tag = normalize_player_tag(value)
            if tag is None:
                raise ValueError("Enter valid player tags.")
            if tag not in tags:
                tags.append(tag)
        if not tags:
            raise ValueError("Enter at least one valid player tag.")
        signed = {row.player_tag for row in await self.service.list_members(roster)}
        rows = []
        for tag in tags:
            member_id = await asyncio.to_thread(self._account_directory.member_id_for_tag, tag)
            if member_id is None:
                raise ValueError(f"{tag} isn't linked to a member.")
            linked = await asyncio.to_thread(self._account_directory.for_member, member_id)
            account = next((row for row in linked if row.player_tag == tag), None)
            if account is None:
                raise ValueError(f"{tag} isn't linked to a member.")
            rows.append((tag, account.player_name, member_id, tag in signed))
        # Bulk signup writes each member's accounts together, in first-seen member order.
        pending = {}
        for tag, _, member_id, already_signed in rows:
            member_tags = pending.setdefault(member_id, [])
            if not already_signed:
                member_tags.append(tag)
        available = roster.max_members - len(signed)
        adding_members = []
        adding_tags = []
        for member_id, member_tags in pending.items():
            selected = member_tags[:max(0, available)]
            if selected:
                adding_members.append(member_id)
                adding_tags.extend(selected)
                available -= len(selected)
        return {"roster": roster, "accounts": tuple(rows), "adding_members": tuple(adding_members),
                "adding_tags": tuple(adding_tags),
                "posts": (await self.roster_edit_state(roster))["posts"]}

    async def bulk_add_roster_tags(self, roster_id: int, raw_tags: str):
        """Add linked accounts for the panel and the agent."""
        return await self.membership.bulk_add(roster_id, raw_tags)

    async def show_roster_removal_picker(
        self,
        interaction: discord.Interaction,
        roster_id: int,
    ) -> None:
        roster = await self.service.get(roster_id)
        if roster is None:
            await interaction.response.edit_message(
                content="That roster no longer exists.",
                view=None,
            )
            return
        members = await self._order.apply(
            await self.service.list_members(roster),
            await self.service.get_layout(roster.id),
            roster,
        )
        if not members:
            await interaction.response.edit_message(
                content="No signups to remove.",
                view=None,
            )
            return
        guild = self.bot.get_guild(roster.guild_id)
        display_names: dict[int, str] = {}
        if guild:
            for member in members:
                discord_member = guild.get_member(member.discord_user_id)
                if discord_member:
                    display_names[member.discord_user_id] = discord_member.display_name
        await interaction.response.edit_message(
            content=None,
            view=RosterRemovalView(
                self,
                roster.id,
                members,
                display_names,
            ),
        )

    async def remove_roster_players(
        self,
        interaction: discord.Interaction,
        roster_id: int,
        player_tags: list[str],
    ) -> None:
        if not self.is_lead(interaction.user):
            await deny(interaction, action="manage this roster")
            return
        await interaction.response.edit_message(
            content=await loading_status(self.bot, "Removing accounts"),
            view=None,
        )
        result = await self.remove_roster_signup_rows(roster_id, player_tags)
        await interaction.edit_original_response(content=result.message, view=None)

    async def roster_signed_rows(self, roster_id: int):
        """Read all current signup rows for the removal panel and agent."""
        roster = await self.service.get(roster_id)
        if roster is None:
            return None
        members = await self.service.list_members(roster)
        return {"roster": roster, "members": tuple(members),
                "posts": (await self.roster_edit_state(roster))["posts"]}

    async def remove_roster_signup_rows(self, roster_id: int, player_tags: list[str]):
        """Remove selected signup rows for the panel and agent."""
        return await self.membership.remove_players(roster_id, player_tags)
