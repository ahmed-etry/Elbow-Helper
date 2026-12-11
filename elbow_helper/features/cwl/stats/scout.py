"""Private scouting reports for the next CWL opponent."""

from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import logging
from time import monotonic

import discord

from elbow_helper.data.reads.cwl import CwlReads
from elbow_helper.domain.armies import decode_army
from elbow_helper.domain.army_units import SPELL_HOUSING_SPACE, TROOP_HOUSING_SPACE
from elbow_helper.domain.player_tags import clash_profile_url, encode_clash_tag
from elbow_helper.domain.wars import normalize_war_state
from elbow_helper.infrastructure.clash import ClashClient
from elbow_helper.infrastructure.discord.application_emojis import ApplicationEmojiCatalog, ApplicationEmojiProvider

from ..record import FAILURES, complete_lineup
from .report import STATS_COLOR


LOGGER = logging.getLogger(__name__)
CACHE_SECONDS = 180
MESSAGE_EMBED_LIMIT = 6000
FIELD_LIMIT = 1024
FIELD_COUNT_LIMIT = 25
CLASH_UNAVAILABLE = "Clash data is unavailable right now. Try again later."
SPACER = "\u200b"
SCOUT_EMOJIS = ("blank", "war_sword", "war_red_star", "war_empty_star", "war_yellow_star", "Troops")
SPELL_EMOJI_NAMES = {"Invisibility Spell": "Invisible", "Angry Spell": "angry_spell"}
UNKNOWN_HOUSING: set[tuple[str, str]] = set()


@dataclass(frozen=True)
class ScoutProfile:
    league: tuple[int, str] = (-1, "Unknown")
    town_hall: int | None = None


@dataclass(frozen=True)
class ScoutRound:
    in_war: bool
    stars: dict[str, int | None]

    def result(self, player_tag: str) -> str:
        if player_tag not in self.stars:
            return "-"
        stars = self.stars[player_tag]
        return str(stars) if stars is not None else "?" if self.in_war else "x"


@dataclass
class ArmyUsage:
    count: int = 0
    troops: Counter[str] = field(default_factory=Counter)
    spells: Counter[str] = field(default_factory=Counter)


def _housing(army: dict, category: str, sizes: dict[str, int]) -> Counter[str]:
    used = Counter()
    for unit, count in army.get(category, {}).items():
        if unit in sizes and type(count) is int:
            used[unit] = count * sizes[unit]
        elif (category, unit) not in UNKNOWN_HOUSING:
            UNKNOWN_HOUSING.add((category, unit))
            LOGGER.warning("Scout housing space missing for %s unit %s", category, unit)
    return used


def _compact_emojis(units: Counter[str], catalog: ApplicationEmojiCatalog) -> str:
    tokens = []
    for unit, _ in units.most_common(3):
        name = SPELL_EMOJI_NAMES.get(unit) or "".join(
            character for character in unit.removesuffix(" Spell") if character.isalnum()
        )
        if token := catalog.get(name):
            tokens.append(token)
    return "".join(tokens)


def _army_lines(hits: list[tuple[int, str | None]], catalog: ApplicationEmojiCatalog) -> list[str]:
    armies = defaultdict(ArmyUsage)
    for _, code in hits:
        army = decode_army(code)
        troops = _housing(army, "troops", TROOP_HOUSING_SPACE)
        spells = _housing(army, "spells", SPELL_HOUSING_SPACE)
        # Group variants by the main troops, leaving support Healers out of the key.
        main = Counter({unit: space for unit, space in troops.items() if unit != "Healer"})
        if not (troops or spells):
            continue
        key = frozenset(unit for unit, _ in main.most_common(2))
        usage = armies[key]
        usage.count += 1
        usage.troops.update(troops)
        usage.spells.update(spells)
    lines = []
    for usage in sorted(armies.values(), key=lambda army: army.count, reverse=True)[:2]:
        troops = _compact_emojis(usage.troops, catalog)
        spells = _compact_emojis(usage.spells, catalog)
        if troops or spells:
            lines.append(_with_emojis(catalog, ("blank", "Troops"), " · ".join(filter(None, (troops, spells)))))
    return lines


