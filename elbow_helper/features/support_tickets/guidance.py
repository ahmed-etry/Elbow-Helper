"""Leadership, CWL helper and internship follow-up for Support tickets.

Nothing is posted in an applicant's ticket. Ticket Tool's opening message starts a
saved record (see development.py); the people who can help work from private
lists opened with a button in Town Square (internships) or the Co Room (leadership).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

import discord

from elbow_helper.configuration.channels import (
    CO_ROOM_CHANNEL, LEADERSHIP_STRUCTURE_CHANNEL, SENATE_CHANNEL, SPECIALISATIONS_CHANNEL, SUPPORT_TICKET_CATEGORY,
    TOWN_SQUARE_CHANNEL,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import CO_APPLICANT_ROLE_ID, CO_LEADER_ROLE_ID, CORE, HELPER_CWL_BASE_ROLE_ID, LEAD
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.data.events import finish_on_cancel
from elbow_helper.features.cwl.config import CWL_HQ_CHANNEL_ID
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.interactions import deny, warn
from elbow_helper.infrastructure.discord.message_text import normalize_message

from .config import TICKET_TOOL_ID, TICKET_TYPES
from . import panels
from .development import (
    APPROVERS, AREAS, CWL, LEADERSHIP, MAINS, NOTE_LIMIT, TRACKS, can_accept_helper, can_decide, helpers,
)

LOGGER = logging.getLogger(__name__)

LIST_ID = "support:dev:list"
SCOPES = {TOWN_SQUARE_CHANNEL: "town", CO_ROOM_CHANNEL: "co", SENATE_CHANNEL: "senate"}
REVIEW_STAGES = frozenset(("proposal", "appointment"))
DONE_STAGES = frozenset(("accepted", "finished"))
CASE_KINDS = frozenset((LEADERSHIP, CWL))
PLAN_ACTIONS = frozenset(("propose", "request_appointment", "decide"))
BRAND = "Brown Elbow Clan Family"
NO_MENTIONS = discord.AllowedMentions.none()
DAY = 86400
ESCALATE_AFTER = 2 * DAY
ALERT_GAP = 5 * DAY
TICK_SECONDS = 300
MAX_OPTIONS = 25
MAX_IMPORT = 10
VISIBLE_LINE_CHARS = 30
MIN_LAST_LINE = 12

BUTTONS = {
    "claim": ("Follow up", discord.ButtonStyle.primary),
    "mentor": ("Help this intern", discord.ButtonStyle.primary),
    "start": ("Start internship", discord.ButtonStyle.success),
    "request": ("Request approval", discord.ButtonStyle.primary),
    "approve": ("Approve", discord.ButtonStyle.success),
    "review": ("Request review", discord.ButtonStyle.primary),
    "remind": ("Remind me", discord.ButtonStyle.secondary),
    "extend": ("Extend internship", discord.ButtonStyle.secondary),
    "handback": ("Ask someone else to take over", discord.ButtonStyle.secondary),
    "sendback": ("Discuss further", discord.ButtonStyle.secondary),
    "decline": ("Stop follow-up", discord.ButtonStyle.danger),
    "end": ("End internship", discord.ButtonStyle.danger),
}
# Internship button rows by stage. Only the actor's available actions are shown.
ROW_PLANS = {
    "open": (("link", "role", "claim"),),
    "claimed": (("link", "role", "start"), ("remind", "handback", "decline")),
    "intern": (("review", "mentor", "role", "approve", "request", "extend"), ("handback", "end")),
    "requested": (("role", "approve", "sendback"), ("end",)),
}
MODAL_ACTIONS = {
    "remind": ("Reminder", "Days from today until reminder"),
    "extend": ("Check-in", "Days from today until check-in"),
    "start": ("Start internship", "Days from today until first check-in"),
    "mentor": ("Help this intern", "Days from today until first check-in"),
    "request": ("Request approval", None),
    "sendback": ("Discuss further", "Days from today until next check-in"),
    "extend_candidate": ("Extend candidacy", "Days from today until next check-in"),
    "return_proposal": ("Discuss further", "Days from today until next check-in"),
}
NOTE_LABELS = {
    "start": "Agreed task",
    "mentor": "Agreed task",
    "request": "Why are they ready for the role?",
    "sendback": "What should they work on together?",
    "return_proposal": "What needs to change?",
}
CONFIRM_ACTIONS = frozenset(("approve", "end", "decline", "accept_helper"))
DONE = {
    "decline": "Follow-up stopped.", "end": "Internship ended.",
}


class Refuse(ValueError):
    """A safe, member-readable reason an action can't go ahead."""


@dataclass(frozen=True, slots=True)
class Facts:
    kind: str
    applicant: int


def facts_from_starter(message: discord.Message) -> Facts | None:
    """Kind and applicant, trusted only from Ticket Tool's own opening message."""
    if message.author.id != TICKET_TOOL_ID:
        return None
    text = normalize_message(message.content)
    users, roles = set(message.raw_mentions), set(message.raw_role_mentions)
    if len(users) != 1:
        return None
    kinds = []
    if TICKET_TYPES["join_leadership"]["trigger"] in text and CO_LEADER_ROLE_ID in roles:
        kinds.append(LEADERSHIP)
    if TICKET_TYPES[CWL]["trigger"] in text and CO_LEADER_ROLE_ID in roles:
        kinds.append(CWL)
    if TICKET_TYPES["intern"]["trigger"] in text:
        kinds += [key for key, track in TRACKS.items() if {track.full, track.main} <= roles]
    return Facts(kinds[0], next(iter(users))) if len(kinds) == 1 else None


def _ids(member: discord.Member) -> set[int]:
    return {role.id for role in member.roles}


def _label(kind: str) -> str:
    if kind == LEADERSHIP:
        return "Leadership application"
    if kind == CWL:
        return "CWL Helper application"
    return f"{TRACKS[kind].label} internship"


def _home(kind: str) -> int:
    return CO_ROOM_CHANNEL if kind in CASE_KINDS else TOWN_SQUARE_CHANNEL


def _needs_ticket(row: dict) -> bool:
    """Keep the initial proposal available if Core sends it back after the ticket closes."""
    return row["stage"] in ("open", "claimed") and not (row["kind"] == LEADERSHIP and row.get("clan"))


def _already_in_role(kind: str, member: discord.Member | None) -> bool:
    if member is None:
        return False
    return bool(_ids(member) & ({HELPER_CWL_BASE_ROLE_ID} if kind == CWL else LEAD | CORE))


def _candidacy_ended(row: dict, member: discord.Member) -> bool:
    return row["stage"] in ("candidate", "appointment") and CO_APPLICANT_ROLE_ID not in _ids(member)


def _can_post(channel: discord.TextChannel, member: discord.Member) -> bool:
    permissions = channel.permissions_for(member)
    return permissions.view_channel and permissions.read_message_history and permissions.send_messages


def _owner_can_write(channel: discord.TextChannel, owner: discord.Member | None) -> bool:
    """False once the applicant has left or the ticket was closed on them."""
    return owner is not None and channel.permissions_for(owner).send_messages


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


# What each person may do, from the record and their roles alone.

def _allowed(row: dict, actor: discord.Member, approvable: bool) -> set[str]:
    kind, stage, handler = row["kind"], row["stage"], row["handler"]
    ids = _ids(actor)
    if actor.id == row["applicant"]:
        return {"review"} if stage == "intern" and handler else set()
    helper, core, lead = bool(ids & helpers(kind)), bool(ids & CORE), bool(ids & APPROVERS)
    volunteer = bool(ids & APPROVERS)
    mine = handler == actor.id and (helper or (kind not in CASE_KINDS and volunteer))
    if kind in CASE_KINDS:
        if stage == "open" and helper:
            return {"claim"}
        if stage == "claimed":
            out = {"handback", "decline"} if mine or core else set()
            if mine:
                out.add("remind")
                if kind == LEADERSHIP:
                    out.add("propose")
                elif can_accept_helper(actor):
                    out.add("accept_helper")
            return out
        if stage == "candidate":
            if not handler:
                return {"take_candidate"} if helper else set()
            out = {"handback"} if mine or core else set()
            if mine:
                out.update(("extend_candidate", "request_appointment"))
            return out
        if stage in REVIEW_STAGES and can_decide(actor):
            return {"decide", "return_proposal"}
        return set()
    out: set[str] = set()
    if (helper or volunteer) and stage == "open":
        out.add("claim")
    if (helper or volunteer) and stage == "intern" and not handler:
        track = TRACKS[kind]
        if volunteer and not ids & {track.full, track.main}:
            out.add("claim")
        else:
            out.add("mentor")
    if stage == "claimed" and (mine or core):
        out |= {"handback", "decline"}
    if stage == "claimed" and mine:
        out.add("remind")
        out.add("start")
    if stage == "intern":
        if handler and (mine or core):
            out.add("handback")
        if mine:
            out.add("extend")
            if not row.get("task"):
                out.add("mentor")
        if mine and not approvable:
            out.add("request")
        if (mine or core) and approvable:
            out.add("approve")
    if stage == "requested" and lead:
        out.add("sendback")
        if approvable:
            out.add("approve")
    if stage in ("intern", "requested") and (mine or core):
        out.add("end")
    return out


