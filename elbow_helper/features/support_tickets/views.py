from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

if TYPE_CHECKING:
    from .cog import SupportActions


class SupportTicketConfirmView(BaseTimeoutView):
    def __init__(self, cog: "SupportActions"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Open",
        style=discord.ButtonStyle.secondary,
        emoji="🔓",
        custom_id="support_ticket_reopen",
    )
    async def reopen_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        info = self.cog.ticket_state.registration(interaction.channel.id)
        if info is None or not self.cog.can_manage_registered_ticket(interaction.user, interaction.channel, info):
            await interaction.response.send_message("You don't have permission to use these controls.", ephemeral=True)
            return
        await self.cog._reopen_ticket(interaction)

    @discord.ui.button(
        label="Delete",
        style=discord.ButtonStyle.secondary,
        emoji="⛔",
        custom_id="support_ticket_delete",
    )
    async def delete_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.delete_registered_ticket(interaction)


class SupportTicketCloseView(BaseTimeoutView):
    def __init__(self, cog: "SupportActions"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Close", style=discord.ButtonStyle.secondary, emoji="🔒", custom_id="support_ticket_close")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog._handle_close_ticket(interaction)
