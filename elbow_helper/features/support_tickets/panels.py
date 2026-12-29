"""Entry panels and private application forms for the three ticket locations."""

from __future__ import annotations

import logging

import discord

from elbow_helper.configuration.channels import (
    GET_STARTED_CHANNEL, PORTAL_ROOM, RECRUITMENT_TICKET_CATEGORY, SPECIALISATIONS_CHANNEL,
)
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import LEAD, RECRUITERS
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX, DEFAULT_THUMBNAIL_URL
from elbow_helper.infrastructure.discord.interactions import deny, fail, warn

from .applications.roles import CWL, LEADERSHIP, TRACKS

LOGGER = logging.getLogger(__name__)

PANELS = {
    GET_STARTED_CHANNEL: ("join", "question"),
    PORTAL_ROOM: ("question", LEADERSHIP, "clan_promo", "elder_promo", CWL),
    SPECIALISATIONS_CHANNEL: (
        "orator", "host", "recruiter", "diplomat", "oracle", "examiner", "clan_mom", "coach", "general",
    ),
}

BUTTONS = {
    "join": ("Join the clan family", None),
    "alliance_member": ("Alliance member", "💪"),
    "question": ("Questions", "❓"),
    LEADERSHIP: ("Join our leadership", "👑"),
    "clan_promo": ("Clan Promotion", "🏡"),
    "elder_promo": ("Elder Promotion", "🪬"),
    CWL: ("Helper CWL", "🏅"),
    **{key: (f"{TRACKS[key].label} Intern", emoji) for key, emoji in zip(
        PANELS[SPECIALISATIONS_CHANNEL], ("📣", "🤵", "💼", "🏦", "💾", "📋", "👩", "🥎", "🪖"), strict=True,
    )},
}

QUESTIONS = {
    "join": (
        "Why this group? How often can you war?",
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
    "What do you want from clan wars outside CWL? Tell us if your accounts or future plans differ.",
    "Give an example of how you help your clan or work on your attacks.",
    "If you’re coming back after a break or this is your first clan, just say so.",
    None,
    None,
)

PATHS = {
    "BE Competitive": (
        "You want tougher wars and expect to play in most of them. Results matter to you. Even after a triple, "
        "you look for what could go wrong against a stronger base and practise how to handle it.\n\n"
        "You can be rusty or still learning and want this kind of challenge. There’s no family-wide triple rate to hit."
    ),
    "BE Casual": (
        "You want room to experiment and improve at your own pace. A few regular wars a month is reasonable, "
        "with no fixed quota. If the same part of your attack keeps failing, we expect you to try something "
        "different or ask for help.\n\n"
        "You can war every day and still prefer Casual if you want less pressure on results."
    ),
}


def _entry_embed(channel_id: int) -> discord.Embed:
    if channel_id == GET_STARTED_CHANNEL:
        title = "Get set up in the server"
        description = "Ready to apply or have a question? Open a ticket and we'll help you there."
    elif channel_id == PORTAL_ROOM:
        title = "Access & Assistance"
        description = "Select the option that fits your needs, and we’ll guide you from there."
    else:
        title = "🦺 Internship Applications"
        description = "Click on the intern role that best aligns with your preferences if you're looking to help out!"
    embed = discord.Embed(title=title, description=description, color=DEFAULT_EMBED_COLOR_HEX)
    if channel_id == GET_STARTED_CHANNEL:
        embed.set_thumbnail(url=DEFAULT_THUMBNAIL_URL)
    return embed


def _pace_embed() -> discord.Embed:
    embed = discord.Embed(
        title="Which clan environment suits you?",
        description=(
            "In both groups, you sign up for regular wars without waiting to be asked, plan your attacks "
            "and take feedback seriously. Tell us on Discord when life or upgrades get in the way. "
            "Playing CWL alone usually won’t be enough."
        ),
        color=DEFAULT_EMBED_COLOR_HEX,
    )
    for label, detail in PATHS.items():
        name = "BE Casual / Developmental" if label == "BE Casual" else label
        embed.add_field(name=name, value=detail, inline=False)
    embed.add_field(
        name="If both sound like you",
        value=(
            "Pick what suits you right now. Tell us in the form if you’re working towards the other group "
            "or want different things for different accounts. Your recruiter will help you find a trial clan."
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


class PaceButton(discord.ui.Button):
    def __init__(self, cog, applicant_id: int, label: str):
        super().__init__(label=label, style=discord.ButtonStyle.primary)
        self.cog, self.applicant_id = cog, applicant_id

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.applicant_id or not _can_apply(interaction, GET_STARTED_CHANNEL, "join"):
            await deny(interaction)
            return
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
            style=discord.ButtonStyle.primary if kind == "join" else discord.ButtonStyle.secondary,
        )
        self.cog, self.origin, self.kind = cog, channel_id, kind

    async def callback(self, interaction: discord.Interaction) -> None:
        if not _can_apply(interaction, self.origin, self.kind):
            await deny(interaction)
            return
        if self.kind == "join":
            choices = discord.ui.View(timeout=900)
            for label in PATHS:
                choices.add_item(PaceButton(self.cog, interaction.user.id, label))
            await interaction.response.send_message(embed=_pace_embed(), view=choices, ephemeral=True)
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
