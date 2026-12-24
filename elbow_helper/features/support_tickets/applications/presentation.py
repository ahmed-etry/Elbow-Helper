"""Application message formatting and private response helpers."""

from __future__ import annotations

import re

import discord

from elbow_helper.configuration.channels import CO_ROOM_CHANNEL, SENATE_CHANNEL, TOWN_SQUARE_CHANNEL
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import CO_LEADER_ROLE_ID, CORE
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL

from .access import CASE_KINDS, REVIEW_STAGES, _label
from .roles import AREAS, LEADERSHIP, MAINS, TRACKS

BRAND = "Brown Elbow Clan Family"
NO_MENTIONS = discord.AllowedMentions.none()
VISIBLE_LINE_CHARS = 30
MIN_LAST_LINE = 12


def case_lines(row: dict) -> list[str]:
    stage, handler, due = row["stage"], row["handler"], row["due"]
    if stage == "open":
        return [f"Unclaimed · <t:{row['created']}:R>"]
    if stage == "claimed":
        return [f"<@{handler}> is following up."] + ([f"Reminder <t:{due}:D>."] if due else [])
    if stage == "candidate":
        lines = [f"<@{handler}> is following up." if handler else "Looking for someone to follow up."]
        return lines + ([f"Check-in <t:{due}:D>."] if due else [])
    label = "Candidacy proposal" if stage == "proposal" else "Final proposal"
    return [f"{label} waiting for Core."]


def _embed(
    title: str, description: str | None = None, member: discord.abc.User | None = None, crest: bool = True,
) -> discord.Embed:
    """Brown embed with the server thumbnail; the member's name and avatar on top when it is about one."""
    title = " ".join(word[:1].upper() + word[1:] for word in title.split(" "))
    embed = discord.Embed(title=title, description=description, color=discord.Color(DEFAULT_EMBED_COLOR_HEX))
    if member is not None:
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
    else:
        embed.set_author(name=BRAND, icon_url=DEFAULT_THUMBNAIL_URL)
    if crest:
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
    return embed


def _field(embed: discord.Embed, name: str, value: str) -> None:
    embed.add_field(name=name, value=value, inline=False)


def _link_url(channel_id: int, message_id: int | None = None) -> str:
    tail = f"/{message_id}" if message_id else ""
    return f"https://discord.com/channels/{GUILD_ID}/{channel_id}{tail}"


def _notice(row: dict):
    """Where the one public invitation for this record goes: (channel, text, roles to ping, button label)."""
    kind, stage, reminded = row["kind"], row["stage"], row["reminded"]
    ask = "Who can talk it through with them?"
    prefix = ("", "Still waiting after 2 days: ", "Still waiting after a week: ")[reminded]
    if stage in REVIEW_STAGES:
        text = "A leadership application is ready for review." if stage == "proposal" else \
            "A leadership candidate is ready for review."
        return SENATE_CHANNEL, f"{prefix}{text}", sorted(CORE), "Reviews"
    if kind in CASE_KINDS:
        roles = (CO_LEADER_ROLE_ID,) if reminded else ()
        if stage == "open":
            topic = "joining leadership" if kind == LEADERSHIP else "helping with CWL"
            return CO_ROOM_CHANNEL, f"{prefix}Someone’s interested in {topic}. {ask}", roles, "Applications"
        if stage == "candidate" and not row["handler"]:
            return CO_ROOM_CHANNEL, f"{prefix}A leadership candidate needs someone to follow up.", roles, "Applications"
        return None
    track = TRACKS[kind]
    if stage == "open":
        area = AREAS[MAINS[kind][0]]
        roles = ((), (track.main, track.full, area), (CO_LEADER_ROLE_ID,))[reminded]
        topic = f"the {track.label} internship" if reminded else "an internship"
        room = CO_ROOM_CHANNEL if reminded == 2 else TOWN_SQUARE_CHANNEL
        return room, f"{prefix}Someone’s interested in {topic}. {ask}", roles, \
            "Applications" if reminded == 2 else "Internships"
    if stage == "intern" and not row["handler"]:
        area = AREAS[MAINS[kind][0]]
        roles = (track.main, track.full, area) if reminded == 1 else (CO_LEADER_ROLE_ID,) if reminded == 2 else ()
        room = CO_ROOM_CHANNEL if reminded == 2 else TOWN_SQUARE_CHANNEL
        text = f"{prefix}Who can help an intern get started?"
        return room, text, roles, "Applications" if reminded == 2 else "Internships"
    if stage == "requested":
        return CO_ROOM_CHANNEL, f"{prefix}An intern is ready for approval.", (CO_LEADER_ROLE_ID,), "Applications"
    return None



def _state_lines(row: dict) -> list[str]:
    """Where a record stands, one short fact per line."""
    if row["kind"] in CASE_KINDS:
        return case_lines(row)
    stage, handler, due = row["stage"], row["handler"], row["due"]
    if stage == "open":
        return [f"Unclaimed · <t:{row['created']}:R>"]
    if stage == "claimed":
        return [f"<@{handler}> is following up."] + ([f"Reminder <t:{due}:D>."] if due else [])
    if stage == "requested":
        return ["Waiting for approval."]
    if not handler:
        return ["Looking for help."]
    return [f"<@{handler}> is helping.", f"Check-in <t:{due}:D>." if due else "No check-in set."]


def _visible_len(word: str) -> int:
    """Characters a word shows: Markdown marks are hidden and a mention or time shows about 8."""
    return len(re.sub(r"<[^>]+>", "x" * 8, word.replace("**", "").replace("`", "")))


