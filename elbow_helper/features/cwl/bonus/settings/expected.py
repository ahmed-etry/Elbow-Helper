"""Review and edit CWL bonus scores for Town Hall matchups."""

from __future__ import annotations

import asyncio
import copy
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


def _expected_keys(payload: Dict[str, Any], attacker_th: Optional[int] = None) -> List[str]:
    matchup_expected = payload.get("matchup_expected") or {}
    keys: List[tuple[int, int, str]] = []
    for key in matchup_expected:
        try:
            attacker_raw, defender_raw = str(key).split(":", 1)
            attacker = int(attacker_raw)
            defender = int(defender_raw)
        except (TypeError, ValueError):
            continue
        if attacker_th is None or attacker == attacker_th:
            keys.append((attacker, defender, str(key)))
    keys.sort()
    return [key for _, _, key in keys]


class AttackerThSelect(discord.ui.Select):
    def __init__(self, parent: "ExpectedScoresView", attacker_levels: List[int]):
        super().__init__(
            placeholder="Choose attacker Town Hall",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=f"TH{level}",
                    value=str(level),
                    default=level == parent.attacker_th,
                )
                for level in attacker_levels
            ],
            row=0,
        )
        self.panel = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        view = ExpectedScoresView(
            self.panel.cog,
            self.panel.clan_code,
            attacker_th=int(self.values[0]),
        )
        self.panel.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)


class DefenderThSelect(discord.ui.Select):
    def __init__(self, parent: "ExpectedScoresView", keys: List[str]):
        super().__init__(
            placeholder="Choose defender Town Hall to edit",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=f"TH{key.split(':', 1)[1]}",
                    value=key,
                    description=f"Current score: {_number(parent.payload['matchup_expected'][key])}",
                )
                for key in keys
            ],
            row=1,
        )
        self.panel = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ExpectedScoreModal(self.panel, self.values[0]))


class ExpectedScoresView(LeadBonusSettingsView):
    def __init__(
        self,
        cog: Any,
        clan_code: str,
        *,
        attacker_th: Optional[int] = None,
        notice: Optional[str] = None,
    ):
        super().__init__()
        self.cog = cog
        self.clan_code = str(clan_code).upper()
        self.payload, _, self.revision = _load_clan_snapshot(cog, self.clan_code)
        attacker_levels = sorted(set(int(value) for value in self.payload["attacker_th_levels"]))
        self.attacker_th = attacker_th if attacker_th in attacker_levels else None
        self.notice = notice
        self.add_item(AttackerThSelect(self, attacker_levels))
        if self.attacker_th is not None:
            keys = _expected_keys(self.payload, self.attacker_th)
            if keys:
                self.add_item(DefenderThSelect(self, keys))
        self.add_item(_back_button(self, row=2))

    def build_embed(self) -> discord.Embed:
        embed = _settings_embed(
            f"Expected Scores - {self.clan_code}",
            (
                "Expected Score is the baseline for an attack. The report compares the attack's "
                "Actual Score with this value before applying any TH Adjustment."
            ),
        )
        if self.notice:
            embed.add_field(name="Saved", value=self.notice, inline=False)
        if self.attacker_th is None:
            embed.add_field(
                name="Choose an attacker Town Hall",
                value="Select a Town Hall level to review its matchups.",
                inline=False,
            )
            return embed
        keys = _expected_keys(self.payload, self.attacker_th)
        lines = [
            f"TH{self.attacker_th} attacking TH{key.split(':', 1)[1]}: "
            f"`{_number(self.payload['matchup_expected'][key])}`"
            for key in keys
        ]
        embed.add_field(
            name=f"TH{self.attacker_th} matchups",
            value="\n".join(lines) or "No matchup scores have been set for this Town Hall.",
            inline=False,
        )
        return embed


