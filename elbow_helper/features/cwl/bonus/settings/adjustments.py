"""Review and edit Town Hall adjustments for CWL bonuses."""

from __future__ import annotations

import asyncio
import copy
import math
from typing import Any, Dict, List, Optional

import discord

from elbow_helper.infrastructure.discord.interactions import edit_bound_view
from elbow_helper.infrastructure.discord.views import BaseErrorModal

from ..config import BonusConfigConflictError, BonusConfigValidationError
from .base import (
    LeadBonusSettingsView,
    _back_button,
    _deny_settings,
    _is_lead,
    _load_clan_snapshot,
    _number,
    _settings_embed,
)


ADJUSTMENT_FIELDS = (
    ("uphit_bonus_per_level", "Uphit credit per level"),
    ("downhit_penalty_per_level", "Downhit penalty per level"),
    ("downhit_severe_after", "Extra penalty begins after"),
    ("downhit_severe_base", "Extra penalty base"),
    ("downhit_severe_multiplier", "Growth multiplier"),
)


class AdjustmentsView(LeadBonusSettingsView):
    def __init__(self, cog: Any, clan_code: str, *, notice: Optional[str] = None):
        super().__init__()
        self.cog = cog
        self.clan_code = str(clan_code).upper()
        self.payload, _, self.revision = _load_clan_snapshot(cog, self.clan_code)
        self.notice = notice
        edit_button = discord.ui.Button(label="Edit", style=discord.ButtonStyle.primary, row=0)

        async def edit_callback(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(AdjustmentsModal(self))

        edit_button.callback = edit_callback
        self.add_item(edit_button)
        self.add_item(_back_button(self, row=0))

    def build_embed(self) -> discord.Embed:
        embed = _settings_embed(
            f"TH Adjustments - {self.clan_code}",
            (
                "TH Adjustments account for matchup difficulty after Actual Score has been compared "
                "with Expected Score. Uphits receive additional credit; downhits receive a penalty."
            ),
        )
        if self.notice:
            embed.add_field(name="Saved", value=self.notice, inline=False)
        embed.add_field(
            name="Standard adjustments",
            value=(
                f"**Uphit credit**\n`+{_number(self.payload['uphit_bonus_per_level'])}` per TH level\n\n"
                f"**Downhit penalty**\n`-{_number(self.payload['downhit_penalty_per_level'])}` per TH level"
            ),
            inline=False,
        )
        embed.add_field(
            name="Progressive downhit penalty",
            value=(
                f"**Begins after**\n`{int(self.payload['downhit_severe_after'])}` TH levels\n\n"
                f"**Base penalty**\n`{_number(self.payload['downhit_severe_base'])}`\n\n"
                f"**Growth multiplier**\n`{_number(self.payload['downhit_severe_multiplier'])}x`"
            ),
            inline=False,
        )
        return embed


class AdjustmentsModal(BaseErrorModal):
    def __init__(self, parent: AdjustmentsView):
        super().__init__(title=f"Edit {parent.clan_code} TH Adjustments")
        self.panel = parent
        self.inputs: Dict[str, discord.ui.TextInput] = {}
        for key, label in ADJUSTMENT_FIELDS:
            control = discord.ui.TextInput(
                label=label,
                default=_number(parent.payload[key]),
                required=True,
                max_length=12,
            )
            self.inputs[key] = control
            self.add_item(control)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _is_lead(self.panel.cog, interaction):
            await _deny_settings(interaction)
            return
        values: Dict[str, Any] = {}
        errors: List[str] = []
        for key, label in ADJUSTMENT_FIELDS:
            raw = str(self.inputs[key].value or "").strip()
            try:
                value: Any = int(raw) if key == "downhit_severe_after" else float(raw)
            except ValueError:
                errors.append(f"{label} must be a number.")
                continue
            if isinstance(value, float) and not math.isfinite(value):
                errors.append(f"{label} must be a finite number.")
                continue
            if value < 0:
                errors.append(f"{label} cannot be negative.")
            if key == "downhit_severe_multiplier" and value < 1:
                errors.append("Growth multiplier must be at least 1.")
            values[key] = value
        if errors:
            await interaction.response.send_message("Couldn't continue:\n- " + "\n- ".join(errors), ephemeral=True)
            return
        view = AdjustmentsConfirmView(self.panel, values)
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)


class AdjustmentsConfirmView(LeadBonusSettingsView):
    def __init__(self, parent: AdjustmentsView, values: Dict[str, Any]):
        super().__init__()
        self.cog = parent.cog
        self.clan_code = parent.clan_code
        self.payload = copy.deepcopy(parent.payload)
        self.revision = parent.revision
        self.values = values
        self.changes = [
            (key, label, self.payload[key], values[key])
            for key, label in ADJUSTMENT_FIELDS
            if float(self.payload[key]) != float(values[key])
        ]
        save_button = discord.ui.Button(
            label="Save Changes",
            style=discord.ButtonStyle.success,
            disabled=not self.changes,
        )
        cancel_button = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        save_button.callback = self.save
        cancel_button.callback = self.cancel
        self.add_item(save_button)
        self.add_item(cancel_button)

    def build_embed(self) -> discord.Embed:
        lines = [
            f"**{label}:** `{_number(old)} -> {_number(new)}`"
            for _, label, old, new in self.changes
        ]
        return _settings_embed(
            "Confirm TH Adjustments",
            "Review the changes below before saving.\n\n" + ("\n".join(lines) if lines else "No values changed."),
        )

    async def save(self, interaction: discord.Interaction) -> None:
        updated_payload = copy.deepcopy(self.payload)
        updated_payload.update(self.values)
        summary = "; ".join(
            f"{label}: {_number(old)} -> {_number(new)}"
            for _, label, old, new in self.changes
        )
        try:
            await asyncio.to_thread(self.cog.save_bonus_scoring, self.clan_code, updated_payload, interaction.user, expected_revision=self.revision, summary=summary)
        except BonusConfigConflictError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        except BonusConfigValidationError as exc:
            await interaction.response.send_message("Couldn't save:\n- " + "\n- ".join(exc.errors), ephemeral=True)
            return
        view = AdjustmentsView(
            self.cog,
            self.clan_code,
            notice="TH Adjustments were updated. Existing sheets were not changed.",
        )
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)

    async def cancel(self, interaction: discord.Interaction) -> None:
        view = AdjustmentsView(self.cog, self.clan_code)
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)