def _with_emojis(catalog: ApplicationEmojiCatalog, names: tuple[str, ...], text: str) -> str:
    return " ".join((*filter(None, (catalog.get(name) for name in names)), text))


def _player_value(
    tag: str, member: dict, profile: ScoutProfile, hits: list[tuple[int, str | None]],
    rounds: list[ScoutRound], catalog: ApplicationEmojiCatalog,
) -> str:
    name = member["name"].replace("_", "\\_")
    stars = [score for score, _ in hits]
    ranked = f"`{len(stars)}` ranked hit{'' if len(stars) == 1 else 's'}"
    if stars:
        ranked += f", avg `{sum(stars) / len(stars):.2f}`"
    lines = [_with_emojis(catalog, (f"th{profile.town_hall}",), name),
             _with_emojis(catalog, ("blank", "war_sword"), ranked)]
    for score, label, emoji in ((1, "one-star", "war_red_star"), (0, "zero-star", "war_empty_star")):
        count = stars.count(score)
        lines.append(_with_emojis(catalog, ("blank", emoji), f"`{count}` {label}{'' if count == 1 else 's'}"))
    if rounds:
        cwl = " ".join(round_.result(tag) for round_ in rounds)
        lines.append(_with_emojis(catalog, ("blank", "war_yellow_star"), f"CWL `{cwl}`"))
    lines.extend(_army_lines(hits, catalog))
    return "\n".join(lines)


def _header(opponent: dict, number: int, rounds: list[ScoutRound], catalog: ApplicationEmojiCatalog) -> discord.Embed:
    tag = opponent["tag"]
    badge = (opponent.get("badgeUrls") or {}).get("large")
    heading = _with_emojis(catalog, ("war_sword",), f"Round {number} opponent")
    embed = discord.Embed(title="CWL Scout", description=f"{heading}\n{SPACER}", colour=STATS_COLOR)
    embed.set_author(name=f"{opponent['name']} ({tag})", url=clash_profile_url("Clan", tag), icon_url=badge)
    if badge:
        embed.set_thumbnail(url=badge)
    if rounds:
        notes = [
            _with_emojis(catalog, ("war_yellow_star",), f"Rounds 1 to {len(rounds)}, left to right"),
            _with_emojis(catalog, ("blank",), "`-` not in lineup"),
            _with_emojis(catalog, ("blank",), "`x` missed attack"),
        ]
        if any(round_.in_war and None in round_.stars.values() for round_ in rounds):
            notes.append(_with_emojis(catalog, ("blank",), "`?` not attacked yet"))
        embed.add_field(name="CWL Stars", value="\n".join(notes), inline=False)
    notes = (_with_emojis(catalog, ("Troops",), "Armies used in ranked hits,"),
             _with_emojis(catalog, ("blank",), "most used first"), SPACER)
    embed.add_field(name="Ranked Armies", value="\n".join(notes), inline=False)
    return embed


def _discord_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def scout_pages(
    opponent: dict, number: int, lineup: dict[str, dict], profiles: dict[str, ScoutProfile],
    hits: dict[str, list[tuple[int, str | None]]], rounds: list[ScoutRound], catalog: ApplicationEmojiCatalog,
) -> list[discord.Embed]:
    leagues = defaultdict(list)
    for tag, member in lineup.items():
        profile = profiles[tag]
        leagues[profile.league].append(_player_value(tag, member, profile, hits.get(tag, []), rounds, catalog))

    header = _header(opponent, number, rounds, catalog)
    header_length = sum(_discord_length(text) for text in (header.author.name, header.title, header.description))
    header_length += sum(_discord_length(field.name + field.value) for field in header.fields)
    pages, length = [header], header_length
    ordered_leagues = sorted(leagues, reverse=True)
    for group_index, league in enumerate(ordered_leagues):
        values = leagues[league]
        name = league[1]
        for index, value in enumerate(values):
            if index == len(values) - 1 and group_index < len(ordered_leagues) - 1:
                value += f"\n{SPACER}"
            value_length = _discord_length(value)
            if value_length > FIELD_LIMIT:
                raise ValueError("Scout player exceeds Discord's field limit")
            label = name if index == 0 else SPACER
            if (len(pages[-1].fields) == FIELD_COUNT_LIMIT
                    or length + _discord_length(label) + value_length > MESSAGE_EMBED_LIMIT):
                pages.append(_header(opponent, number, rounds, catalog))
                length, label = header_length, name
            pages[-1].add_field(name=label, value=value, inline=False)
            length += _discord_length(label) + value_length
    return pages


