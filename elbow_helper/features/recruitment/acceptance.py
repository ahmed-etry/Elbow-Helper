"""Applicant acceptance, account linking and trial setup."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Awaitable
from collections.abc import Callable

import discord

from elbow_helper.configuration.channels import SERVER_RULES
from elbow_helper.configuration.clans import CLAN_INFO_BOARDS
from elbow_helper.configuration.roles import APPLICANT_ROLE_ID
from elbow_helper.configuration.roles import TRIAL_ROLE_ID
from elbow_helper.domain.player_tags import parse_player_tag_list
from elbow_helper.infrastructure.discord.renames import rename_notice

from .statements import ACCEPT_TEMPLATE
from .trials import TrialStartResult

MAX_NICKNAME_LENGTH = 32


def _welcome_message(
    user: discord.Member,
    valid_clans: list[str],
    info_channels: list[str],
    days: int,
    additional_notes: str | None,
) -> str:
    clan_links = (CLAN_INFO_BOARDS[valid_clans[0]]["link"]
                  if len(valid_clans) == 1 else
                  "".join(f"**{code}:** {CLAN_INFO_BOARDS[code]['link']}\n"
                          for code in valid_clans))
    notes = f"\n\n**Additional Notes:** {additional_notes}" if additional_notes else ""
    return ACCEPT_TEMPLATE.format(
        user_mention=user.mention,
        trial_length=f"{days} day" if days == 1 else f"{days} days",
        info_channels_text="/".join(info_channels),
        server_rules=SERVER_RULES, clan_links=clan_links,
        additional_notes=notes,
    )


class AcceptanceMixin:
    def _accept_info_channels(self, valid_clans: list[str]) -> tuple[list[str], str | None]:
        missing_clans = [code for code in valid_clans if code not in CLAN_INFO_BOARDS]
        if missing_clans:
            return [], (
                f"Recruitment info boards haven't been set up for: {', '.join(missing_clans)}. "
                "Check the recruitment setup."
            )
        info_channels = []
        missing_channels = []
        for code in valid_clans:
            configured = self.bot.get_channel(CLAN_INFO_BOARDS[code]["channel_id"])
            if configured is None:
                missing_channels.append(code)
            else:
                info_channels.append(configured.mention)
        if missing_channels:
            return [], (
                f"Recruitment info channels couldn't be found for: {', '.join(missing_channels)}. "
                "Check the recruitment setup."
            )
        return info_channels, None

    def _build_accept_confirmation_embed(
        self,
        *,
        user: discord.Member,
        valid_clans: list[str],
        nickname: str,
        days: int,
        target_channel: discord.TextChannel,
        player_rows: list[dict[str, str]],
        additional_notes: str | None,
    ) -> discord.Embed:
        embed = discord.Embed(
            title="Confirm Applicant Acceptance",
            color=discord.Color.blurple(),
        )
        trial_length = f"{days} day" if days == 1 else f"{days} days"
        embed.add_field(name="Applicant", value=user.mention, inline=False)
        embed.add_field(name="Nickname", value=nickname, inline=True)
        embed.add_field(name="Trial Length", value=trial_length, inline=True)
        embed.add_field(name="Clans", value=", ".join(valid_clans), inline=False)
        embed.add_field(name="Ticket", value=target_channel.mention, inline=False)
        tag_lines = [f"- {row['player_name']} (`{row['player_tag']}`)" for row in player_rows]
        embed.add_field(name="Player Tags", value="\n".join(tag_lines), inline=False)
        if additional_notes:
            embed.add_field(name="Additional Notes", value=additional_notes, inline=False)
        return embed

    async def prepare_accept(self, *, user: discord.Member, clans: str,
                             nickname: str, player_tags: str, days: int,
                             channel: discord.TextChannel | None,
                             additional_notes: str | None = None) -> dict[str, object]:
        if len(nickname) > MAX_NICKNAME_LENGTH:
            return {"issue": "Nicknames can be 32 characters at most.", "warnings": ()}
        if days < 1:
            return {"issue": "Enter a trial length of at least 1 day.", "warnings": ()}
        valid_clans, invalid_clans = self.parse_clan_input(clans)
        valid_tags, invalid_tags = parse_player_tag_list(player_tags)
        if not valid_clans:
            return {"issue": "None of those clan codes were recognized. Check the codes and try again.",
                    "warnings": ()}
        if not valid_tags:
            return {"issue": "None of those player tags were recognized. Check the tags and try again.",
                    "warnings": ()}
        if len(valid_clans) > 7:
            return {"issue": "Too many clans — maximum is 7.", "warnings": ()}
        warnings = []
        if invalid_clans:
            warnings.append(
                f"Some codes weren't recognized: {', '.join(invalid_clans)}. "
                f"Continuing with: {', '.join(valid_clans)}."
            )
        if invalid_tags:
            warnings.append(
                f"Some player tags weren't recognized: {', '.join(invalid_tags)}. "
                f"Continuing with: {', '.join(valid_tags)}."
            )
        info_channels, issue = self._accept_info_channels(valid_clans)
        if issue:
            return {"issue": issue, "warnings": tuple(warnings)}
        if not isinstance(channel, discord.TextChannel):
            return {"issue": "Run this command in a server text channel.",
                    "warnings": tuple(warnings)}
        await asyncio.to_thread(self.account_links.get_links_by_tags, valid_tags)
        player_rows = await self.account_links.lookup_players(valid_tags)
        welcome = _welcome_message(user, valid_clans, info_channels, days, additional_notes)
        embed = self._build_accept_confirmation_embed(
            user=user, valid_clans=valid_clans, nickname=nickname,
            days=days, target_channel=channel, player_rows=player_rows,
            additional_notes=additional_notes,
        )
        return {"issue": None, "warnings": tuple(warnings),
                "user": user, "channel": channel,
                "valid_clans": tuple(valid_clans), "player_tags": tuple(valid_tags),
                "player_rows": tuple(player_rows), "nickname": nickname,
                "days": days, "additional_notes": additional_notes,
                "welcome": welcome, "embed": embed}

    def accept_effects(self, prepared: dict[str, object]) -> dict[str, object]:
        user = prepared["user"]
        guild = user.guild
        applicant_role = guild.get_role(APPLICANT_ROLE_ID)
        trial_role = guild.get_role(TRIAL_ROLE_ID)
        remove_roles = (applicant_role,) if applicant_role in user.roles else ()
        add_roles = []
        missing_roles = []
        if trial_role is None:
            missing_roles.append(TRIAL_ROLE_ID)
        elif trial_role not in user.roles:
            add_roles.append(trial_role)
        for code in prepared["valid_clans"]:
            role_id = CLAN_INFO_BOARDS[code]["clan_role"]
            role = guild.get_role(role_id)
            if role is None:
                missing_roles.append(role_id)
            elif role not in user.roles:
                add_roles.append(role)
        tags = tuple(str(row["player_tag"]) for row in prepared["player_rows"])
        links = self.account_links.get_links_by_tags(tags)
        return {"nickname_before": user.nick, "nickname_after": prepared["nickname"],
                "remove_roles": remove_roles, "add_roles": tuple(add_roles),
                "missing_roles": tuple(missing_roles), "links_before": links,
                "linked_tags": tags}

    async def _apply_accept_member_update(
        self,
        action: Callable[[], Awaitable[object]],
        *,
        label: str,
        user_id: int,
    ) -> bool:
        try:
            await action()
            return True
        except (discord.Forbidden, discord.HTTPException) as error:
            self.logger.warning(
                "%s failed during /accept: user_id=%s error=%s",
                label,
                user_id,
                error,
            )
            return False

    async def perform_accept(
        self, *, user: discord.Member, valid_clans: list[str],
        nickname: str, days: int, target_channel: discord.TextChannel,
        additional_notes: str | None, player_tags: list[str],
        player_rows: list[dict[str, str]] | None = None,
        actor_id: int | None = None, via: str = "button",
    ) -> dict[str, object]:
        if days < 1:
            return {"issue": "Enter a trial length of at least 1 day.", "failures": ()}
        info_channels, issue = self._accept_info_channels(valid_clans)
        if issue:
            return {"issue": issue, "failures": ()}
        welcome_msg = _welcome_message(user, valid_clans, info_channels, days, additional_notes)
        # Check the topic before changing Discord state or accepting any link.
        await asyncio.to_thread(self.account_links.get_links_by_tags, player_tags)
        failures: list[str] = []

        nickname_updated = await self._apply_accept_member_update(
            lambda: user.edit(nick=nickname),
            label="Nickname update",
            user_id=user.id,
        )
        if not nickname_updated:
            failures.append("Nickname was not changed.")

        guild = user.guild

        applicant_role = guild.get_role(APPLICANT_ROLE_ID)
        if applicant_role is not None and applicant_role in user.roles:
            removed = await self._apply_accept_member_update(
                lambda: user.remove_roles(applicant_role),
                label="Applicant role removal",
                user_id=user.id,
            )
            if not removed:
                failures.append("Applicant role was not removed.")

        trial_role = guild.get_role(TRIAL_ROLE_ID)
        if trial_role is None:
            failures.append("Trial role was not added.")
        elif trial_role not in user.roles:
            added = await self._apply_accept_member_update(
                lambda: user.add_roles(trial_role),
                label="Trial role addition",
                user_id=user.id,
            )
            if not added:
                failures.append("Trial role was not added.")

        for clan_code in valid_clans:
            clan_role_id = CLAN_INFO_BOARDS[clan_code]["clan_role"]
            clan_role = guild.get_role(clan_role_id)
            if clan_role is None:
                failures.append(f"{clan_code} role was not added.")
                continue
            if clan_role in user.roles:
                continue
            added = await self._apply_accept_member_update(
                lambda role=clan_role: user.add_roles(role),
                label=f"{clan_code} role addition",
                user_id=user.id,
            )
            if not added:
                failures.append(f"{clan_code} role was not added.")

        failed_tags: list[str] = []
        if player_rows is None:
            try:
                player_rows = await self.account_links.lookup_players(player_tags)
            except (OSError, RuntimeError):
                self.logger.exception(
                    "Player lookup failed during /accept for user_id=%s",
                    user.id,
                )
                player_rows = []

        linkable_tags = {row["player_tag"] for row in player_rows}
        failed_tags.extend(tag for tag in player_tags if tag not in linkable_tags)

        for row in player_rows:
            tag = str(row["player_tag"])
            try:
                await self.account_links.upsert_link(
                    player_tag=tag,
                    discord_user_id=user.id,
                    player_name_last_seen=str(row["player_name"]),
                )
            except (OSError, sqlite3.Error, RuntimeError):
                self.logger.exception(
                    "Account link failed during /accept: user_id=%s player_tag=%s",
                    user.id,
                    tag,
                )
                failed_tags.append(tag)
        if failed_tags:
            failures.append(
                "Clash accounts were not linked: "
                + ", ".join(f"`{tag}`" for tag in failed_tags)
                + "."
            )

        try:
            await self.account_links.refresh_linked_boards()
        except (
            discord.Forbidden,
            discord.HTTPException,
            OSError,
            RuntimeError,
        ):
            self.logger.exception(
                "Failed refreshing missing-elder boards after /accept for user_id=%s",
                user.id,
            )

        try:
            await target_channel.send(welcome_msg)
        except (discord.Forbidden, discord.HTTPException):
            self.logger.exception(
                "Acceptance message failed during /accept for user_id=%s channel_id=%s",
                user.id,
                target_channel.id,
            )
            failures.append("Welcome message was not posted.")

        try:
            trial_result = await self.start_trial_for_accept(
                target_channel,
                days,
                user.id,
                actor_id=actor_id,
                via=via,
            )
        except (
            discord.Forbidden,
            discord.HTTPException,
            OSError,
            RuntimeError,
            sqlite3.Error,
        ):
            self.logger.exception(
                "Trial start failed during /accept for user_id=%s channel_id=%s",
                user.id,
                target_channel.id,
            )
            trial_result = TrialStartResult(started=False)
        if not trial_result.started:
            failures.append("Trial tracking was not started.")
        elif not trial_result.ticket_renamed:
            failures.append("Ticket was not renamed for the trial.")
        scheduled = (rename_notice(target_channel, trial_result.rename_due)
                     if trial_result.rename_due else None)

        try:
            await self.achievement_rewards.award_achievement(
                user.id,
                "fresh_recruit",
            )
        except (OSError, sqlite3.Error):
            self.logger.exception(
                "Fresh Recruit award failed during /accept for user_id=%s",
                user.id,
            )
            failures.append("Fresh Recruit achievement was not awarded.")
        else:
            self.logger.info(
                "Fresh Recruit award requested for user_id=%s",
                user.id,
            )

        await self.record_decision("accepted", target_channel.id, user.id, actor_id=actor_id, via=via,
                                   detail={"clans": list(valid_clans), "trial_days": days})

        if failures:
            lines = [
                f"Acceptance is incomplete for {user.mention}:",
                *(f"- {failure}" for failure in failures),
                "",
                "Other acceptance steps were completed.",
            ]
            return {"issue": None, "failures": tuple(failures),
                    "message": "\n".join(lines), "rename_notice": scheduled}
        return {"issue": None, "failures": (), "message": None, "rename_notice": scheduled}
