"""Refresh the clan cards already posted in the clans channel."""

from __future__ import annotations

import logging
from copy import deepcopy
from urllib.parse import parse_qs, urlparse

import discord
from discord.ext import tasks

from elbow_helper.configuration.channels import CLAN_CARDS
from elbow_helper.domain.player_tags import encode_clash_tag, normalize_player_tag
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider

LOGGER = logging.getLogger(__name__)
MESSAGES = ((1579677885269020783, 8), (1579677919167381630, 4))
FIELD_ORDER = ("Accepting", "Group", "CWL", "War Record", "Win Streak")


def _set_field(fields: list[dict], name: str, value: str | None) -> None:
    index = next((i for i, field in enumerate(fields) if field.get("name") == name), None)
    if value is None:
        if index is not None:
            fields.pop(index)
        return
    field = {"name": name, "value": value, "inline": False}
    if index is not None:
        fields[index] = field
        return
    order = FIELD_ORDER.index(name)
    insert_at = next((i for i, current in enumerate(fields)
                      if current.get("name") in FIELD_ORDER[order + 1:]), len(fields))
    fields.insert(insert_at, field)


def update_card(embed: discord.Embed, clan: dict, emojis) -> dict:
    """Return a card dictionary with only values owned by Clash changed."""
    result = deepcopy(embed.to_dict())
    title = result.get("title", "")
    if clan.get("name") and " | " in title:
        result["title"] = f"{clan['name']} | {title.rsplit(' | ', 1)[1]}"
    badges = clan.get("badgeUrls")
    badge = badges.get("medium") if isinstance(badges, dict) else None
    if badge:
        result["thumbnail"] = {**result.get("thumbnail", {}), "url": badge}

    fields = result.get("fields", [])
    war_league = clan.get("warLeague")
    league = war_league.get("name") if isinstance(war_league, dict) else None
    if isinstance(league, str):
        if league == "Unranked":
            _set_field(fields, "CWL", None)
        else:
            _, _, division = league.rpartition(" ")
            tier, _, _ = league.partition(" ")
            token = emojis.get(f"cwl_{tier.lower()}_{len(division)}") if division else None
            if token:
                _set_field(fields, "CWL", f"{token} {league}")

    if any(field.get("name") == "Accepting" for field in fields):
        wins = clan.get("warWins")
        losses = clan.get("warLosses")
        if wins is not None:
            record = f"⚔️ `{wins}` wins, `{losses}` losses" if wins and losses is not None else None
            if not wins:
                _set_field(fields, "War Record", None)
                _set_field(fields, "Win Streak", None)
            elif losses is not None:
                _set_field(fields, "War Record", record)
            if wins:
                streak = clan.get("warWinStreak")
                if streak is not None:
                    _set_field(fields, "Win Streak", f"🔥 `{streak}` wars" if streak >= 5 else None)

    if fields:
        result["fields"] = fields
    else:
        result.pop("fields", None)
    description = result.get("description", "").removesuffix("\n\u200b")
    result["description"] = description + ("\n\u200b" if fields else "")
    return result


def _comparable(embed: dict) -> dict:
    value = deepcopy(embed)
    value.pop("image", None)
    return value


class ClanCardsMixin:
    @tasks.loop(hours=24)
    async def _clan_cards_loop(self) -> None:
        try:
            await self._refresh_clan_cards()
        except Exception:
            LOGGER.exception("Clan card refresh failed")

    @_clan_cards_loop.before_loop
    async def _before_clan_cards_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def _refresh_clan_cards(self) -> None:
        provider = get_application_emoji_provider(self.bot)
        channel = self.bot.get_channel(CLAN_CARDS)
        if channel is None:
            channel = await self.bot.fetch_channel(CLAN_CARDS)
        for message_id, expected_count in MESSAGES:
            try:
                message = await channel.fetch_message(message_id)
                if len(message.embeds) != expected_count or message.embeds[0].url:
                    raise ValueError("unexpected clan-card message embeds")
                cards = []
                emoji_names = set()
                for embed in message.embeds[1:]:
                    tag_value = parse_qs(urlparse(embed.url).query).get("tag", [None])[0]
                    tag = normalize_player_tag(tag_value)
                    if not tag:
                        raise ValueError("clan card has no valid tag in its URL")
                    try:
                        response = await self.bot.clash_client.get(
                            f"clans/{encode_clash_tag(tag)}"
                        )
                        clan = response.payload_object if response.ok else None
                    except Exception:
                        LOGGER.exception("Clash lookup failed for clan card %s", message_id)
                        clan = None
                    cards.append((embed, clan))
                    war_league = clan.get("warLeague") if clan else None
                    league = war_league.get("name") if isinstance(war_league, dict) else None
                    if isinstance(league, str) and league != "Unranked":
                        _, _, division = league.rpartition(" ")
                        tier, _, _ = league.partition(" ")
                        if division:
                            emoji_names.add(f"cwl_{tier.lower()}_{len(division)}")
                catalog = await provider.get(required_names=emoji_names)
                updated = [
                    update_card(embed, clan, catalog) if clan else deepcopy(embed.to_dict())
                    for embed, clan in cards
                ]
                before = [embed.to_dict() for embed in message.embeds]
                if all(_comparable(old) == _comparable(new)
                       for old, new in zip(before[1:], updated)):
                    continue
                before[0]["image"] = {**before[0].get("image", {}), "url": "attachment://banner.png"}
                for card in updated:
                    card["image"] = {**card.get("image", {}), "url": "attachment://strip.png"}
                await message.edit(embeds=[discord.Embed.from_dict(item) for item in [before[0], *updated]])
            except discord.NotFound:
                LOGGER.warning("Clan card message %s is missing", message_id)
            except Exception:
                LOGGER.exception("Could not refresh clan card message %s", message_id)

