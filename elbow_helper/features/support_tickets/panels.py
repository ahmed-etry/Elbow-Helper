"""Entry panels and private application forms for the three ticket locations."""

from __future__ import annotations

import logging

import discord

from elbow_helper.configuration.channels import (
    GET_STARTED_CHANNEL, PORTAL_ROOM, RECRUITMENT_TICKET_CATEGORY, SPECIALISATIONS_CHANNEL,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import LEAD, RECRUITERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.configuration.tickets import PROMOTION_TICKET_TYPES
from elbow_helper.infrastructure.discord.interactions import deny, fail, warn

from .applications.roles import CWL, LEADERSHIP, TRACKS
from .config import TICKET_TYPES

LOGGER = logging.getLogger(__name__)

PANELS = {
    GET_STARTED_CHANNEL: ("join", "question"),
    PORTAL_ROOM: (LEADERSHIP, CWL, "question", *PROMOTION_TICKET_TYPES),
    SPECIALISATIONS_CHANNEL: (
        "orator", "host", "recruiter", "diplomat", "oracle", "examiner", "clan_mom", "coach", "general",
    ),
}

BUTTONS = {
    "join": ("Join the clan family", None),
    "alliance_member": ("Alliance member", "💪"),
    "question": ("Questions", TICKET_TYPES["question"]["emoji"]),
    LEADERSHIP: ("Join our leadership", TICKET_TYPES["join_leadership"]["emoji"]),
    **{kind: (details["title"], details["emoji"]) for kind, details in PROMOTION_TICKET_TYPES.items()},
    CWL: ("Helper CWL", TICKET_TYPES[CWL]["emoji"]),
    **{key: (f"{TRACKS[key].label} Intern", emoji) for key, emoji in zip(
        PANELS[SPECIALISATIONS_CHANNEL], ("📣", "🤵", "💼", "🏦", "💾", "📋", "👩", "🥎", "🪖"), strict=True,
    )},
}

QUESTIONS = {
    "join": (
        "What made you choose this option?",
        "What kind of member are you?",
        "Why do you plan to leave your previous clan?",
        "What do you find dumb and/or cringe?",
        "What keeps you going?",
    ),
    "alliance_member": ("From which clan family are you?",),
    "question": ("What is your question?",),
    LEADERSHIP: ("Which position are you aiming for?", "Why do you want it?", "Why should we take you?"),
    "clan_promo": ("What’s your Town Hall level?",),
    "elder_promo": (
        "Why are you going for Elder?", "Which war should we review?", "In which clan did you do your attacks?",
    ),
    CWL: ("Why should we choose you for this position?",),
    "intern": ("Why do you want to apply for this role?",),
}

JOIN_HINTS = (
    "How often can you realistically war, and what are you currently working on improving?",
    "Give an example of how you help your clan or work on your attacks.",
    "If you’re coming back after a break or this is your first clan, just say so.",
    "Bad habits, weird vibes, drama, low effort, etc.",
    None,
)

PATHS = {
    "BE Competitive": (
        "<:giga:1207390487284027502> BE Competitive",
        "You're already a strong attacker for your Town Hall and enjoy playing alongside others who "
        "take wars seriously. You participate in most wars, put thought into your attacks and hold "
        "yourself to a higher standard.\n\n"
        "Even if you're consistently getting three stars, you're still looking for ways to improve. "
        "That could mean learning a new strategy, refining your current one or challenging yourself "
        "against stronger bases.\n\n"
        "We're looking for players who actively pursue better results and are comfortable having "
        "their attacks reviewed and receiving constructive criticism."
    ),
    "BE Casual": (
        "<:stonks:1209861452492709938> BE Casual / Developmental",
        "You’d rather play with less pressure on results. You don’t have to be a strong attacker to "
        "join, and we’re happy for you to improve at your own pace. That improvement still needs to "
        "happen, though. You could spend months upgrading your account and still be the same "
        "attacker you were when you joined.\n\n"
        "We expect you to sign up for regular wars and use both attacks. A few wars a month is "
        "perfectly reasonable, and regular wars are a great opportunity to practise what you’re "
        "learning.\n\n"
        "You might enjoy back-to-back wars just as much as our competitive players do, but prefer "
        "having more room to experiment, make mistakes and learn without the same pressure to "
        "perform consistently."
    ),
}


def _entry_embed(channel_id: int) -> discord.Embed:
    if channel_id == GET_STARTED_CHANNEL:
        title = "Get set up in the server"
        description = "Ready to apply or have a question? Open a ticket and we'll help you there."
    elif channel_id == PORTAL_ROOM:
        title = "Member requests"
        description = (
            "Looking to move up to another clan, become an Elder or help run the family? "
            "Open a ticket below. Got a question instead? We’re happy to help."
        )
    else:
        title = "🦺 Internship Applications"
        description = "Click on the intern role that best aligns with your preferences if you're looking to help out!"
    return discord.Embed(title=title, description=description, color=DEFAULT_EMBED_COLOR_HEX)


def _expectations_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Step 1 of 2 · What we expect from everyone",
        description=(
            "Before you apply, we'd like you to take a moment to read through what we expect from "
            "our members. Our clans cater to different play styles, but some expectations are "
            "shared across the family. On the next page, you'll choose between two groups based on "
            "how you like to play. Your choice helps us find the right clan for you.\n\n"
            "Regardless of which clan you join, **we expect everyone in Brown Elbow to take the "
            "initiative to improve as an attacker.**\n\u200b"
        ),
        color=DEFAULT_EMBED_COLOR_HEX,
    )
    embed.add_field(
        name="⚔️ Improving your attacks",
        value=(
            "You don't need to have everything figured out when you join. We've all had to learn at "
            "some point, and making mistakes is part of that.\n\n"
            "Say you've one-starred a base because your army went around the outside instead of "
            "reaching the Town Hall as you'd planned. Do you watch the replay to figure out where "
            "your funnel went wrong? Ask a clanmate what they would've done differently? Try a "
            "different approach in a friendly challenge?\n\n"
            "And if you've been struggling with the same army for weeks, at what point do you start "
            "looking into other strategies?\n\n"
            "Over time, we'd like you to develop an understanding of why you're bringing certain "
            "troops, spells and equipment, how they work together and how to adapt your attacks to "
            "different bases.\n\n"
            "We have experienced attackers, coaches and detailed strategy guides available to you. "
            "Nobody expects you to magically know what you're doing. **What we do expect is that "
            "you're willing to find out and put what you learn into practice.**\n\u200b"
        ),
        inline=False,
    )
    embed.add_field(
        name="<:pray:1209861423963045928> Life comes first",
        value=(
            "Many of us have jobs, studies, families and other commitments outside of Clash. That "
            "includes the people playing in our most competitive clans.\n\n"
            "There will be times when you can't war as often, need to sit out a CWL or simply want "
            "to take a break from the game. That's completely understandable. Just keep us in the "
            "loop when you can, and we'll work around it.\n\n"
            "At the end of the day, it's a game. We'd much rather you sit out a war than feel "
            "pressured to sign up when you've got other things going on. All we ask is that when you "
            "do commit to something, you follow through."
        ),
        inline=False,
    )
    return embed


