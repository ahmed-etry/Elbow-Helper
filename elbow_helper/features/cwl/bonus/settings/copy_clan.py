"""Copy CWL bonus settings between clans."""

from __future__ import annotations

import asyncio
from typing import Any

import discord

from elbow_helper.configuration.clans import CLAN_NAMES
from elbow_helper.infrastructure.discord.interactions import edit_bound_view

from ...config import CWL_CLAN_CODES
from ..config import BonusConfigConflictError, BonusConfigValidationError
from .adjustments import ADJUSTMENT_FIELDS
from .base import LeadBonusSettingsView, _back_button, _load_clan_snapshot, _settings_embed, _show_home


class CopyClanSelect(discord.ui.Select):
    def __init__(self, parent: "CopyClanView"):
        super().__init__(
            placeholder="Choose a clan to copy from",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=CLAN_NAMES.get(code, code)[:100],
                    value=code,
                    description=code,
                )
                for code in CWL_CLAN_CODES
                if code != parent.clan_code
            ],
            row=0,
        )
        self.panel = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        view = CopyConfirmView(self.panel, self.values[0])
        self.panel.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)


class CopyClanView(LeadBonusSettingsView):
    def __init__(self, cog: Any, clan_code: str):
        super().__init__()
        self.cog = cog
        self.clan_code = str(clan_code).upper()
        self.add_item(CopyClanSelect(self))
        self.add_item(_back_button(self, row=1))

    def build_embed(self) -> discord.Embed:
        return _settings_embed(
            f"Copy Scoring Setup - {self.clan_code}",
            (
                f"Replace {self.clan_code}'s current Expected Scores and TH Adjustments with another "
                "clan's settings. The copy will be recorded in Change History."
            ),
        )


class CopyConfirmView(LeadBonusSettingsView):
    def __init__(self, parent: CopyClanView, source_clan: str):
        super().__init__()
        self.cog = parent.cog
        self.clan_code = parent.clan_code
        self.source_clan = str(source_clan).upper()
        target_payload, _, self.revision = _load_clan_snapshot(self.cog, self.clan_code)
        source_payload, _, _ = _load_clan_snapshot(self.cog, self.source_clan)
        target_scores = target_payload.get("matchup_expected") or {}
        source_scores = source_payload.get("matchup_expected") or {}
        self.expected_changes = sum(
            1 for key in set(target_scores) | set(source_scores) if target_scores.get(key) != source_scores.get(key)
        )
        adjustment_keys = [key for key, _ in ADJUSTMENT_FIELDS]
        self.adjustment_changes = sum(
            1 for key in adjustment_keys if target_payload.get(key) != source_payload.get(key)
        )
        confirm_button = discord.ui.Button(label="Confirm Copy", style=discord.ButtonStyle.danger)
        cancel_button = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        confirm_button.callback = self.confirm
        cancel_button.callback = self.cancel
        self.add_item(confirm_button)
        self.add_item(cancel_button)

    def build_embed(self) -> discord.Embed:
        return _settings_embed(
            "Confirm Scoring Setup Copy",
            (
                f"**Copy from:** `{self.source_clan}`\n"
                f"**Copy to:** `{self.clan_code}`\n\n"
                f"Expected Scores changed: `{self.expected_changes}`\n"
                f"TH Adjustment fields changed: `{self.adjustment_changes}`\n\n"
                f"This replaces {self.clan_code}'s current scoring setup."
            ),
        )

    async def confirm(self, interaction: discord.Interaction) -> None:
        try:
            await asyncio.to_thread(self.cog.copy_bonus_scoring, self.source_clan, self.clan_code, interaction.user, expected_revision=self.revision)
        except BonusConfigConflictError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        except BonusConfigValidationError as exc:
            await interaction.response.send_message("Couldn't copy:\n- " + "\n- ".join(exc.errors), ephemeral=True)
            return
        await _show_home(
            interaction,
            self,
            notice=f"Copied Expected Scores and TH Adjustments from {self.source_clan}.",
        )

    async def cancel(self, interaction: discord.Interaction) -> None:
        view = CopyClanView(self.cog, self.clan_code)
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)
