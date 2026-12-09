"""Waiting posts and transfer replies."""

from datetime import timedelta

import discord
from discord.utils import escape_mentions

from elbow_helper.configuration.clans import CLAN_TAGS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.domain.player_tags import encode_clash_tag

from .config import CWL_SEASON_TRANSFER_CLANS


PING_INTERVAL = timedelta(hours=1)
MAX_FIELD_LENGTH = 1024
MAX_EMBED_LENGTH = 6000
SPACER = "\n\u200b"
CLASH_UNAVAILABLE = "Clash data is unavailable right now. Try again later."
NO_ACCOUNTS = "You don't have any linked Clash accounts."
NAME_MARKDOWN = str.maketrans({symbol: f"\\{symbol}" for symbol in r"\_*~|`[]<>"})


class TransferPostTooLong(ValueError):
    """The waiting accounts exceed Discord's embed limits without links."""


def join_names(names):
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + f" and {names[-1]}"


def _plain_name(name):
    return escape_mentions(name).translate(NAME_MARKDOWN)


def bold_name(name):
    return f"**{_plain_name(name)}**"


def clash_url(profile, tag):
    return f"https://link.clashofclans.com/en?action=Open{profile}Profile&tag={encode_clash_tag(tag)}"


def clash_link(label, profile, tag):
    return f"[{label}](<{clash_url(profile, tag)}>)"


def _add_account_fields(embed, pending, townhall_emojis):
    groups = [[]]
    size = 0
    for index, row in enumerate(pending):
        level = row["townhall"]
        prefix = (townhall_emojis.get(level) or f"TH{level}") + " " if level else ""
        name = bold_name(row["player_name"])
        plain = prefix + name
        spacer = len(SPACER) if index == len(pending) - 1 else 0
        separator = 1 if size else 0
        if len(plain) + spacer > MAX_FIELD_LENGTH:
            raise TransferPostTooLong
        if size + separator + len(plain) + spacer > MAX_FIELD_LENGTH:
            groups.append([])
            size = 0
            separator = 0
        groups[-1].append((plain, prefix + clash_link(name, "Player", row["player_tag"])))
        size += separator + len(plain)

    # Fit the whole list without links first, then add links where there is room.
    values = ["\n".join(plain for plain, _ in group) for group in groups]
    values[-1] += SPACER
    title = "Account" if len(pending) == 1 else "Accounts"
    for index, value in enumerate(values):
        embed.insert_field_at(index, name="\u200b" if index else title, value=value, inline=False)
    remaining = MAX_EMBED_LENGTH - len(embed)
    if remaining < 0 or len(embed.fields) > 25:
        raise TransferPostTooLong

    for index, (group, field) in enumerate(zip(groups, embed.fields)):
        room = min(remaining, MAX_FIELD_LENGTH - len(field.value))
        lines = [plain for plain, _ in group]
        for line, (plain, linked) in enumerate(group):
            extra = len(linked) - len(plain)
            if extra > room:
                break
            lines[line] = linked
            room -= extra
            remaining -= extra
        spacer = SPACER if index == len(groups) - 1 else ""
        embed.set_field_at(index, name=field.name, value="\n".join(lines) + spacer, inline=False)


def waiting_content(code, pending, *, role_id):
    count = len(pending)
    if count >= 4:
        return f"<@&{role_id}> {count} players are waiting to join {code}"
    names = join_names([_plain_name(row["player_name"]) for row in pending])
    verb = "is" if count == 1 else "are"
    return f"<@&{role_id}> {names} {verb} waiting to join {code}"


def waiting_embed(code, pending, *, count, clan_name, badge_url, townhall_emojis, clock_emoji, checked_at):
    embed = discord.Embed(title="Waiting to Join", color=DEFAULT_EMBED_COLOR_HEX)
    if clan_name:
        embed.set_author(name=clan_name, icon_url=badge_url, url=clash_url("Clan", CLAN_TAGS[code]))
    embed.add_field(name="Clan Size", value=f"👥 `{count}/50`{SPACER}", inline=False)
    if checked_at is not None:
        embed.add_field(name="Last Checked", value=f"{clock_emoji} <t:{checked_at}:R>", inline=False)
    _add_account_fields(embed, pending, townhall_emojis)
    return embed


def request_reply(code, accounts, *, pinged, last_ping, added):
    names = join_names([bold_name(account.player_name) for account in accounts])
    roles = "CWL helpers" if code in CWL_SEASON_TRANSFER_CLANS else "elders"
    clan = clash_link(bold_name(code), "Clan", CLAN_TAGS[code])
    requests = "request" if len(accounts) == 1 else "requests"
    send = f"Send your {requests} to {clan}"
    if pinged:
        return f"Pinged {code}'s {roles} for {names}. {send}"
    if added:
        return f"Added {names} to the list. {code}'s {roles} were pinged <t:{int(last_ping.timestamp())}:R>. {send}"
    verb = "is" if len(accounts) == 1 else "are"
    return f"{names} {verb} already on the list. {code}'s {roles} were pinged <t:{int(last_ping.timestamp())}:R>."
