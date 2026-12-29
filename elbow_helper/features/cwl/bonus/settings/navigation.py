"""Entry points and navigation for CWL bonus scoring settings."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

import discord

from elbow_helper.configuration.clans import CLAN_NAMES
from elbow_helper.infrastructure.discord.interactions import edit_bound_view, send_bound_view
from elbow_helper.infrastructure.discord.views import BaseTimeoutView

from ...config import CWL_CLAN_CODES
from .adjustments import AdjustmentsView
from .base import LeadBonusSettingsView, _deny_settings, _is_lead, _load_clan_snapshot, _settings_embed
from .copy_clan import CopyClanView
from .expected import ExpectedScoresView
from .history import HistoryView


def _updated_line(meta: Dict[str, Any]) -> str:
    raw_timestamp = meta.get("updated_at_utc")
    actor = str(meta.get("updated_by_name") or "-")
    if not raw_timestamp:
        return "No changes recorded yet"
    try:
        timestamp = int(datetime.fromisoformat(str(raw_timestamp)).timestamp())
    except (TypeError, ValueError):
        return f"{raw_timestamp} by {actor}"
    return f"<t:{timestamp}:f> by {actor}"


class BonusSettingsButton(discord.ui.Button):
    def __init__(self, cog: Any, selected_clans: List[str]):
        super().__init__(
            label="Scoring Settings",
            style=discord.ButtonStyle.secondary,
            custom_id="cwl_bonus_scoring_settings",
        )
        self.cog = cog
        self.selected_clans = list(selected_clans)

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _is_lead(self.cog, interaction):
            await _deny_settings(interaction)
            return
        if len(self.selected_clans) == 1:
            await BonusSettingsHomeView.open(
                interaction,
                self.cog,
                self.selected_clans[0],
            )
            return
        await BonusSettingsClanPickerView.open(interaction, self.cog)


class BonusExportView(BaseTimeoutView):
    """Bonus export links and scoring-settings entry point."""

    def __init__(self):
        super().__init__(timeout=86400)

    async def on_timeout(self) -> None:
        for child in self.children:
            if isinstance(child, BonusSettingsButton):
                child.disabled = True
        if self.message is None:
            return
        try:
            await self.message.edit(view=self)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


class SettingsSectionSelect(discord.ui.Select):
    def __init__(self, parent: "BonusSettingsHomeView"):
        super().__init__(
            placeholder="Choose what to review",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label="Expected Scores",
                    value="expected",
                    description="Review the baseline for each Town Hall matchup.",
                ),
                discord.SelectOption(
                    label="TH Adjustments",
                    value="adjustments",
                    description="Review uphit credit and downhit penalties.",
                ),
                discord.SelectOption(
                    label="Copy From Clan",
                    value="copy",
                    description="Replace this setup with another clan's settings.",
                ),
                discord.SelectOption(
                    label="Change History",
                    value="history",
                    description="Review recent scoring changes.",
                ),
            ],
            row=0,
        )
        self.panel = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        selection = self.values[0]
        if selection == "expected":
            view: LeadBonusSettingsView = ExpectedScoresView(self.panel.cog, self.panel.clan_code)
        elif selection == "adjustments":
            view = AdjustmentsView(self.panel.cog, self.panel.clan_code)
        elif selection == "copy":
            view = CopyClanView(self.panel.cog, self.panel.clan_code)
        else:
            view = HistoryView(self.panel.cog, self.panel.clan_code)
        self.panel.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)


class BonusSettingsHomeView(LeadBonusSettingsView):
    def __init__(self, cog: Any, clan_code: str, *, notice: Optional[str] = None):
        super().__init__()
        self.cog = cog
        self.clan_code = str(clan_code).upper()
        self.notice = notice
        self.add_item(SettingsSectionSelect(self))

    def build_embed(self) -> discord.Embed:
        _, meta, _ = _load_clan_snapshot(self.cog, self.clan_code)
        embed = _settings_embed(
            f"CWL Bonus Scoring - {self.clan_code}",
            (
                f"Review how {self.clan_code} scores CWL attacks. "
                "Expected Scores set the baseline for each Town Hall matchup, while TH Adjustments "
                "account for attacking a higher or lower Town Hall.\n\n"
                "Saved changes apply to future reports only. Existing sheets will not change."
            ),
        )
        if self.notice:
            embed.add_field(name="Saved", value=self.notice, inline=False)
        embed.add_field(name="Last updated", value=_updated_line(meta), inline=False)
        return embed

    @classmethod
    async def open(
        cls,
        interaction: discord.Interaction,
        cog: Any,
        clan_code: str,
    ) -> "BonusSettingsHomeView":
        view = cls(cog, clan_code)
        await send_bound_view(
            interaction,
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )
        return view


class ClanPickerSelect(discord.ui.Select):
    def __init__(self, parent: "BonusSettingsClanPickerView"):
        super().__init__(
            placeholder="Choose a clan",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=CLAN_NAMES.get(code, code)[:100],
                    value=code,
                    description=code,
                )
                for code in CWL_CLAN_CODES
            ],
        )
        self.panel = parent

    async def callback(self, interaction: discord.Interaction) -> None:
        view = BonusSettingsHomeView(self.panel.cog, self.values[0])
        self.panel.stop()
        await edit_bound_view(interaction, embed=view.build_embed(), view=view)


class BonusSettingsClanPickerView(LeadBonusSettingsView):
    def __init__(self, cog: Any):
        super().__init__()
        self.cog = cog
        self.add_item(ClanPickerSelect(self))

    @staticmethod
    def build_embed() -> discord.Embed:
        return _settings_embed(
            "CWL Bonus Scoring",
            "This report covers multiple clans. Choose a clan to review or update its scoring setup.",
        )

    @classmethod
    async def open(cls, interaction: discord.Interaction, cog: Any) -> "BonusSettingsClanPickerView":
        view = cls(cog)
        await send_bound_view(
            interaction,
            embed=view.build_embed(),
            view=view,
            ephemeral=True,
        )
        return view