def _visible(row: dict, actor: discord.Member, scope: str) -> bool:
    """Whether the row belongs in this person's list for the room they pressed the button in."""
    kind, stage = row["kind"], row["stage"]
    ids = _ids(actor)
    if stage in DONE_STAGES:
        return False
    if stage in REVIEW_STAGES:
        if scope == "senate":
            return can_decide(actor)
        return scope == "co" and row["handler"] == actor.id and bool(ids & helpers(kind))
    if scope == "senate":
        return False
    if kind in CASE_KINDS:
        if scope != "co" or not ids & helpers(kind):
            return False
        return stage != "candidate" or not row["handler"] or row["handler"] == actor.id or can_decide(actor)
    volunteer = bool(ids & APPROVERS)
    specialist = bool(ids & {TRACKS[kind].full, TRACKS[kind].main})
    unassigned = stage == "open" or (stage == "intern" and not row["handler"])
    if scope in ("town", "co") and row["handler"] == actor.id and ids & (helpers(kind) | APPROVERS):
        return True
    if scope == "town":
        return bool(ids & helpers(kind)) or (volunteer and unassigned)
    if not ids & APPROVERS:
        return False
    if stage == "requested":
        return True
    return row["reminded"] == 2 and unassigned and (specialist or volunteer)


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
        if stage == "open":
            topic = "joining leadership" if kind == LEADERSHIP else "helping with CWL"
            return CO_ROOM_CHANNEL, f"{prefix}Someone’s interested in {topic}. {ask}", (), "Applications"
        if stage == "candidate" and not row["handler"]:
            return CO_ROOM_CHANNEL, f"{prefix}A leadership candidate needs someone to follow up.", (), "Applications"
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
        return panels.case_lines(row)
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
    if interaction.type is discord.InteractionType.component and message is not None and message.flags.ephemeral:
        await interaction.edit_original_response(content=None, embed=embed, view=view, allowed_mentions=NO_MENTIONS)
    else:
        extra = {"view": view} if view is not None else {}
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS, **extra)


