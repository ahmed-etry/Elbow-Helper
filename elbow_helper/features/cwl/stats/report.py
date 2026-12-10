"""Standings and private stats for the CWL war board."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import discord

from elbow_helper.domain.wars import attacks_per_member, normalize_war_state, score_result
from elbow_helper.infrastructure.discord.application_emojis import ApplicationEmojiCatalog
from elbow_helper.infrastructure.discord.war_boards import coc_time_to_datetime


STATS_COLOR = 0x6E3C38
RANKING_EMOJIS = ("blank", "green_up", "red_down", "war_yellow_star", "war_fire_total", "cwl_medal")
ROUND_RESULT_ICONS = {"win": "GreenTick", "lose": "RedCross", "tie": "PartialTick"}
ROUND_EMOJIS = (*ROUND_RESULT_ICONS.values(), "Clock", "loading", "war_yellow_star", "war_sword", "war_fire_total")


@dataclass(frozen=True)
class League:
    name: str
    trophy: str
    emoji: str
    promotion: int
    demotion: int
    medals: tuple[int, ...]

    def direction(self, rank: int) -> int:
        if rank <= self.promotion:
            return 1
        return -1 if rank >= self.demotion else 0


# The promotion thresholds and medal awards are in league order (48000000–48000022).
_LEAGUE_AWARDS = (
    (3, 9, (46, 44, 42, 40, 38, 36, 34, 32)),
    (3, 9, (46, 44, 42, 40, 38, 36, 34, 32)),
    (3, 8, (58, 56, 54, 52, 50, 48, 46, 44)),
    (3, 8, (70, 68, 66, 64, 62, 60, 58, 56)),
    (2, 8, (88, 85, 82, 79, 76, 73, 70, 67)),
    (2, 7, (106, 103, 100, 97, 94, 91, 88, 85)),
    (2, 7, (124, 121, 118, 115, 112, 109, 106, 103)),
    (2, 7, (148, 144, 140, 136, 132, 128, 124, 120)),
    (2, 7, (172, 168, 164, 160, 156, 152, 148, 144)),
    (2, 7, (196, 192, 188, 184, 180, 176, 172, 168)),
    (2, 7, (220, 216, 212, 208, 204, 200, 196, 192)),
    (2, 7, (244, 240, 236, 232, 228, 224, 220, 216)),
    (2, 7, (274, 269, 264, 259, 254, 249, 244, 239)),
    (2, 7, (304, 299, 294, 289, 284, 279, 274, 269)),
    (2, 7, (334, 329, 324, 319, 314, 309, 304, 299)),
    (1, 7, (364, 359, 354, 349, 344, 339, 334, 329)),
    (1, 7, (388, 384, 380, 376, 372, 368, 364, 360)),
    (1, 7, (412, 408, 404, 400, 396, 392, 388, 384)),
    (1, 7, (436, 432, 428, 424, 420, 416, 412, 408)),
    (1, 7, (454, 451, 448, 445, 442, 439, 436, 433)),
    (1, 7, (472, 469, 466, 463, 460, 457, 454, 451)),
    (1, 7, (490, 487, 484, 481, 478, 475, 472, 469)),
    (0, 7, (508, 505, 502, 499, 496, 493, 490, 487)),
)
_LEAGUE_NAMES = (
    ("Unranked", "unranked", "blank"),
    *(
        (f"{tier} League {roman}", f"{tier.lower()}_league_{division}", f"cwl_{tier.lower()}_{division}")
        for tier in ("Bronze", "Silver", "Gold", "Crystal", "Master", "Champion", "Titan")
        for division, roman in ((3, "III"), (2, "II"), (1, "I"))
    ),
    ("Legend League", "legend_league", "cwl_legend"),
)
LEAGUES = {name: League(name, trophy, emoji, *awards)
           for (name, trophy, emoji), awards in zip(_LEAGUE_NAMES, _LEAGUE_AWARDS, strict=True)}


@dataclass
class Standing:
    tag: str
    name: str
    badge: str | None
    stars: int = 0
    destruction: float = 0.0
    wins: int = 0


@dataclass(frozen=True)
class Ranking:
    season: str
    clan_tag: str
    league: League
    round_number: int
    round_count: int
    standings: tuple[Standing, ...]
    rank: int

    @property
    def medals(self) -> int:
        return self.league.medals[self.rank - 1]


def round_result(own: dict[str, Any], other: dict[str, Any]) -> str | None:
    return score_result(
        {"stars": own.get("stars"), "destruction": own.get("destructionPercentage")},
        {"stars": other.get("stars"), "destruction": other.get("destructionPercentage")},
    )


def build_ranking(
    season: str, clan_tag: str, league: League, round_number: int, round_count: int,
    clans: list[dict[str, Any]], wars: list[dict[str, Any]],
) -> Ranking:
    standings: dict[str, Standing] = {}

    def standing(clan: dict[str, Any]) -> Standing:
        tag = clan["tag"]
        return standings.setdefault(tag, Standing(tag, clan["name"], (clan.get("badgeUrls") or {}).get("large")))

    for war in wars:
        state = normalize_war_state(war["state"])
        if state not in ("inwar", "warended"):
            continue
        own, other = war["clan"], war["opponent"]
        for side, rival in ((own, other), (other, own)):
            row = standing(side)
            won = state == "warended" and round_result(side, rival) == "win"
            row.stars += side["stars"] + 10 * won
            row.destruction += side["destructionPercentage"] * war["teamSize"]
            row.wins += int(won)
    for clan in clans:
        standing(clan)
    rows = tuple(sorted(standings.values(), key=lambda row: (-row.stars, -row.destruction)))
    rank = next(index for index, row in enumerate(rows, 1) if row.tag == clan_tag)
    return Ranking(season, clan_tag, league, round_number, round_count, rows, rank)


def season_date(season: str) -> datetime:
    return datetime.strptime(season, "%Y-%m")


def ranking_title(season: str) -> str:
    return f"Clan War League Ranking ({season_date(season):%b %Y})"


def ranking_embed(ranking: Ranking, guaranteed_bonuses: int, catalog: ApplicationEmojiCatalog) -> discord.Embed:
    def emoji(name: str) -> str:
        return catalog.get(name) or ""

    lines = [f"{emoji('blank')} `\u200e #  STAR  DEST%  NAME           `"]
    for rank, row in enumerate(ranking.standings, 1):
        direction = ranking.league.direction(rank)
        arrow = emoji({1: "green_up", -1: "red_down", 0: "blank"}[direction])
        name = row.name.replace("`", "")[:15]
        lines.append(f"{arrow} `\u200e{rank:>2}  {row.stars:>4}  {round(row.destruction):>5}  {name:<15}`")
    own = ranking.standings[ranking.rank - 1]
    lines.extend((
        "",
        f"{emoji(ranking.league.emoji)} Rank {ranking.rank}  {emoji('war_yellow_star')} {own.stars}  "
        f"{emoji('war_fire_total')} {round(own.destruction)}%",
        f"{emoji('cwl_medal')} Max. {ranking.medals} medals | {guaranteed_bonuses + own.wins} bonuses",
    ))
    embed = discord.Embed(title=ranking_title(ranking.season), description="\n".join(lines), color=STATS_COLOR)
    return embed.set_image(url="attachment://ranking.png")


@dataclass
class MemberStats:
    name: str
    town_hall: int | None
    stars: int = 0
    destruction: float = 0
    hits: int = 0
    available: int = 0
    hits_known: bool = True


def _code_cells(left: str, icon: str, right: str) -> str:
    return f"`\u200e{left:>8} \u200f`\u200e \u2002 {icon} \u2002 `\u200e {right:<8}\u200f`"


def private_stats_embeds(
    season: str, clan_tag: str, wars: list[dict[str, Any]], catalog: ApplicationEmojiCatalog,
) -> list[discord.Embed]:
    def emoji(name: str) -> str:
        return catalog.get(name) or ""

    blocks = []
    members: dict[str, MemberStats] = {}
    for war in sorted(wars, key=lambda row: row["_round"]):
        state = normalize_war_state(war["state"])
        if state not in ("inwar", "warended"):
            continue
        clan, opponent = war["clan"], war["opponent"]
        coverage = war.get("_coverage", {})
        own = coverage.get("own")
        if clan["tag"] != clan_tag:
            clan, opponent = opponent, clan
            own = coverage.get("opponent")
        if clan["tag"] != clan_tag:
            continue
        per_member = attacks_per_member(war)
        for member in clan.get("members") or ():
            tag = member["tag"]
            row = members.setdefault(tag, MemberStats(member.get("name") or tag, member.get("townhallLevel")))
            attacks = member.get("attacks") or ()
            row.available += per_member
            if own is not None and not own["attacks_complete"] and len(attacks) < per_member:
                row.hits_known = False
            for hit in attacks:
                row.hits += 1
                row.stars += hit.get("stars") or 0
                row.destruction += hit.get("destructionPercentage") or 0

        end = coc_time_to_datetime(war.get("endTime"))
        if end is None or any(side.get(field) is None for side in (clan, opponent)
                              for field in ("stars", "destructionPercentage", "attacks")):
            continue
        ended = state == "warended"
        icon = ROUND_RESULT_ICONS[round_result(clan, opponent)] if ended else "loading"
        own_name, rival_name = (discord.utils.escape_markdown(side.get("name") or side["tag"]) for side in (clan, opponent))
        total = war["teamSize"] * per_member
        blocks.append("\n".join((
            f"{emoji(icon)} **{own_name}** vs **{rival_name}**",
            f"{emoji('Clock')} Round {war['_round']} · {'ended' if ended else 'ends'} {discord.utils.format_dt(end, 'R')}",
            _code_cells(str(clan["stars"]), emoji("war_yellow_star"), str(opponent["stars"])),
            _code_cells(f"{clan['attacks']}/{total}", emoji("war_sword"), f"{opponent['attacks']}/{total}"),
            _code_cells(f"{clan['destructionPercentage']:.2f}%", emoji("war_fire_total"),
                        f"{opponent['destructionPercentage']:.2f}%"),
        )))

    lines = ["`\u200e #  STR  DEST  HIT  TH `"]
    for rank, row in enumerate(sorted(members.values(), key=lambda row: (-row.stars, -row.destruction)), 1):
        hits = f"{row.hits}/{row.available}" if row.hits_known else ""
        destruction = f"{row.destruction:g}%"
        name = "".join(f"\\{ch}" if ch in "*_~`|>\\" else ch for ch in row.name)
        town_hall = row.town_hall or ""
        lines.append(f"`\u200e{rank:>2}  {row.stars:>3}  {destruction:>4}  {hits:>3}  {town_hall:>2} `{name}")
    date = season_date(season)
    return [
        discord.Embed(title=f"Clan War League Stats ({date:%b %Y})", description="\n\n".join(blocks), color=STATS_COLOR),
        discord.Embed(title=f"Clan War League Stars ({date:%b %Y})", description="\n".join(lines), color=STATS_COLOR),
    ]
