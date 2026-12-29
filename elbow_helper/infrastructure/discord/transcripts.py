"""Upload ticket transcripts and check the attachment before deleting a channel."""

import io

import discord

from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from .views import TranscriptLinkPromptView


def transcript_participants(messages):
    counts = {}
    labels = {}
    for message in messages:
        author = message.author
        counts[author.id] = counts.get(author.id, 0) + 1
        labels.setdefault(author.id, f"{author.mention} - {getattr(author, 'display_name', author.name)}")
    sorted_users = sorted(counts.items(), key=lambda item: item[1], reverse=True)
    top_users = sorted_users[:5]
    lines = []
    for user_id, count in top_users:
        label = labels.get(user_id, f"<@{user_id}>")
        message_count = "1 message" if count == 1 else f"{count} messages"
        lines.append(f"{label} — {message_count}")
    if len(sorted_users) > len(top_users):
        additional = len(sorted_users) - len(top_users)
        lines.append("+1 more participant" if additional == 1 else f"+{additional} more participants")
    return top_users, "\n".join(lines) if lines else "No participants"


def _has_transcript(message: discord.Message) -> bool:
    return any(file.size > 0 and file.filename.endswith(".html") for file in message.attachments)


async def transcript_available(log_channel, message_id: int, bot_id: int) -> bool:
    """Distinguish a missing transcript from a temporary Discord failure."""
    try:
        message = await log_channel.fetch_message(message_id)
    except discord.NotFound:
        return False
    return message.author.id == bot_id and _has_transcript(message)


async def post_transcript(
    channel: discord.TextChannel,
    log_channel: discord.TextChannel,
    data: bytes,
    *,
    owner: discord.Member | None,
    owner_label: str | None,
    ticket_type: str,
    link_id: str,
    panel: str | None = None,
) -> int | None:
    """Return a message ID only once Discord confirms a nonempty HTML attachment."""
    messages = [message async for message in channel.history(limit=1000)]
    top_users, participants = transcript_participants(messages)
    if not owner_label:
        owner_label = f"<@{top_users[0][0]}>" if top_users else "Unknown"
    embed = discord.Embed(color=discord.Color(DEFAULT_EMBED_COLOR_HEX))
    if owner is not None:
        embed.set_author(name=owner.display_name, icon_url=owner.display_avatar.url)
    else:
        embed.set_author(name="Unknown Ticket Owner")
    embed.add_field(name="Ticket Owner", value=owner_label, inline=True)
    embed.add_field(name="Ticket Name", value=channel.name, inline=True)
    embed.add_field(name="Messages", value=str(len(messages)), inline=True)
    embed.add_field(name="Participants", value=participants, inline=True)
    if panel:
        embed.add_field(name="Panel Name", value=panel, inline=True)
    embed.set_footer(text=f"Ticket closed • {ticket_type}")
    file = discord.File(io.BytesIO(data), filename=f"transcript-{channel.name}.html")
    sent = await log_channel.send(embed=embed, file=file, view=TranscriptLinkPromptView(link_id))
    return sent.id if _has_transcript(sent) else None
