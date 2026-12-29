"""Discord controls for promotion questions and route changes."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional

import discord

from elbow_helper.domain.town_halls import TOWN_HALL_LEVELS
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

from .logic import PROMO_LADDER, PROMO_SOURCES, valid_targets_for_source

if TYPE_CHECKING:
    from ..cog import Examination


class PromoStartButton(discord.ui.Button["PromoIntakeView"]):
    def __init__(self) -> None:
        super().__init__(
            label="Continue",
            style=discord.ButtonStyle.primary,
            custom_id="promo_intake_start",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog._handle_promo_start(interaction)


class PromoBackButton(discord.ui.Button["PromoIntakeView"]):
    def __init__(self) -> None:
        super().__init__(
            label="Back",
            style=discord.ButtonStyle.secondary,
            custom_id="promo_intake_back",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog._handle_promo_back(interaction)


class PromoConfirmButton(discord.ui.Button["PromoIntakeView"]):
    def __init__(self) -> None:
        super().__init__(
            label="Confirm",
            style=discord.ButtonStyle.success,
            custom_id="promo_intake_confirm",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog._handle_promo_confirm(interaction)


class PromoRouteChangeView(BaseTimeoutView):
    def __init__(self, cog: Examination) -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Change Promotion",
        style=discord.ButtonStyle.secondary,
        custom_id="promo_intake_change_route",
    )
    async def change_route(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self.cog._handle_promo_change_route(interaction)


class PromoRouteChangeConfirmView(BaseTimeoutView):
    def __init__(
        self,
        cog: Examination,
        *,
        invoker_id: int,
        ticket_channel_id: int,
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.invoker_id = invoker_id
        self.ticket_channel_id = ticket_channel_id

    @discord.ui.button(
        label="Confirm Change",
        style=discord.ButtonStyle.danger,
    )
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message("Only the person who started this change can confirm it.", ephemeral=True)
            return
        case = self.cog._get_case(self.ticket_channel_id)
        await self.cog._execute_promo_change_route(interaction, case=case)

    @discord.ui.button(
        label="Cancel",
        style=discord.ButtonStyle.secondary,
    )
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message("Only the person who started this change can cancel it.", ephemeral=True)
            return
        await interaction.response.edit_message(content="No changes made.", view=None)


class PromoFromClanSelect(discord.ui.Select["PromoIntakeView"]):
    def __init__(self, case: Optional[Dict[str, Any]] = None, *, register_all: bool = False) -> None:
        current = str((case or {}).get("from_clan") or "").upper()
        options = [
            discord.SelectOption(label=code, value=code, default=(not register_all and code == current))
            for code in PROMO_SOURCES
        ]
        super().__init__(
            placeholder="Choose your current clan",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="promo_intake_from_clan",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog._handle_promo_from_select(interaction, self.values[0])


class PromoToClanSelect(discord.ui.Select["PromoIntakeView"]):
    def __init__(self, case: Optional[Dict[str, Any]] = None, *, register_all: bool = False) -> None:
        current = str((case or {}).get("to_clan") or "").upper()
        from_clan = str((case or {}).get("from_clan") or "").upper()
        values = valid_targets_for_source(from_clan) if not register_all else PROMO_LADDER[1:]
        if not values:
            values = ("BEH",)
        options = [
            discord.SelectOption(label=code, value=code, default=(not register_all and code == current))
            for code in values
        ]
        super().__init__(
            placeholder="Choose your promotion target",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="promo_intake_to_clan",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog._handle_promo_to_select(interaction, self.values[0])


class PromoTHLevelSelect(discord.ui.Select["PromoIntakeView"]):
    def __init__(self, case: Optional[Dict[str, Any]] = None, *, register_all: bool = False) -> None:
        current = (case or {}).get("th_level")
        options = [
            discord.SelectOption(label=f"TH{level}", value=str(level), default=(not register_all and current == level))
            for level in range(10, max(TOWN_HALL_LEVELS) + 1)
        ]
        super().__init__(
            placeholder="Choose your Town Hall level",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="promo_intake_th_level",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await self.view.cog._handle_promo_th_select(interaction, self.values[0])


class PromoIntakeView(BaseTimeoutView):
    def __init__(
        self,
        cog: Examination,
        *,
        case: Optional[Dict[str, Any]] = None,
        register_all: bool = False,
    ) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        if register_all:
            self.add_item(PromoStartButton())
            self.add_item(PromoFromClanSelect(register_all=True))
            self.add_item(PromoToClanSelect(register_all=True))
            self.add_item(PromoTHLevelSelect(register_all=True))
            self.add_item(PromoBackButton())
            self.add_item(PromoConfirmButton())
            return
        state = str((case or {}).get("intake_state") or "pending")
        if state == "pending":
            self.add_item(PromoStartButton())
            return
        if state == "th_recovery":
            self.add_item(PromoTHLevelSelect(case))
            self.add_item(PromoBackButton())
            return
        if state == "selecting_from":
            self.add_item(PromoFromClanSelect(case))
            return
        if state == "selecting_to":
            self.add_item(PromoToClanSelect(case))
            self.add_item(PromoBackButton())
            return
        if state == "confirming":
            self.add_item(PromoConfirmButton())
            self.add_item(PromoBackButton())
