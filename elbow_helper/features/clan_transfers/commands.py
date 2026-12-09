"""Slash commands and private replies for clan transfers."""

from __future__ import annotations

import discord
from discord import app_commands

from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE, fail, send_ephemeral
from .config import CLAN_CHOICES
from .views import TransferAccountPicker


class ClanTransfersCommandMixin:
    async def show_transfer_request(self, interaction, code, *, requested=(), via="command"):
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.request_transfer(code, interaction.user.id, requested=requested, via=via)
        if result.choices:
            view = TransferAccountPicker(code, interaction.user.id, result.choices)
            view.bind_message(await interaction.edit_original_response(
                content=f"Which accounts are moving to {code}?", view=view,
            ))
        elif result.reply == DEFAULT_FAILURE_MESSAGE:
            await fail(interaction)
        else:
            await send_ephemeral(interaction, result.reply)

    @app_commands.describe(destination="Family clan you want to move to.")
    @app_commands.choices(destination=CLAN_CHOICES)
    async def transfer_request(self, interaction: discord.Interaction, destination: app_commands.Choice[str]) -> None:
        await self.show_transfer_request(interaction, destination.value)

    @app_commands.describe(destination="Destination of the transfer request you want to cancel.")
    @app_commands.choices(destination=CLAN_CHOICES)
    async def transfer_cancel(self, interaction: discord.Interaction, destination: app_commands.Choice[str]) -> None:
        await interaction.response.defer(ephemeral=True)
        reply = await self.cancel_transfer(destination.value, interaction.user.id)
        if reply == DEFAULT_FAILURE_MESSAGE:
            await fail(interaction)
        else:
            await send_ephemeral(interaction, reply)
