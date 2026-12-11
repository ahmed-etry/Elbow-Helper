"""Rank CWL bonus accounts and render the draft and member post."""

import discord

from elbow_helper.configuration.clans import CLAN_CWL_ROLE_IDS, CLAN_NAMES
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.domain.player_tags import clash_profile_url
from elbow_helper.domain.wars import attacks_per_member

from ..stats.report import season_date


GAP = "\n\u200b"
POST_INTRO = ("CWL bonuses have been distributed based on the player's performance, help in war, "
              "and opponent's strength to:")
FULL_DAYS = 5


def guaranteed_bonus_slots(league_name: str | None, war_size: int | None) -> int:
    slots_by_size = {
        5: {"master": 1},
        15: {
            "bronze": 1, "silver": 1,
            "gold": 2, "crystal": 2,
            "master": 3, "champion": 4, "titan": 5, "legend": 6,
        },
        30: {"bronze": 2, "silver": 2, "gold": 4, "crystal": 4, "master": 6},
    }
    normalized = (league_name or "").lower()
    slots_by_league = slots_by_size.get(war_size, slots_by_size[15])
    return next((slots for league, slots in slots_by_league.items() if league in normalized), 0)


def _did_clan_win_war(war, clan_tag):
    own = war.get("clan", {}) or {}
    opponent = war.get("opponent", {}) or {}
    if own.get("tag") != clan_tag and opponent.get("tag") == clan_tag:
        own, opponent = opponent, own
    own_stars = int(own.get("stars") or 0)
    opponent_stars = int(opponent.get("stars") or 0)
    if own_stars != opponent_stars:
        return own_stars > opponent_stars
    own_destruction = float(own.get("destructionPercentage") or 0.0)
    opponent_destruction = float(opponent.get("destructionPercentage") or 0.0)
    return own_destruction > opponent_destruction


def bonus_count(wars, clan_tag, league_name):
    war_size = next((war["teamSize"] for war in wars if war.get("teamSize")), None)
    return guaranteed_bonus_slots(league_name, war_size) + sum(
        _did_clan_win_war(war, clan_tag) for war in wars
    )


def _missed(account):
    return account["expected"] - account["used"]


def rank_accounts(wars, roster):
    accounts = {}
    for war in wars:
        # Clash's map positions can have gaps. Rank the base inside its own lineup.
        places = {member["tag"]: place for place, member in enumerate(war["opponent"]["members"], 1)}
        for member in war["clan"]["members"]:
            tag = member["tag"]
            account = accounts.setdefault(tag, {"tag": tag, "days": 0, "stars": 0, "expected": 0,
                                                "used": 0, "positions": 0})
            account["name"] = member.get("name") or account.get("name") or tag
            account["townhall"] = member.get("townhallLevel") or account.get("townhall")
            account["days"] += 1
            account["expected"] += attacks_per_member(war)
            for attack in member["attacks"]:
                account["stars"] += attack["stars"]
                account["used"] += 1
                account["positions"] += places[attack["defenderTag"]]
    for player in roster:
        accounts.setdefault(player["tag"], {**player, "days": 0, "stars": 0, "expected": 0,
                                           "used": 0, "positions": 0})
    # Keep the replay's full-lineup threshold and opponent-position tiebreaker.
    return sorted(accounts.values(), key=lambda account: (
        not account["used"], _missed(account) > 0, account["days"] < FULL_DAYS,
        -account["stars"] / (account["expected"] or 1), account["positions"] / (account["used"] or 1),
    ))


def draft_picks(accounts, owners, helpers, count):
    waiting = set(helpers)
    preferred, players = [], []
    for account in accounts:
        tag = account["tag"]
        owner = owners.get(tag)
        account["helper"] = owner in helpers
        if not account["used"] or _missed(account):
            continue
        if owner in waiting:
            preferred.append(tag)
            waiting.remove(owner)
        else:
            players.append(tag)
    return (preferred + players)[:count]


def picked_accounts(draft):
    picked = [account for account in draft["accounts"] if account["tag"] in draft["picks"]]
    return sorted(picked, key=lambda account: not account["helper"])


def account_name(account):
    return account.get("name") or account["tag"]


def star_score(account):
    return f"`{account['stars']}` of `{account['expected'] * 3}` stars"


def draft_title(season):
    return f"{season_date(season):%B} Bonus Draft"


def draft_embed(code, draft, catalog):
    count = draft["count"]
    bonus_word = "bonus" if count == 1 else "bonuses"
    description = f"**{count}** {bonus_word} to hand out, ranked by stars."
    medal = catalog.get("cwl_medal")
    embed = discord.Embed(title=draft_title(draft["season"]), color=DEFAULT_EMBED_COLOR_HEX,
                          description=(f"{medal} {description}" if medal else description) + GAP)
    clan = draft["clan"]
    badges = clan.get("badgeUrls", {})
    badge = badges.get("medium") or badges.get("large") or badges.get("small")
    embed.set_author(name=clan.get("name") or CLAN_NAMES[code], url=clash_profile_url("Clan", clan["tag"]),
                     icon_url=badges.get("small") or badge)
    if badge:
        embed.set_thumbnail(url=badge)

    picked = picked_accounts(draft)
    next_in_line = [account for account in draft["accounts"] if account["tag"] not in draft["picks"]
                    and account["used"] and not _missed(account)][:3]
    groups = [("Helpers", [account for account in picked if account["helper"]]),
              ("Players", [account for account in picked if not account["helper"]]),
              ("Next in Line", next_in_line)]
    fields = [(name, accounts) for name, accounts in groups if accounts]
    for index, (name, accounts) in enumerate(fields):
        lines = []
        gap = GAP if index < len(fields) - 1 else ""
        for account in accounts:
            emoji = catalog.get(f"th{account['townhall']}")
            username = discord.utils.escape_mentions(discord.utils.escape_markdown(account_name(account)))
            line = f"{username} · {star_score(account)}"
            if emoji:
                line = f"{emoji} {line}"
            if lines and len("\n".join((*lines, line))) + len(gap) > 1024:
                embed.add_field(name=name, value="\n".join(lines), inline=False)
                name = "\u200b"
                lines.clear()
            lines.append(line)
        embed.add_field(name=name, value="\n".join(lines) + gap, inline=False)
    return embed


def member_post(code, draft, owners, other_clan_owners):
    members = {}
    for account in picked_accounts(draft):
        tag = account["tag"]
        owner = owners.get(tag)
        username = discord.utils.escape_mentions(discord.utils.escape_markdown(account_name(account)))
        members.setdefault(owner or tag, []).append(username)

    recipients = []
    for member, names in members.items():
        if not isinstance(member, int):
            recipients.extend(names)
            continue
        line = f"<@{member}>"
        if member in other_clan_owners:
            line += f" ({' and '.join(names)})"
        recipients.append(line)

    return "\n\n".join((f"{season_date(draft['season']):%B %Y}", POST_INTRO, "\n".join(recipients),
                        f"<@&{CLAN_CWL_ROLE_IDS[code]}>"))


def confirm_text(code, season, post):
    quote = "\n".join("> " + (line or "\u200b") for line in post.split("\n"))
    return (f"**Post {code}'s {season_date(season):%B} bonuses?**\n"
            f"This goes in {code}'s CWL bonuses thread. Members will see:\n{quote}")