def _pace_embed() -> discord.Embed:
    embed = discord.Embed(title="Step 2 of 2 · Which sounds more like you?", color=DEFAULT_EMBED_COLOR_HEX)
    for heading, detail in PATHS.values():
        embed.add_field(name=heading, value=detail + "\n\u200b", inline=False)
    embed.add_field(
        name="<:myman:1266848709417766976> Somewhere in between?",
        value=(
            "You might be returning after a long break, still learning the game or working towards "
            "becoming a competitive player. Choose whichever best reflects how you'd like to play "
            "right now and tell us about your longer-term goals in your application.\n\n"
            "Your choice isn't permanent. There's room to move between clans as your account, "
            "availability and performance change.\n\n"
            "Choose a group below to open the five application questions."
        ),
        inline=False,
    )
    return embed


def _can_apply(interaction: discord.Interaction, origin: int, kind: str) -> bool:
    return (
        interaction.guild_id == GUILD_ID and interaction.channel_id == origin
        and kind in PANELS.get(origin, ()) and isinstance(interaction.user, discord.Member)
        and not interaction.user.bot and interaction.channel is not None
        and interaction.channel.permissions_for(interaction.user).view_channel
    )


class TicketForm(discord.ui.Modal):
    def __init__(self, cog, origin: int, kind: str, applicant_id: int, pace: str | None = None):
        if kind == "join" and pace not in PATHS:
            raise ValueError("Joining requires a choice of play style")
        super().__init__(title=pace or BUTTONS[kind][0], timeout=900)
        self.cog, self.origin, self.kind = cog, origin, kind
        self.applicant_id, self.pace = applicant_id, pace
        self.answers = {}
        for index, question in enumerate(QUESTIONS["intern" if kind in TRACKS else kind]):
            field = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=1024)
            self.answers[question] = field
            self.add_item(discord.ui.Label(
                text=question, component=field, description=JOIN_HINTS[index] if kind == "join" else None,
            ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.applicant_id or not _can_apply(interaction, self.origin, self.kind):
            await deny(interaction)
            return
        answers = {label: item.value.strip() for label, item in self.answers.items()}
        if not all(answers.values()):
            await warn(interaction, "Please answer every question.")
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.open_panel_ticket(interaction, self.kind, self.pace, answers)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        LOGGER.error("Ticket form failed for %s", self.kind, exc_info=error)
        await fail(interaction)


class JoinView(discord.ui.View):
    """Keep both steps in the applicant's private message."""

    def __init__(self, cog, applicant_id: int, *, choosing: bool = False):
        super().__init__(timeout=900)
        self.cog, self.applicant_id = cog, applicant_id
        if choosing:
            self.remove_item(self.forward)
            for label in PATHS:
                self.add_item(PaceButton(cog, applicant_id, label))
        else:
            self.remove_item(self.back)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.applicant_id and _can_apply(interaction, GET_STARTED_CHANNEL, "join"):
            return True
        await deny(interaction)
        return False

    @discord.ui.button(label="Continue →", style=discord.ButtonStyle.primary)
    async def forward(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(
            embed=_pace_embed(), view=JoinView(self.cog, self.applicant_id, choosing=True),
        )
        self.stop()

    @discord.ui.button(label="← Back", style=discord.ButtonStyle.secondary)
    async def back(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.edit_message(
            embed=_expectations_embed(), view=JoinView(self.cog, self.applicant_id),
        )
        self.stop()


class PaceButton(discord.ui.Button):
    def __init__(self, cog, applicant_id: int, label: str):
        super().__init__(label=label, style=discord.ButtonStyle.primary)
        self.cog, self.applicant_id = cog, applicant_id

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            TicketForm(self.cog, GET_STARTED_CHANNEL, "join", self.applicant_id, self.label)
        )


class PanelButton(discord.ui.Button):
    def __init__(self, cog, channel_id: int, kind: str):
        label, emoji = BUTTONS[kind]
        if kind == "join":
            guild = cog.bot.get_guild(GUILD_ID)
            emoji = discord.utils.get(guild.emojis, name="BE") if guild else None
        super().__init__(
            label=label, emoji=emoji, custom_id=f"ticket_panel:{channel_id}:{kind}",
            row=1 if channel_id == PORTAL_ROOM and kind in PROMOTION_TICKET_TYPES else None,
            style=discord.ButtonStyle.primary if kind == "join" else discord.ButtonStyle.secondary,
        )
        self.cog, self.origin, self.kind = cog, channel_id, kind

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _can_apply(interaction, self.origin, self.kind):
            await deny(interaction)
            return
        if self.kind == "join":
            await interaction.response.send_message(
                embed=_expectations_embed(), view=JoinView(self.cog, interaction.user.id), ephemeral=True,
            )
        else:
            await interaction.response.send_modal(TicketForm(self.cog, self.origin, self.kind, interaction.user.id))


def panel_message(cog, channel_id: int) -> dict:
    view = discord.ui.View(timeout=None)
    for kind in PANELS[channel_id]:
        view.add_item(PanelButton(cog, channel_id, kind))
    return {"embed": _entry_embed(channel_id), "view": view}


class RecruitmentCloseView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Close", emoji="🔒", style=discord.ButtonStyle.secondary,
                       custom_id="recruitment_ticket_close")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not _can_close(interaction, self.cog):
            await deny(interaction)
            return
        await interaction.response.send_message(
            "Save the transcript and delete this recruitment ticket?",
            view=ConfirmRecruitmentClose(self.cog, interaction.user.id), ephemeral=True,
        )


def _can_close(interaction, cog):
    info = cog.ticket_state.registration(interaction.channel_id)
    return (interaction.guild_id == GUILD_ID and info and info.get("source") == "recruitment"
            and getattr(interaction.channel, "category_id", None) == RECRUITMENT_TICKET_CATEGORY
            and isinstance(interaction.user, discord.Member)
            and any(role.id in LEAD | RECRUITERS for role in interaction.user.roles))


class ConfirmRecruitmentClose(discord.ui.View):
    def __init__(self, cog, actor_id: int):
        super().__init__(timeout=90)
        self.cog, self.actor_id = cog, actor_id

    @discord.ui.button(label="Close ticket", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if interaction.user.id != self.actor_id or not _can_close(interaction, self.cog):
            await deny(interaction)
            return
        workflow = self.cog.bot.get_cog("Recruitment")
        if workflow is None:
            await warn(interaction, "Recruitment tools aren't available.")
            return
        await interaction.response.edit_message(content="Saving the transcript", view=None)
        self.stop()
        info = self.cog.ticket_state.registration(interaction.channel_id)
        if not info:
            return
        try:
            closed = await workflow.close_native_ticket(interaction.channel, info["owner"], self.actor_id)
        except discord.HTTPException:
            LOGGER.exception("Could not close recruitment ticket %s", interaction.channel_id)
            closed = False
        if not closed:
            await interaction.edit_original_response(content="The ticket is still open. I’ll try again shortly.")