def _wrap(text: str) -> list[str]:
    """Break between words so lines show about 30 characters; mentions and times stay whole."""
    lines: list[list[str]] = []
    width = 0
    for word in text.split():
        size = _visible_len(word)
        if lines and width + 1 + size <= VISIBLE_LINE_CHARS:
            lines[-1].append(word)
            width += 1 + size
        else:
            lines.append([word])
            width = size

    def shown(words: list[str]) -> int:
        return sum(_visible_len(word) for word in words) + len(words) - 1

    # A short last line borrows whole words from the line above while that line stays at least as long.
    while len(lines) > 1 and shown(lines[-1]) < MIN_LAST_LINE and len(lines[-2]) > 1:
        above, last = lines[-2][:-1], [lines[-2][-1], *lines[-1]]
        if shown(last) > VISIBLE_LINE_CHARS or shown(above) < shown(last):
            break
        lines[-2:] = [above, last]
    return [" ".join(words) for words in lines]


def _long(emoji: str, text: str, blank: str | None) -> str:
    """A field value wrapped like member_lifecycle's reason: continuation lines indented by the blank emoji."""
    return f"{emoji} " + (f"\n{blank} " if blank else "\n").join(_wrap(text))


def _note(emoji: str, text: str, blank: str | None) -> str:
    """Keep member-written text literal, including role mentions and masked links."""
    plain = discord.utils.escape_mentions(text).replace("<", "‹").replace(">", "›")
    return _long(emoji, discord.utils.escape_markdown(plain, ignore_links=False), blank)


def _timed(clock: str | None, text: str) -> str:
    """A time line led by the bot's Clock emoji; no icon when the bot doesn't have it."""
    return f"{clock} {text}" if clock else text


def _progress_fields(embed: discord.Embed, row: dict, clock: str | None = None) -> None:
    stage, handler, due = row["stage"], row["handler"], row["due"]
    if stage == "open":
        _field(embed, "Status", "🆕 Unclaimed")
        _field(embed, "Opened", _timed(clock, f"<t:{row['created']}:R>"))
        return
    if stage == "claimed":
        _field(embed, "Following Up", f"🙋 <@{handler}>")
        if due:
            _field(embed, "Reminder", _timed(clock, f"<t:{due}:D>"))
        return
    if stage == "requested":
        _field(embed, "Status", _timed(clock, "Waiting for approval"))
    _field(embed, "Helping", f"🎓 <@{handler}>" if handler else "🎓 None yet")
    if stage == "intern" and handler:
        _field(embed, "Check-In", _timed(clock, f"<t:{due}:D>" if due else "Not set"))


def _detail_embed(
    row: dict, member: discord.abc.User | None = None, blank: str | None = None, clock: str | None = None,
    *, review_notes: bool = False,
) -> discord.Embed:
    kind, stage = row["kind"], row["stage"]
    embed = _embed(_label(kind), member=member)
    if member is None:
        _field(embed, "Applicant", f"👤 <@{row['applicant']}>\n​")
    _progress_fields(embed, row, clock)
    if member is not None:
        last = embed.fields[-1]
        embed.set_field_at(len(embed.fields) - 1, name=last.name, value=f"{last.value}\n​", inline=False)
    if stage in ("open", "claimed"):
        _field(embed, "Ask Them", "💬 What would they like to help with?")
        if stage == "claimed":
            _field(embed, "Getting Started", _long(
                "🤝", "Agree on something small to try together."
                + (" After you talk, come back here to choose the next step." if review_notes else ""), blank,
            ))
    else:
        if row.get("task"):
            _field(embed, "Agreed Task", _note("📝", row["task"], blank))
        if review_notes and stage == "requested" and row.get("assessment"):
            _field(embed, "Feedback", _note("💬", row["assessment"], blank))
        if review_notes and stage == "intern" and row.get("reason"):
            _field(embed, "More to discuss", _note("💬", row["reason"], blank))
    if row.get("release_at"):
        _field(embed, "Open to others", _timed(clock, f"<t:{row['release_at']}:R>"))
    return embed


def _own_embed(
    row: dict, member: discord.abc.User | None = None, blank: str | None = None, clock: str | None = None,
) -> discord.Embed:
    track = TRACKS[row["kind"]]
    embed = _embed(f"Your {track.label} internship", member=member)
    _progress_fields(embed, row, clock)
    if row.get("task"):
        last = embed.fields[-1]
        embed.set_field_at(len(embed.fields) - 1, name=last.name, value=f"{last.value}\n​", inline=False)
        _field(embed, "Agreed Task", _note("📝", row["task"], blank))
    elif not row["handler"]:
        _field(embed, "Next Step", _long("🤝", "Waiting for someone to help.", blank))
    return embed


async def _show(interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View | None = None):
    """Replace the private message the button sat on, or send a new private one."""
    message = interaction.message
    if interaction.type in (discord.InteractionType.component, discord.InteractionType.modal_submit) and \
            message is not None and message.flags.ephemeral:
        await interaction.edit_original_response(content=None, embed=embed, view=view, allowed_mentions=NO_MENTIONS)
    else:
        extra = {"view": view} if view is not None else {}
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS, **extra)


async def _show_line(interaction: discord.Interaction, text: str) -> None:
    message = interaction.message
    if interaction.type in (discord.InteractionType.component, discord.InteractionType.modal_submit) and \
            message is not None and message.flags.ephemeral:
        await interaction.edit_original_response(content=text, embed=None, view=None, allowed_mentions=NO_MENTIONS)
    else:
        await interaction.followup.send(content=text, ephemeral=True, allowed_mentions=NO_MENTIONS)