class CwlScout:
    def __init__(self, client: ClashClient, reads: CwlReads, emojis: ApplicationEmojiProvider):
        self.client = client
        self.reads = reads
        self.emojis = emojis
        self._profile_lock = asyncio.Lock()
        self._profiles: dict[str, tuple[float, ScoutProfile]] = {}

    async def report(
        self, war: dict, lineup: dict[str, dict], prior_wars: list[dict], at: int,
    ) -> list[discord.Embed] | None:
        opponent, number = war["opponent"], war["_round"]
        showing_battle = normalize_war_state(war["state"]) == "inwar"
        shown = [*prior_wars, war] if showing_battle else prior_wars
        if [round_["_round"] for round_ in shown] != list(range(1, number + int(showing_battle))):
            return []
        rounds = []
        for round_ in shown:
            members = complete_lineup(round_, opponent["tag"])
            if members is None:
                return []
            stars = {tag: attacks[0]["stars"] if (attacks := member.get("attacks")) else None
                     for tag, member in members.items()}
            rounds.append(ScoutRound(normalize_war_state(round_["state"]) == "inwar", stars))

        try:
            data = await self.reads.scout_data(war["_season_id"], war["_warTag"], opponent["tag"], lineup, at)
        except FAILURES:
            LOGGER.warning("Could not read saved Scout data for %s", war["_warTag"], exc_info=True)
            return None
        if data is None:
            return []
        order, hits = data
        lineup = {tag: lineup[tag] for tag in dict.fromkeys((*order, *lineup))}
        profiles = await self._lineup_profiles(lineup)
        if all(profile is None for profile in profiles):
            return None
        by_tag = {tag: profile or ScoutProfile() for tag, profile in zip(lineup, profiles, strict=True)}
        catalog = await self.emojis.get(required_names=(
            *SCOUT_EMOJIS, *(f"th{profile.town_hall}" for profile in by_tag.values() if profile.town_hall is not None),
        ))
        return scout_pages(opponent, number, lineup, by_tag, hits, rounds, catalog)

    async def _lineup_profiles(self, lineup: dict[str, dict]) -> list[ScoutProfile | None]:
        async with self._profile_lock:
            now = monotonic()
            self._profiles = {tag: entry for tag, entry in self._profiles.items() if entry[0] > now}
            missing = [tag for tag in lineup if tag not in self._profiles]
            profiles = await asyncio.gather(*(self._read_player(tag) for tag in missing))
            expires = monotonic() + CACHE_SECONDS
            self._profiles.update((tag, (expires, profile)) for tag, profile in zip(missing, profiles, strict=True)
                                  if profile is not None)
            return [self._profiles[tag][1] if tag in self._profiles else None for tag in lineup]

    async def _read_player(self, tag: str) -> ScoutProfile | None:
        response = await self.client.get(f"/players/{encode_clash_tag(tag)}", attempts=1, fresh=True)
        if not response.ok or response.error is not None or not (profile := response.payload_object):
            return None
        town_hall = profile.get("townHallLevel")
        tier = profile.get("leagueTier")
        league = ScoutProfile().league
        if (isinstance(tier, dict) and type(tier.get("id")) is int
                and isinstance(tier.get("name"), str) and tier["name"]):
            league = tier["id"], tier["name"]
        return ScoutProfile(league, town_hall if type(town_hall) is int else None)