def _application_dm_view(row: dict, member_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(OpenApplicationButton(row["key"], member_id))
    return view


async def _show_line(interaction: discord.Interaction, text: str) -> None:
    message = interaction.message
    if interaction.type is discord.InteractionType.component and message is not None and message.flags.ephemeral:
        await interaction.edit_original_response(content=text, embed=None, view=None, allowed_mentions=NO_MENTIONS)
    else:
        await interaction.followup.send(content=text, ephemeral=True, allowed_mentions=NO_MENTIONS)


# Views

class ListView(discord.ui.View):
    """The persistent button on notices and intros; the list it opens is private."""

    def __init__(self, cog, label: str = "Internships"):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(self._button(label))

    def _button(self, label: str) -> discord.ui.Button:
        button = discord.ui.Button(label=label, style=discord.ButtonStyle.primary, custom_id=LIST_ID, row=0)
        button.callback = self._pressed
        return button

    async def _pressed(self, interaction: discord.Interaction):
        await self.cog.dev_list(interaction)


class IntroView(ListView):
    def __init__(self, cog):
        super().__init__(cog)
        self.add_item(discord.ui.Button(label="Roles", url=_link_url(SPECIALISATIONS_CHANNEL), row=0))
        self.add_item(discord.ui.Button(label="Structure", url=_link_url(LEADERSHIP_STRUCTURE_CHANNEL), row=0))


class ActionButton(discord.ui.Button):
    def __init__(self, cog, key: str, rev: int, action: str, label: str | None = None):
        text, style = BUTTONS[action]
        super().__init__(label=label or text, style=style)
        self.cog, self.key, self.rev, self.action = cog, key, rev, action

    async def callback(self, interaction: discord.Interaction):
        await self.cog.dev_click(interaction, self.key, self.rev, self.action)


class OpenApplicationButton(discord.ui.DynamicItem[discord.ui.Button],
                            template=r"support:application:(?P<key>(?:[0-9]{15,20}|existing:[0-9]{15,20}:[a-z_]+)):(?P<member>[0-9]{15,20})"):
    def __init__(self, key: str, member_id: int):
        self.key, self.member_id = key, member_id
        super().__init__(discord.ui.Button(label="Open application", style=discord.ButtonStyle.primary,
                                           custom_id=f"support:application:{key}:{member_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["key"], int(match["member"]))

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.member_id or interaction.guild is not None:
            await interaction.response.defer(ephemeral=True)
            return
        cog = interaction.client.get_cog("SupportActions")
        if cog is None:
            await warn(interaction, "That isn't available here.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await cog.dev_open_dm(interaction, self.key, self.member_id)


class ApplicationNoticeButton(discord.ui.DynamicItem[discord.ui.Button],
                              template=r"support:app-notice:(?P<member>[0-9]{15,20})"):
    def __init__(self, member_id: int):
        self.member_id = member_id
        super().__init__(discord.ui.Button(
            label="Open application", style=discord.ButtonStyle.primary,
            custom_id=f"support:app-notice:{member_id}",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(int(match["member"]))

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.member_id:
            await interaction.response.defer(ephemeral=True)
            return
        cog = interaction.client.get_cog("SupportActions")
        if cog is None:
            await warn(interaction, "That isn't available here.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if interaction.message is None:
            await warn(interaction, "That isn't available any more. Open the list again.")
            return
        await cog.dev_open_notice(interaction, interaction.message.id, self.member_id)


def _application_notice_view(member_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(ApplicationNoticeButton(member_id))
    return view


def _role_button(kind: str) -> discord.ui.Button:
    return discord.ui.Button(
        label="Role details", url=_link_url(SPECIALISATIONS_CHANNEL, TRACKS[kind].role_post),
    )


def _add_import(view: discord.ui.View, cog) -> None:
    button = discord.ui.Button(label="Import tickets", style=discord.ButtonStyle.secondary, row=4)

    async def pressed(interaction: discord.Interaction):
        if not (isinstance(interaction.user, discord.Member) and _ids(interaction.user) & CORE):
            await deny(interaction, action="use this")
            return
        await interaction.response.send_modal(ImportModal(cog))

    button.callback = pressed
    view.add_item(button)


class DetailView(discord.ui.View):
    def __init__(self, cog, row: dict, actions, links, *, own: bool = False):
        super().__init__(timeout=900)
        items: dict[str, discord.ui.Button] = {}
        if links:
            items["link"] = discord.ui.Button(label=links[0][0], url=links[0][1])
        if row["kind"] in TRACKS and (own or row["stage"] in ("open", "claimed") or "mentor" in actions):
            items["role"] = _role_button(row["kind"])
        for action in actions:
            label = None
            if action == "approve":
                label = f"Approve {TRACKS[row['kind']].label}"
            elif action == "extend" and row["due"] > time.time():
                label = "Change check-in"
            items[action] = ActionButton(cog, row["key"], row["rev"], action, label)
        plan = ROW_PLANS.get(row["stage"], ())
        rows = [[name for name in line if name in items] for line in plan]
        rows.append([name for name in items if not any(name in line for line in plan)])
        for number, line in enumerate(line for line in rows if line):
            for name in line:
                items[name].row = number
                self.add_item(items[name])


class FindMentorView(discord.ui.View):
    def __init__(self, cog, kind: str):
        super().__init__(timeout=900)
        button = discord.ui.Button(label="Ask for help", style=discord.ButtonStyle.primary)

        async def pressed(interaction: discord.Interaction):
            await cog.dev_find_mentor(interaction, kind)
        button.callback = pressed
        self.add_item(button)
        self.add_item(_role_button(kind))


class ChooseView(discord.ui.View):
    def __init__(self, cog, options: list[discord.SelectOption], core: bool, *, own: bool = False):
        super().__init__(timeout=900)
        self.cog = cog
        if options:
            prompt = "Choose an internship" if own else "Choose an application"
            self.select = discord.ui.Select(placeholder=prompt, options=options)
            self.select.callback = self._picked
            self.add_item(self.select)
        if core:
            _add_import(self, cog)

    async def _picked(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.cog.dev_open(interaction, self.select.values[0])

class ConfirmView(discord.ui.View):
    def __init__(self, user_id: int, run):
        super().__init__(timeout=600)
        self.user_id, self.run = user_id, run

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.user_id:
            await deny(interaction, action="use this")
            return
        self.stop()
        await interaction.response.defer(ephemeral=True)
        await self.run(interaction)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled.", embed=None, view=None)


class FollowUpModal(discord.ui.Modal):
    def __init__(self, cog, key: str, rev: int, action: str, task: str = ""):
        title, label = MODAL_ACTIONS[action]
        super().__init__(title=title, timeout=900)
        self.note = self.days = None
        if action in NOTE_LABELS:
            self.note = discord.ui.TextInput(
                label=NOTE_LABELS[action], style=discord.TextStyle.paragraph,
                default=task or None, min_length=1, max_length=NOTE_LIMIT,
            )
            self.add_item(self.note)
        if label:
            self.days = discord.ui.TextInput(label=label, placeholder="7", min_length=1, max_length=3)
            self.add_item(self.days)
        self.cog, self.key, self.rev, self.action = cog, key, rev, action

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        note = self.note.value.strip() if self.note is not None else ""
        if self.note is not None and not note:
            await warn(interaction, "Please fill in the text box.")
            return
        days = 0
        if self.days is not None:
            text = self.days.value.strip()
            if not (text.isascii() and text.isdigit() and 1 <= int(text) <= 365):
                await warn(interaction, "Enter a whole number of days, 1 to 365.")
                return
            days = int(text)
        await self.cog.dev_after_days(interaction, self.key, self.rev, self.action, days, note)


class ImportModal(discord.ui.Modal, title="Import tickets"):
    ids = discord.ui.TextInput(label="Ticket channel IDs", style=discord.TextStyle.paragraph, max_length=600)

    def __init__(self, cog):
        super().__init__(timeout=900)
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        await self.cog.dev_import_ask(interaction, self.ids.value)


class GuidanceMixin:
    # Recording tickets

    async def start_ticket_guidance(self, starter: discord.Message) -> None:
        """Save a record for a new ticket opened by Ticket Tool."""
        facts, channel = facts_from_starter(starter), starter.channel
        if facts is None or channel.guild.id != GUILD_ID:
            return
        try:
            async with self._dev_lock:
                await self._create(channel, facts)
        except discord.HTTPException:
            LOGGER.warning("Could not record a new ticket in #%s", channel.name, exc_info=True)

    async def _create(self, channel: discord.TextChannel, facts: Facts) -> dict | None:
        for existing in await self.development.list():
            if existing["key"] == str(channel.id) or (
                existing["stage"] not in DONE_STAGES and Facts(existing["kind"], existing["applicant"]) == facts
            ):
                return None
        stage = "open"
        if facts.kind in CASE_KINDS:
            try:
                member = await channel.guild.fetch_member(facts.applicant)
            except discord.NotFound:
                return None
            if _already_in_role(facts.kind, member) or not _owner_can_write(channel, member):
                return None
            if facts.kind == LEADERSHIP and CO_APPLICANT_ROLE_ID in _ids(member):
                stage = "candidate"
        now = int(time.time())
        row = {
            "key": str(channel.id), "channel": channel.id, "applicant": facts.applicant, "kind": facts.kind,
            "stage": stage, "handler": 0, "due": now + ESCALATE_AFTER, "created": now,
            "notice": 0, "reminded": 0, "rev": 0,
        }
        await self.development.save(row)
        return await self._sync_notice(row)

    async def _row(self, key: str) -> dict | None:
        return next((row for row in await self.development.list() if row["key"] == key), None)

    async def _commit(self, row: dict, repost: bool = False, **changes) -> dict:
        new = {**row, **changes, "rev": row["rev"] + 1}
        await self.development.save(new, expected_rev=row["rev"])
        return await self._sync_notice(new, repost)

    async def _close(self, row: dict) -> None:
        await self.development.drop(row["key"])
        if row["notice"]:
            await self._delete_notice(row["notice"])

    # Public invitations: at most one per record, removed as soon as the record moves on.

    async def _delete_notice(self, message_id: int) -> None:
        for room in SCOPES:
            channel = self.bot.get_channel(room)
            if channel is None:
                continue
            try:
                await channel.get_partial_message(message_id).delete()
                return
            except discord.NotFound:
                continue
            except discord.HTTPException:
                LOGGER.warning("Could not remove a notice in %s", room, exc_info=True)

    def _day7_targets(self, guild: discord.Guild, row: dict) -> list[int]:
        """Reach eligible Co-Leaders or Core, checking ticket access only for an open application."""
        room = guild.get_channel(CO_ROOM_CHANNEL)

        def eligible(role_ids):
            found = {
                member.id for role_id in role_ids if (role := guild.get_role(role_id)) is not None
                for member in role.members
                if not member.bot and member.id != row["applicant"] and _ids(member) & helpers(row["kind"])
                and room is not None and room.permissions_for(member).view_channel
                and self._seen(guild, member, row, "co")
            }
            return sorted(found)
        return eligible((CO_LEADER_ROLE_ID,)) or eligible(CORE)

    async def _sync_notice(self, row: dict, repost: bool = False) -> dict:
        spec = _notice(row)
        changed = False
        sent = None
        if row["notice"] and (spec is None or repost):
            await self._delete_notice(row["notice"])
            row, changed = {**row, "notice": 0}, True
        if spec is not None and not row["notice"]:
            room, text, roles, label = spec
            channel = self.bot.get_channel(room)
            if isinstance(channel, discord.TextChannel) and channel.guild.me and _can_post(channel, channel.guild.me):
                users = self._day7_targets(channel.guild, row) if (
                    row["kind"] in CASE_KINDS and room == CO_ROOM_CHANNEL
                    and row["stage"] in ("open", "intern", "candidate") and row["reminded"]
                ) else []
                mentions = " ".join([*(f"<@&{role}>" for role in roles), *(f"<@{user}>" for user in users)])
                allowed = discord.AllowedMentions(
                    roles=[discord.Object(id=role) for role in roles],
                    users=[discord.Object(id=user) for user in users],
                )
                try:
                    sent = await channel.send(
                        f"{mentions} {text}".strip(), view=ListView(self, label), allowed_mentions=allowed,
                    )
                    row, changed = {**row, "notice": sent.id}, True
                except discord.HTTPException:
                    LOGGER.warning("Could not post a notice in %s", room, exc_info=True)
        if changed:
            try:
                await self.development.save(row, expected_rev=row["rev"])
            except ValueError:
                if sent is not None:
                    await self._delete_notice(sent.id)
                raise
        return row

    async def _ensure_intro(
        self, room: int, embed: discord.Embed, view: discord.ui.View, old_titles: tuple[str, ...] = (),
    ) -> None:
        channel = self.bot.get_channel(room)
        me = channel.guild.me if isinstance(channel, discord.TextChannel) else None
        if me is None or not _can_post(channel, me):
            return

        titles = {embed.title, *old_titles}

        def ours(message):
            return message.author.id == me.id and any(
                old.title in titles and old.author.name == BRAND for old in message.embeds
            )

        def shape(item):
            return item.title, item.description, [(field.name, field.value) for field in item.fields]
        found, pinned = None, False
        async for message in channel.pins(limit=50):
            if ours(message):
                found, pinned = message, True
                break
        if found is None:
            async for message in channel.history(limit=50):
                if ours(message):
                    found = message
                    break
        if found is None:
            found = await channel.send(embed=embed, view=view, allowed_mentions=NO_MENTIONS)
        elif shape(found.embeds[0]) != shape(embed):
            await found.edit(embed=embed, view=view)
        if not pinned:
            try:
                await found.pin()
            except discord.HTTPException:
                LOGGER.warning("Could not pin the intro in %s", room, exc_info=True)

    # Background loop

    async def dev_run(self) -> None:
        await self.bot.wait_until_ready()
        try:
            blank, clock = await self._icons()
        except discord.HTTPException:
            LOGGER.warning("Could not read the intro emojis", exc_info=True)
            blank, clock = None, None
        town = _embed("Town Square", "Share ideas and ask questions here.")
        _field(town, "Internships", _long(
            "🎓", "Already an Intern or Senior? Press **Internships** to check your progress or help with your specialisation.", blank,
        ))
        _field(town, "Roles", "💼 See what each specialisation does.")
        _field(town, "Structure", "🧬 See how leadership is organised.")
        reviews = _embed("Applications & Reviews", "Press **Applications** to see who needs help.")
        intro = _long("💬", "Talk to applicants about what they’d like to take on.", blank)
        _field(reviews, "Leadership", f"{intro}\n​")
        _field(reviews, "CWL Helpers", "🏅 Talk to applicants and help them get started.")
        _field(reviews, "Internship Reviews", "🎓 Approval requests for interns.")
        waiting = "Internship applications appear here after a week unclaimed."
        _field(reviews, "Still Waiting", _long(clock, waiting, blank) if clock else "\n".join(_wrap(waiting)))
        senate = _embed("Leadership Reviews", "Press **Reviews** to see who’s waiting for a decision.", crest=False)
        _field(senate, "Candidacy", _long("📋", "Check the responsibilities, roles and first check-in.", blank))
        _field(senate, "Appointment", _long("🔑", "Read the assessment and check the roles before confirming.", blank))
        for room, embed, view, old_titles in (
            (TOWN_SQUARE_CHANNEL, town, IntroView(self), ("Internships",)),
            (CO_ROOM_CHANNEL, reviews, ListView(self, "Applications"), ("Leadership Applications", "Co Room")),
            (SENATE_CHANNEL, senate, ListView(self, "Reviews"), ()),
        ):
            try:
                await self._ensure_intro(room, embed, view, old_titles)
            except discord.HTTPException:
                LOGGER.warning("Could not set up the intro message in %s", room, exc_info=True)
        while True:
            try:
                rows = await self.development.list()
            except Exception:
                LOGGER.warning("Could not load follow-ups", exc_info=True)
                rows = []
            for row in rows:
                try:
                    async with self._dev_lock:
                        current = await self._row(row["key"])
                        if current is not None:
                            await self._tick(current, int(time.time()))
                except Exception:
                    LOGGER.warning("Follow-up check failed for %s", row["key"], exc_info=True)
            await asyncio.sleep(TICK_SECONDS)

    async def _member(self, guild: discord.Guild, user_id: int) -> discord.Member | None:
        member = guild.get_member(user_id)
        if member is not None:
            return member
        try:
            return await guild.fetch_member(user_id)
        except discord.NotFound:
            return None

    async def _handler_lost(self, guild: discord.Guild, row: dict) -> bool:
        """The handler left, lost the role, or can no longer read the ticket they were following."""
        handler = await self._member(guild, row["handler"])
        if handler is None or not _ids(handler) & (helpers(row["kind"]) | APPROVERS):
            return True
        return _needs_ticket(row) and self._open_ticket(guild, row, handler) is None

    async def _hand_back(self, row: dict, now: int) -> dict:
        """Relist the work, keeping an intern's role and agreed task for the next mentor."""
        if row["kind"] in CASE_KINDS:
            stage = "open" if row["stage"] == "claimed" else row["stage"]
            return await self._commit(
                row, True, stage=stage, handler=0, due=now + ESCALATE_AFTER, release_at=0, reminded=0,
            )
        stage = "open" if row["stage"] == "claimed" else "intern"
        return await self._commit(
            row, True, stage=stage, handler=0, due=now + ESCALATE_AFTER, release_at=0,
            reminded=0, assessment="", reason="",
        )

    async def _overdue(self, row: dict, now: int) -> None:
        # Preserve the date the mentor chose. Start the grace period when a reminder is delivered.
        release = row.get("release_at", 0)
        if release and now >= release:
            await self._hand_back(row, now)
            return
        if release and (row["reminded"] == 2 or now < release - DAY):
            return
        kind = row["kind"]
        if row["stage"] == "claimed":
            action = "If you're still talking, press **Remind me** to set a new date."
            outcome = "I'll put the application back up for someone else"
        elif row["stage"] == "candidate":
            action = "If they need more time, press **Extend candidacy**."
            outcome = "I'll ask someone else to follow up"
        else:
            action = "If you need more time, press **Extend internship**."
            outcome = "I’ll ask someone else to help"
        deadline = release or now + ALERT_GAP
        sent = await self._dm(
            row["handler"],
            f"Please check in with <@{row['applicant']}> about their {_label(kind)}. "
            f"{action} Without an update, {outcome} <t:{deadline}:R>.", row,
        )
        used_room_notice = False
        if not sent:
            row = await self._post_handler_reminder(
                row, deadline, 2 if release else 1,
            )
            if row is None:
                return
            used_room_notice = True
        # Start the hand-back window only after the handler has received a usable reminder.
        if not used_room_notice:
            await self._commit(row, release_at=deadline, reminded=2 if release else 1)

    async def _post_handler_reminder(self, row: dict, deadline: int, reminded: int) -> dict | None:
        """Post a private-to-the-handler entry point when their DM is closed."""
        guild = self.bot.get_guild(GUILD_ID)
        channel = self.bot.get_channel(_home(row["kind"]))
        if (
            guild is None or not isinstance(channel, discord.TextChannel) or channel.guild.me is None
            or not _can_post(channel, channel.guild.me) or _notice(row) is not None
        ):
            return None
        handler = guild.get_member(row["handler"])
        if handler is None:
            try:
                handler = await guild.fetch_member(row["handler"])
            except discord.NotFound:
                return None
        if not self._dm_application_visible(guild, handler, row):
            return None
        old_notice = row["notice"]
        try:
            message = await channel.send(
                f"<@{row['handler']}>, you have a check-in due. Press **Open application** to follow up.",
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=[discord.Object(id=row["handler"])], roles=False, replied_user=False,
                ),
                view=_application_notice_view(row["handler"]),
            )
            updated = {
                **row, "notice": message.id, "release_at": deadline, "reminded": reminded,
                "rev": row["rev"] + 1,
            }
            await self.development.save(updated, expected_rev=row["rev"])
        except (discord.HTTPException, ValueError):
            if "message" in locals():
                await self._delete_notice(message.id)
            LOGGER.info("Could not post a handler reminder in %s", channel.id, exc_info=True)
            return None
        if old_notice:
            await self._delete_notice(old_notice)
        return updated

    async def _tick(self, row: dict, now: int) -> None:
        guild = self.bot.get_guild(GUILD_ID)
        if guild is None:
            return
        stage = row["stage"]
        if stage == "accepted":
            member = await self._member(guild, row["applicant"])
            if _already_in_role(CWL, member):
                await finish_on_cancel(self._notify_helper(row))
            else:
                await self._commit(row, stage="finished")
            return
        if stage in DONE_STAGES:
            if row["notice"]:
                await self._sync_notice(row)
            return
        ticket_required = _needs_ticket(row)
        channel = guild.get_channel(row["channel"]) if ticket_required else None
        if ticket_required and (
            not isinstance(channel, discord.TextChannel) or channel.category_id != SUPPORT_TICKET_CATEGORY
        ):
            await self._close(row)
            return
        member = await self._member(guild, row["applicant"])
        if member is None:
            await self._close(row)
            return
        if ticket_required and not _owner_can_write(channel, member):
            await self._close(row)
            return
        if row["kind"] in CASE_KINDS and (_already_in_role(row["kind"], member) or _candidacy_ended(row, member)):
            await self._commit(row, stage="finished", due=0, release_at=0, reminded=0)
            return
        if stage in ("claimed", "intern", "candidate") and row["handler"]:
            if await self._handler_lost(guild, row):
                await self._hand_back(row, now)
            elif not row["due"]:
                await self._commit(row, due=now + ESCALATE_AFTER, reminded=0, release_at=0)
            elif row["due"] <= now:
                await self._overdue(row, now)
            return
        if stage in REVIEW_STAGES and row["handler"] and await self._handler_lost(guild, row):
            row = await self._commit(row, handler=0)
        # Unclaimed applications, mentor searches and pending approvals each get two nudges.
        if row["reminded"] < 2:
            if not row["due"]:
                await self._commit(row, due=now + ESCALATE_AFTER)
                return
            if row["due"] <= now:
                await self._commit(
                    row, True, reminded=row["reminded"] + 1,
                    due=now + ALERT_GAP if row["reminded"] == 0 else 0,
                )
                return
        if not row["notice"]:
            await self._sync_notice(row)

    async def _dm(self, user_id: int, text: str, application: dict | None = None) -> bool:
        user = self.bot.get_user(user_id)
        try:
            user = user or await self.bot.fetch_user(user_id)
            await user.send(text, allowed_mentions=NO_MENTIONS,
                            view=_application_dm_view(application, user_id) if application else None)
            return True
        except discord.HTTPException:
            LOGGER.info("Could not message %s", user_id)
            return False

    async def dev_channel_gone(self, channel_id: int) -> None:
        async with self._dev_lock:
            row = await self._row(str(channel_id))
            if row is not None and _needs_ticket(row):
                await self._close(row)

    async def dev_member_gone(self, member_id: int) -> None:
        async with self._dev_lock:
            for row in await self.development.list():
                if row["applicant"] == member_id:
                    await self._close(row)
                elif row["handler"] == member_id:
                    await self._hand_back(row, int(time.time()))

    # The private list

    def _actor(self, interaction: discord.Interaction):
        guild, user = interaction.guild, interaction.user
        if guild is None:
            guild = interaction.client.get_guild(GUILD_ID)
            if guild is not None:
                user = guild.get_member(interaction.user.id) or user
        if guild is None or guild.id != GUILD_ID or guild.me is None or not (
            isinstance(user, discord.Member) or interaction.guild is None and isinstance(user, discord.User)
        ):
            raise Refuse("This isn't available here.")
        return guild, user

    async def dev_open_dm(self, interaction: discord.Interaction, key: str, recipient_id: int) -> None:
        try:
            guild = self.bot.get_guild(GUILD_ID)
            if guild is None or interaction.guild is not None or interaction.user.id != recipient_id:
                raise Refuse("That isn't available any more. Open the list again.")
            actor = guild.get_member(recipient_id)
            if actor is None:
                actor = await guild.fetch_member(recipient_id)
            row = await self._row(key)
            if row is None:
                raise Refuse("That isn't available any more. Open the list again.")
            if not self._dm_application_visible(guild, actor, row):
                raise Refuse("That isn't available any more. Open the list again.")
            await self._show_detail(interaction, guild, actor, row)
        except Refuse as error:
            await warn(interaction, str(error))
        except discord.NotFound:
            await warn(interaction, "That isn't available any more. Open the list again.")
        except discord.HTTPException:
            LOGGER.warning("Could not open a follow-up from DM", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def dev_open_notice(self, interaction: discord.Interaction, notice_id: int, recipient_id: int) -> None:
        try:
            guild = self.bot.get_guild(GUILD_ID)
            if (
                guild is None or interaction.guild is None or interaction.guild.id != GUILD_ID
                or interaction.user.id != recipient_id or interaction.message is None
                or interaction.message.id != notice_id
            ):
                raise Refuse("That isn't available any more. Open the list again.")
            actor = guild.get_member(recipient_id)
            if actor is None:
                actor = await guild.fetch_member(recipient_id)
            row = next((item for item in await self.development.list() if item["notice"] == notice_id), None)
            if (
                row is None or row["handler"] != recipient_id
                or interaction.channel_id != _home(row["kind"])
                or not self._dm_application_visible(guild, actor, row)
            ):
                raise Refuse("That isn't available any more. Open the list again.")
            await self._show_detail(interaction, guild, actor, row)
        except Refuse as error:
            await warn(interaction, str(error))
        except discord.NotFound:
            await warn(interaction, "That isn't available any more. Open the list again.")
        except discord.HTTPException:
            LOGGER.warning("Could not open a follow-up from room notice", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    def _ticket(self, guild: discord.Guild, channel_id: int, actor: discord.Member):
        """A support ticket channel if the person and the bot can both use it."""
        channel = guild.get_channel(channel_id)
        if (
            not isinstance(channel, discord.TextChannel) or channel.category_id != SUPPORT_TICKET_CATEGORY
            or not _can_post(channel, actor) or not _can_post(channel, guild.me)
        ):
            return None
        return channel

    def _seen(self, guild, actor, row, scope) -> bool:
        if actor.id == row["applicant"]:
            return scope == "town" and row["kind"] in TRACKS and row["stage"] in ("intern", "requested")
        if not _visible(row, actor, scope):
            return False
        return not _needs_ticket(row) or self._open_ticket(guild, row, actor) is not None

    def _dm_application_visible(self, guild, actor, row) -> bool:
        if (
            row["handler"] != actor.id or row["stage"] not in ("claimed", "candidate", "intern")
            or not _ids(actor) & (helpers(row["kind"]) | APPROVERS)
        ):
            return False
        room = guild.get_channel(_home(row["kind"]))
        if not isinstance(room, discord.TextChannel):
            return False
        permissions = room.permissions_for(actor)
        if not permissions.view_channel or not permissions.read_message_history:
            return False
        scope = "co" if row["kind"] in CASE_KINDS else "town"
        return self._seen(guild, actor, row, scope)

    def _open_ticket(self, guild: discord.Guild, row: dict, actor: discord.Member, applicant=None):
        """The ticket if the person and the bot can use it and it is still open to the applicant."""
        applicant = applicant or guild.get_member(row["applicant"])
        channel = guild.get_channel(row["channel"])
        if (
            not isinstance(channel, discord.TextChannel) or channel.category_id != SUPPORT_TICKET_CATEGORY
            or not _can_post(channel, actor) or guild.me is None or not _can_post(channel, guild.me)
            or not _owner_can_write(channel, applicant)
        ):
            return None
        return channel

    def _can(self, guild: discord.Guild, row: dict, actor: discord.Member) -> set[str]:
        """What this person may do with the record right now, asking development whether they can approve."""
        member = guild.get_member(row["applicant"])
        approvable = (
            member is not None and row["kind"] in TRACKS
            and self.development.can_approve(actor, member, row["kind"])
        )
        return _allowed(row, actor, approvable)

    async def dev_list(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            guild, actor = self._actor(interaction)
            scope = SCOPES.get(interaction.channel_id)
            if scope is None:
                raise Refuse("This isn't available here.")
            if scope == "senate" and not can_decide(actor):
                raise Refuse("Only Core can review these applications.")
            rows = await self.development.list()
        except Refuse as error:
            await warn(interaction, str(error))
            return
        own, shown = [], []
        for row in rows:
            if self._seen(guild, actor, row, scope):
                (own if row["applicant"] == actor.id else shown).append(row)
        shown.sort(key=lambda row: row["created"])
        ids = _ids(actor)
        core = scope != "senate" and bool(ids & CORE)
        title = {"co": "Applications", "town": "Internships", "senate": "Reviews"}[scope]
        if scope == "town":
            # A role with no ticket is a private choice, never a record until the intern asks for help.
            recorded = {row["kind"] for row in rows if row["applicant"] == actor.id}
            own.extend(
                {"key": f"role:{kind}", "kind": kind, "stage": "legacy"}
                for kind, track in TRACKS.items() if track.intern in ids and kind not in recorded
            )
        if not own and not shown:
            empty = "No applications waiting for review." if scope == "senate" else "No applications right now."
            if scope == "town" and not core:
                areas = [track.label for track in TRACKS.values() if ids & {track.full, track.main}]
                if areas:
                    empty = f"No applications for your specialisations right now ({', '.join(areas)})."
            if core:
                await _show(interaction, _embed("Applications", empty, crest=False), ChooseView(self, [], True))
            else:
                await interaction.followup.send(empty, ephemeral=True)
            return
        if own:
            await self._choices(interaction, guild, own, "Your Internships", core and not shown, own=True)
        if shown:
            await self._choices(interaction, guild, shown, title, core)

    async def _choices(self, interaction, guild, rows, title, core, *, own=False):
        if len(rows) == 1:
            await self.dev_open(interaction, rows[0]["key"], include_import=core)
            return
        blank, _ = await self._icons()
        indent = f"\n{blank} " if blank else "\n"
        for start in range(0, len(rows), MAX_OPTIONS):
            options = []
            prompt = "Choose an internship to see your progress." if own else "Choose an application to see the next step."
            card = _embed(title, prompt, member=interaction.user if own else None)
            chunk = rows[start:start + MAX_OPTIONS]
            for row in chunk:
                kind = row["kind"]
                role = {LEADERSHIP: "Leadership", CWL: "CWL Helper"}.get(kind) or TRACKS[kind].label
                if own:
                    label = role
                    status = ["Ask for help"] if row["stage"] == "legacy" else _state_lines(row)
                    value = "🎓 " + indent.join(status)
                else:
                    member = guild.get_member(row["applicant"])
                    name = member.display_name if member else f"Member {row['applicant']}"
                    label = f"{name} · {role}"
                    value = indent.join([f"👤 <@{row['applicant']}>", *_state_lines(row)])
                _field(card, role, value)
                options.append(discord.SelectOption(label=label[:100], value=row["key"]))
            await _show(interaction, card, ChooseView(self, options, core and start == 0, own=own))

    async def dev_find_mentor(self, interaction: discord.Interaction, kind: str) -> None:
        """Record an existing intern's own internship so a mentor can take it. Only the intern's own press does this."""
        await interaction.response.defer(ephemeral=True)
        try:
            guild, actor = self._actor(interaction)
            if interaction.channel_id != TOWN_SQUARE_CHANNEL or kind not in TRACKS:
                raise Refuse("This isn't available here.")
            live = await guild.fetch_member(actor.id)
            async with self._dev_lock:
                rows = await self.development.list()
                if TRACKS[kind].intern not in _ids(live):
                    raise Refuse(f"You don't have the {TRACKS[kind].label} intern role.")
                if any(row["applicant"] == actor.id and row["kind"] == kind for row in rows):
                    raise Refuse("You're already on the list.")
                now = int(time.time())
                row = {
                    "key": f"existing:{actor.id}:{kind}", "channel": 0, "applicant": actor.id, "kind": kind,
                    "stage": "intern", "handler": 0, "due": now + ESCALATE_AFTER, "created": now,
                    "notice": 0, "reminded": 0, "rev": 0,
                }
                await self.development.save(row)
                row = await self._sync_notice(row)
            await self._show_detail(interaction, guild, actor, row)
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not record an internship", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def dev_open(self, interaction: discord.Interaction, key: str, *, include_import=False) -> None:
        if interaction.guild is None:
            await self.dev_open_dm(interaction, key, interaction.user.id)
            return
        try:
            guild, actor = self._actor(interaction)
            scope = SCOPES.get(interaction.channel_id)
            if key.startswith("role:"):
                kind = key.removeprefix("role:")
                if scope != "town" or kind not in TRACKS or TRACKS[kind].intern not in _ids(actor):
                    raise Refuse("That internship isn't available any more.")
                rows = await self.development.list()
                if any(row["applicant"] == actor.id and row["kind"] == kind for row in rows):
                    raise Refuse("This internship has changed. Press **Internships** again.")
                card = _embed(f"Your {TRACKS[kind].label} internship", member=actor)
                _field(card, "Already working with someone?", "🤝 Keep working together.\n​")
                blank, _ = await self._icons()
                _field(card, "Need help?", _long("🎓", "Press **Ask for help** to find someone to work with.", blank))
                view = FindMentorView(self, kind)
                if include_import and _ids(actor) & CORE:
                    _add_import(view, self)
                await _show(interaction, card, view)
                return
            row = await self._row(key)
            if row is None or scope is None or not self._seen(guild, actor, row, scope):
                raise Refuse("That isn't available any more. Open the list again.")
            await self._show_detail(interaction, guild, actor, row, include_import=include_import)
        except discord.HTTPException:
            LOGGER.warning("Could not open a follow-up", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")
        except Refuse as error:
            await warn(interaction, str(error))

    async def _show_detail(self, interaction, guild, actor, row, *, include_import=False) -> None:
        own = actor.id == row["applicant"]
        actions = self._can(guild, row, actor)
        blank, clock = await self._icons()
        member = guild.get_member(row["applicant"])
        if row["kind"] in CASE_KINDS:
            channel = self._ticket(guild, row["channel"], actor)
            ticket_url = channel.jump_url if channel is not None else None
            if row["stage"] in REVIEW_STAGES and interaction.channel_id != SENATE_CHANNEL:
                actions -= {"decide", "return_proposal"}
            view = panels.CaseView(self, row, actions, ticket_url)
            if include_import and _ids(actor) & CORE:
                _add_import(view, self)
            private = not own and (row["handler"] == actor.id or can_decide(actor))
            await _show(interaction, panels.case_embed(row, member, blank, clock, private=private), view)
            return
        links = []
        if row["stage"] in ("open", "claimed"):
            channel = self._open_ticket(guild, row, actor)
            if channel is not None:
                async for first in channel.history(limit=1, oldest_first=True):
                    links.append(("Ticket", first.jump_url))
        view = DetailView(self, row, actions, links, own=own)
        if include_import and _ids(actor) & CORE:
            _add_import(view, self)
        if own:
            embed = _own_embed(row, actor, blank, clock)
        else:
            reviewer = row["handler"] == actor.id or bool(actions & {"sendback", "approve"})
            embed = _detail_embed(row, member, blank, clock, review_notes=reviewer)
        await _show(interaction, embed, view)

    async def _icons(self) -> tuple[str | None, str | None]:
        """The bot's blank emoji (aligns wrapped lines) and Clock emoji, each None when it has none."""
        if not callable(getattr(self.bot, "fetch_application_emojis", None)):
            return None, None
        catalog = await get_application_emoji_provider(self.bot).get(required_names=("blank", "Clock"))
        return catalog.get("blank"), catalog.get("Clock")

    # Actions

    async def dev_click(self, interaction: discord.Interaction, key: str, rev: int, action: str) -> None:
        if action in PLAN_ACTIONS:
            await interaction.response.defer(ephemeral=True)
            try:
                row = await self._row(key)
                _, _, applicant = await self._guard(interaction, row, rev, action)
                blank, clock = await self._icons()
                await panels.open_plan(interaction, self, row, applicant, blank, clock, action)
            except ValueError as error:
                await warn(interaction, str(error))
            except discord.HTTPException:
                LOGGER.warning("Could not open leadership proposal", exc_info=True)
                await warn(interaction, "That didn't go through. Try again.")
            return
        if action in MODAL_ACTIONS:
            task = ""
            row = await self._row(key)
            try:
                await self._guard(interaction, row, rev, action, refresh=False)
            except Refuse as error:
                await warn(interaction, str(error))
                return
            if action == "mentor":
                task = row.get("task", "")
            await interaction.response.send_modal(FollowUpModal(self, key, rev, action, task))
            return
        await interaction.response.defer(ephemeral=True)
        if action in CONFIRM_ACTIONS:
            await self._ask(interaction, key, rev, action, 0)
        else:
            await self.dev_do(interaction, key, rev, action, 0)

    async def dev_after_days(self, interaction, key: str, rev: int, action: str, days: int, note: str = "") -> None:
        if action in ("start", "mentor"):
            await self._ask(interaction, key, rev, action, days, note)
        else:
            await self.dev_do(interaction, key, rev, action, days, note)

    async def _guard(self, interaction, row: dict | None, rev: int, action: str, *, refresh=True):
        guild, actor = self._actor(interaction)
        if not isinstance(actor, discord.Member):
            try:
                actor = await guild.fetch_member(actor.id)
            except discord.NotFound:
                raise Refuse("This application is no longer available.") from None
        if row is None or row["rev"] != rev:
            raise Refuse("That changed. Open the list again.")
        if interaction.guild is None and not self._dm_application_visible(guild, actor, row):
            raise Refuse("That isn't available any more. Open the list again.")
        applicant = guild.get_member(row["applicant"])
        if row["kind"] in CASE_KINDS:
            scope = "co" if interaction.guild is None else SCOPES.get(interaction.channel_id)
            if refresh:
                try:
                    actor = await guild.fetch_member(actor.id)
                    applicant = await guild.fetch_member(row["applicant"])
                except discord.NotFound:
                    raise Refuse("This application is no longer available.") from None
            if not _visible(row, actor, scope) or (
                action in ("decide", "return_proposal") and scope != "senate"
            ):
                raise Refuse("You can't do that here.")
            if _already_in_role(row["kind"], applicant):
                raise Refuse("They already have a role for this application.")
            if applicant is not None and _candidacy_ended(row, applicant):
                raise Refuse("That changed. Open the list again.")
        elif row["kind"] in TRACKS:
            scope = SCOPES.get(interaction.channel_id) if interaction.guild is not None else "town"
            if scope not in ("town", "co") or not self._seen(guild, actor, row, scope):
                raise Refuse("You can't do that here.")
        if interaction.guild is None and not self._dm_application_visible(guild, actor, row):
            raise Refuse("That isn't available any more. Open the list again.")
        if action not in self._can(guild, row, actor):
            raise Refuse("You can't do that here.")
        if action == "claim" and row["kind"] in TRACKS and row["stage"] == "intern":
            if applicant is None:
                try:
                    applicant = await guild.fetch_member(row["applicant"])
                except discord.NotFound:
                    raise Refuse("They're no longer in the server.") from None
            if TRACKS[row["kind"]].intern not in _ids(applicant):
                raise Refuse("They no longer have this internship role.")
        if _needs_ticket(row) and self._open_ticket(guild, row, actor, applicant) is None:
            raise Refuse("You can't use this ticket.")
        if action in ("start", "approve", "mentor", "request", "sendback", "extend") and applicant is None:
            raise Refuse("They're no longer in the server.")
        if action in ("mentor", "request", "sendback", "extend") and TRACKS[row["kind"]].intern not in _ids(applicant):
            raise Refuse("They no longer have this internship role.")
        return guild, actor, applicant

    async def _ask(self, interaction, key: str, rev: int, action: str, days: int, note: str = "") -> None:
        try:
            row = await self._row(key)
            _, actor, applicant = await self._guard(interaction, row, rev, action)
            kind = row["kind"]
            role = TRACKS[kind].label if kind in TRACKS else ""
            blank, clock = await self._icons()
            if action == "accept_helper":
                add, remove = self.development.proposal_roles(applicant, row)
                expected = tuple(role.id for role in add), tuple(role.id for role in remove)

                async def accept(confirm_interaction):
                    await self.dev_do(confirm_interaction, key, rev, action, 0, expected_roles=expected)

                await _show(interaction, panels.accept_embed(row, applicant, blank, clock, add),
                            ConfirmView(actor.id, accept))
                return
            title = {
                "start": "Start internship?", "approve": f"Approve {role}?", "end": "End internship?",
                "mentor": "Help this intern?",
                "decline": "Stop follow-up?",
            }[action]
            embed = _embed(title, member=applicant, crest=action in ("start", "mentor"))
            if applicant is None:
                _field(embed, "Applicant", f"👤 <@{row['applicant']}>\n​")
            deadline = int(time.time()) + days * DAY
            if action in ("start", "mentor"):
                _field(embed, "Helping", f"🎓 <@{actor.id}>")
                _field(embed, "Agreed Task", _note("📝", note, blank))
                _field(embed, "First Check-In", _timed(clock, f"<t:{deadline}:D>"))
            if action in ("start", "approve") or (
                action == "end" and applicant is not None and TRACKS[kind].intern in _ids(applicant)
            ):
                add, remove = self.development.role_plan(applicant, kind, action)
                for name, roles in (("Adds", add), ("Removes", remove)):
                    if roles:
                        _field(embed, name, " ".join(role.mention for role in roles))
            if action == "decline":
                _field(embed, "Ticket", _long("🎫", "Stays open. The application leaves the list.", blank))

            async def run(confirm_interaction):
                await self.dev_do(confirm_interaction, key, rev, action, days, note, deadline)
            await _show(interaction, embed, ConfirmView(actor.id, run))
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not ask for confirmation", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def dev_do(self, interaction, key: str, rev: int, action: str, days: int,
                     note: str = "", deadline: int = 0, *, expected_roles=None) -> None:
        try:
            async with self._dev_lock:
                row = await self._row(key)
                guild, actor, applicant = await self._guard(interaction, row, rev, action)
                row, done = await self._act(
                    actor, applicant, row, action, days, note, deadline, expected_roles=expected_roles,
                )
            if row is None:
                emoji = {"decline": "🛑", "end": "🏁", "approve": "✅", "accept_helper": "✅"}.get(action, "✅")
                await _show_line(interaction, f"{emoji} {done}")
            elif done and action not in ("start", "mentor"):
                await _show_line(interaction, f"✅ {done}")
            else:
                await self._show_detail(interaction, guild, actor, row)
                if done:
                    await warn(interaction, done)
                if action == "review":
                    await warn(interaction, f"I’ve asked <@{row['handler']}> for feedback.")
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Follow-up action failed", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def _act(self, actor, applicant, row: dict, action: str, days: int, note: str = "", deadline: int = 0,
                   *, expected_roles=None):
        """Carry out one checked action. Returns (updated record or None, message when closed)."""
        kind, now = row["kind"], int(time.time())
        note = note.strip()
        if action in NOTE_LABELS and not 1 <= len(note) <= NOTE_LIMIT:
            raise Refuse(f"Enter 1 to {NOTE_LIMIT} characters.")
        if action in MODAL_ACTIONS and action != "request" and not 1 <= days <= 365:
            raise Refuse("Enter a whole number of days, 1 to 365.")
        due = deadline or now + days * DAY
        if action == "claim":
            if row["kind"] in TRACKS and row["stage"] == "intern":
                return await self._commit(
                    row, True, handler=actor.id, due=now + ESCALATE_AFTER, release_at=0, reminded=0,
                ), ""
            return await self._commit(
                row, True, stage="claimed", handler=actor.id, due=now + ESCALATE_AFTER,
                release_at=0, reminded=0,
            ), ""
        if action == "handback":
            return await self._hand_back(row, now), "Someone else can now take over."
        if action == "take_candidate":
            return await self._commit(
                row, handler=actor.id, due=now + ESCALATE_AFTER, release_at=0, reminded=0,
            ), ""
        if action in ("remind", "extend", "extend_candidate"):
            return await self._commit(row, due=due, reminded=0, release_at=0), ""
        if action == "return_proposal":
            handler = row["handler"]
            if not handler or await self._handler_lost(actor.guild, row):
                handler = 0
            stage = "candidate" if row["stage"] == "appointment" else "claimed" if handler else "open"
            updated = await self._commit(row, True, stage=stage, handler=handler, due=due, release_at=0,
                                         reminded=0, reason=note)
            if not handler:
                return updated, "Discuss further. Someone needs to take over in the Co Room."
            sent = await self._dm(
                handler,
                f"Core wants to discuss the leadership application for <@{row['applicant']}> further.\n"
                f"{_note('💬', note, None)}\nNext check-in <t:{due}:D>. "
                f"Press **Applications** in <#{CO_ROOM_CHANNEL}> to follow up.", updated,
            )
            if not sent:
                return updated, f"Discuss further with <@{handler}>. I couldn't DM them; please contact them directly."
            return updated, f"Discuss further with <@{handler}>. Next check-in <t:{due}:D>."
        if action == "accept_helper":
            if expected_roles is None:
                raise Refuse("Review the roles before accepting.")

            async def accept_and_notify():
                result = await self._apply_case(actor, applicant, row, expected_roles)
                return await self._notify_helper(result)

            if await finish_on_cancel(accept_and_notify()):
                return None, "They now have the CWL Helper role. I sent them the link to CWL HQ."
            return None, f"They now have the CWL Helper role. I couldn't DM them. Share <#{CWL_HQ_CHANNEL_ID}> in the ticket."
        if action == "request":
            return await self._commit(row, True, stage="requested", assessment=note, reason="",
                                      due=now + ESCALATE_AFTER, reminded=0, release_at=0), ""
        if action == "sendback":
            if await self._handler_lost(actor.guild, row):
                return await self._hand_back(
                    row, now,
                ), "They can’t help anymore. I’ve asked someone else to take over."
            row = await self._commit(row, True, stage="intern", due=due, reminded=0, release_at=0,
                                     assessment="", reason=note)
            sent = await self._dm(
                row["handler"],
                f"Please keep working with <@{row['applicant']}> on their {_label(kind)}.\n"
                f"{_note('💬', note, None)}\nNext check-in <t:{due}:D>. "
                f"Press **Internships** in <#{TOWN_SQUARE_CHANNEL}> to follow up.", row,
            )
            if not sent:
                return row, f"Sent back, but I couldn't DM <@{row['handler']}>. Please contact them directly."
            return row, f"Sent back to <@{row['handler']}>. Next check-in <t:{due}:D>."
        if action == "review":
            sent = await self._dm(
                row["handler"],
                f"<@{row['applicant']}> asked for a review of their {_label(kind)}. "
                f"Press the button in <#{TOWN_SQUARE_CHANNEL}> to follow up.", row,
            )
            if not sent:
                raise Refuse(f"I couldn’t DM <@{row['handler']}>. Try again later.")
            return row, ""
        if action in ("start", "mentor"):
            if action == "start":
                await self.development.apply(actor, applicant, kind, "start")
            row = await self._commit(row, stage="intern", handler=actor.id, task=note, due=due,
                                     reminded=0, release_at=0, assessment="", reason="")
            sent = await self._dm(
                row["applicant"],
                f"<@{actor.id}> is helping you with your {_label(kind)}. "
                f"Press **Internships** in <#{TOWN_SQUARE_CHANNEL}> to see your task and check-in.",
            )
            if not sent:
                return row, f"I couldn’t DM them. Ask them to press **Internships** in <#{TOWN_SQUARE_CHANNEL}>."
            return row, ""
        if action == "approve":
            await self.development.apply(actor, applicant, kind, "approve")
            await self._close(row)
            await self._dm(row["applicant"], f"You now have the {TRACKS[kind].label} role.")
            return None, f"<@{row['applicant']}> now has the {TRACKS[kind].label} role."
        if action == "end" and applicant is not None and TRACKS[kind].intern in _ids(applicant):
            await self.development.apply(actor, applicant, kind, "end")
        if action == "decline" and kind in CASE_KINDS:
            await self._commit(row, stage="finished", due=0, release_at=0, reminded=0)
            return None, DONE[action]
        await self._close(row)
        return None, DONE[action]

    async def _apply_case(self, actor, applicant, plan: dict, expected_roles) -> dict:
        """Change Discord roles and save the resulting case before updating its notice."""
        stage = plan["stage"]
        updated = None

        async def persist(owned_clan: str) -> None:
            nonlocal updated
            changes = {"stage": "accepted" if plan["kind"] == CWL else "finished", "due": 0}
            if stage == "proposal":
                changes = {
                    "stage": "candidate", "previous_clan": owned_clan,
                    "due": int(time.time()) + plan["review_days"] * DAY,
                }
            updated = {**plan, **changes, "release_at": 0, "reminded": 0, "reason": "", "rev": plan["rev"] + 1}
            await self.development.save(updated, expected_rev=plan["rev"])

        await self.development.apply_proposal(actor, applicant, plan, expected_roles=expected_roles, persist=persist)
        return await self._sync_notice(updated, True)

    async def _notify_helper(self, row: dict) -> bool:
        sent = await self._dm(row["applicant"], panels.helper_welcome())
        await self._commit(row, stage="finished")
        return sent

    async def dev_plan(self, interaction, key: str, rev: int, action: str, proposal: dict) -> None:
        try:
            async with self._dev_lock:
                row = await self._row(key)
                _, actor, applicant = await self._guard(interaction, row, rev, action)
                updates = {
                    field: proposal[field] for field in
                    ("clan", "areas", "mains", "rank", "responsibilities", "review_days", "assessment")
                    if field in proposal
                }
                if action == "decide":
                    expected = proposal.get("reviewed_roles")
                    if expected is None:
                        raise Refuse("Review the roles before confirming.")
                    plan = {**row, **updates}
                    result = await finish_on_cancel(self._apply_case(actor, applicant, plan, expected))
                else:
                    stage = "proposal" if action == "propose" else "appointment"
                    result = await self._commit(
                        row, True, **updates, stage=stage, proposed_by=actor.id, reason="", due=int(time.time()) + ESCALATE_AFTER,
                        reminded=0, release_at=0,
                    )
            if result["stage"] in REVIEW_STAGES:
                await _show(interaction, _embed("Sent for review", "Core will review your proposal.", crest=False))
            elif result["stage"] == "candidate":
                handler = result["handler"]
                text = f"Candidacy approved. Check-in <t:{result['due']}:D>."
                contact = f"<@{handler}> will check in with you" if handler else "Someone from leadership will check in with you"
                candidate_sent = await self._dm(
                    applicant.id,
                    f"Core approved your leadership candidacy. {contact} by <t:{result['due']}:D>.\n"
                    f"{_note('📝', result['responsibilities'], None)}",
                )
                if not candidate_sent:
                    text += " I couldn't DM the candidate. Please let them know."
                if handler:
                    handler_sent = await self._dm(
                        handler,
                        f"Core approved candidacy for <@{applicant.id}>. Talk with them about what comes next. "
                        f"Check in by <t:{result['due']}:D>. Open **Applications** in <#{CO_ROOM_CHANNEL}> to follow up.", result,
                    )
                    if not handler_sent:
                        text += f" I couldn't DM <@{handler}>. Please contact them directly."
                else:
                    text += " Someone needs to take over in the Co Room."
                await _show(interaction, _embed("Candidacy approved", text, crest=False))
            else:
                handler = result["handler"]
                text = "Roles updated. Let them know and arrange any in-game changes."
                if handler and handler != actor.id:
                    sent = await self._dm(
                        handler,
                        f"Core approved the leadership appointment for <@{applicant.id}>. "
                        "Welcome them and arrange any in-game changes.",
                    )
                    if sent:
                        text = f"Roles updated. I asked <@{handler}> to welcome them and arrange any in-game changes."
                await _show(interaction, _embed("Appointment approved", text, crest=False))
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Leadership proposal failed", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    # Opt-in import of tickets that were open before this feature

    async def _import_check(self, guild: discord.Guild, actor: discord.Member, text: str):
        found, problems = [], []
        tracked = await self.development.list()
        known = {row["key"] for row in tracked}
        applications = {Facts(row["kind"], row["applicant"]) for row in tracked if row["stage"] not in DONE_STAGES}
        ids = dict.fromkeys(re.findall(r"\d{15,20}", text))
        if len(ids) > MAX_IMPORT:
            raise Refuse(f"Import up to {MAX_IMPORT} tickets at a time.")
        for raw in ids:
            channel = guild.get_channel(int(raw))
            if self._ticket(guild, int(raw), actor) is None:
                problems.append(f"{raw}: not a support ticket you can use")
            elif raw in known:
                problems.append(f"{channel.mention}: already followed")
            else:
                facts = None
                async for message in channel.history(limit=30, oldest_first=True):
                    facts = facts_from_starter(message)
                    if facts is not None:
                        break
                applicant = None
                if facts:
                    if facts.kind in CASE_KINDS:
                        try:
                            applicant = await guild.fetch_member(facts.applicant)
                        except discord.NotFound:
                            pass
                    else:
                        applicant = guild.get_member(facts.applicant)
                if facts is None or facts.applicant == actor.id or not _owner_can_write(channel, applicant):
                    problems.append(f"{channel.mention}: can't be followed")
                elif facts.kind in CASE_KINDS and _already_in_role(facts.kind, applicant):
                    problems.append(f"{channel.mention}: already has the role")
                elif facts in applications:
                    problems.append(f"{channel.mention}: already following this application")
                else:
                    applications.add(facts)
                    found.append((channel, facts))
        return found, problems

    async def dev_import_ask(self, interaction: discord.Interaction, text: str) -> None:
        try:
            guild, actor = self._actor(interaction)
            actor = await guild.fetch_member(actor.id)
            if not _ids(actor) & CORE:
                raise Refuse("Only Core can import tickets.")
            found, problems = await self._import_check(guild, actor, text)

            async def run(confirm_interaction):
                await self._import_run(confirm_interaction, " ".join(str(channel.id) for channel, _ in found))
            lines = [f"{channel.mention} · {_label(facts.kind)}" for channel, facts in found]
            body = "\n".join(lines + problems) or "Nothing to import."
            view = ConfirmView(actor.id, run) if found else None
            await _show(interaction, _embed("Import tickets", body[:4000], crest=False), view)
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not check tickets to import", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")

    async def _import_run(self, interaction: discord.Interaction, text: str) -> None:
        try:
            guild, actor = self._actor(interaction)
            actor = await guild.fetch_member(actor.id)
            if not _ids(actor) & CORE:
                raise Refuse("Only Core can import tickets.")
            async with self._dev_lock:
                found, _ = await self._import_check(guild, actor, text)
                count = 0
                for channel, facts in found:
                    if await self._create(channel, facts) is not None:
                        count += 1
            await _show(interaction, _embed("Import tickets", f"Following {count} ticket{'s' if count != 1 else ''}.", crest=False))
        except ValueError as error:
            await warn(interaction, str(error))
        except discord.HTTPException:
            LOGGER.warning("Could not import tickets", exc_info=True)
            await warn(interaction, "That didn't go through. Try again.")