def _parse_expected_score(raw: str) -> float:
    try:
        value = float(str(raw or "").strip())
    except ValueError as exc:
        raise ValueError("Enter an Expected Score from 0.00 to 3.00.") from exc
    if not 0 <= value <= 3:
        raise ValueError("Enter an Expected Score from 0.00 to 3.00.")
    if 0.5 <= value < 1.0:
        raise ValueError(
            "Scores from 0.50 to 0.99 are not possible because a 0-star attack cannot reach 50% destruction."
        )
    return round(value, 3)


class ExpectedScoreModal(BaseErrorModal):
    def __init__(self, parent: ExpectedScoresView, matchup_key: str):
        attacker, defender = matchup_key.split(":", 1)
        super().__init__(title=f"TH{attacker} attacking TH{defender}")
        self.panel = parent
        self.matchup_key = matchup_key
        self.score = discord.ui.TextInput(
            label="Expected Score (0.00 to 3.00)",
            default=(
                None
                if parent.payload["matchup_expected"][matchup_key] is None
                else _number(parent.payload["matchup_expected"][matchup_key])
            ),
            required=True,
            max_length=8,
        )
        self.add_item(self.score)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _is_lead(self.panel.cog, interaction):
            await _deny_settings(interaction)
            return
        try:
            new_value = _parse_expected_score(self.score.value)
        except ValueError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        old_value = self.panel.payload["matchup_expected"][self.matchup_key]
        view = ExpectedScoreConfirmView(
            self.panel,
            self.matchup_key,
            old_value,
            new_value,
        )
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)


class ExpectedScoreConfirmView(LeadBonusSettingsView):
    def __init__(
        self,
        parent: ExpectedScoresView,
        matchup_key: str,
        old_value: Optional[float],
        new_value: float,
    ):
        super().__init__()
        self.cog = parent.cog
        self.clan_code = parent.clan_code
        self.attacker_th = parent.attacker_th
        self.payload = copy.deepcopy(parent.payload)
        self.revision = parent.revision
        self.matchup_key = matchup_key
        self.old_value = old_value
        self.new_value = new_value
        save_button = discord.ui.Button(label="Save Change", style=discord.ButtonStyle.success)
        cancel_button = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)
        save_button.callback = self.save
        cancel_button.callback = self.cancel
        self.add_item(save_button)
        self.add_item(cancel_button)

    def build_embed(self) -> discord.Embed:
        attacker, defender = self.matchup_key.split(":", 1)
        return _settings_embed(
            "Confirm Expected Score",
            (
                f"Update the Expected Score for TH{attacker} attacking TH{defender}?\n\n"
                f"`{_number(self.old_value)} -> {_number(self.new_value)}`\n\n"
                f"This change will apply to future {self.clan_code} reports."
            ),
        )

    async def save(self, interaction: discord.Interaction) -> None:
        updated_payload = copy.deepcopy(self.payload)
        updated_payload["matchup_expected"][self.matchup_key] = self.new_value
        attacker, defender = self.matchup_key.split(":", 1)
        try:
            await asyncio.to_thread(self.cog.save_bonus_scoring, self.clan_code, updated_payload, interaction.user, expected_revision=self.revision, summary=f"TH{attacker} vs TH{defender} Expected Score: "
                    f"{_number(self.old_value)} -> {_number(self.new_value)}")
        except BonusConfigConflictError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        except BonusConfigValidationError as exc:
            await interaction.response.send_message("Couldn't save:\n- " + "\n- ".join(exc.errors), ephemeral=True)
            return
        view = ExpectedScoresView(
            self.cog,
            self.clan_code,
            attacker_th=self.attacker_th,
            notice=f"TH{attacker} attacking TH{defender}: `{_number(self.old_value)} -> {_number(self.new_value)}`",
        )
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)

    async def cancel(self, interaction: discord.Interaction) -> None:
        view = ExpectedScoresView(self.cog, self.clan_code, attacker_th=self.attacker_th)
        self.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)
