"""Reconcile the public ticket panels at startup."""

from __future__ import annotations

import logging

import discord

from elbow_helper.configuration.guild import GUILD_ID

from .panels import PANELS, panel_message

LOGGER = logging.getLogger(__name__)
HISTORY_LIMIT = 1000


def _is_panel(message: discord.Message) -> bool:
    return any(
        (getattr(component, "custom_id", None) or "").startswith("ticket_panel:")
        for row in message.components
        for component in getattr(row, "children", ())
    )


def _embed_signature(embed: discord.Embed) -> tuple:
    return (embed.title, embed.description, embed.colour.value if embed.colour else None,
            embed.thumbnail.url)


def _component_signature(rows: list[dict]) -> list:
    def button(component: dict) -> tuple:
        emoji = component.get("emoji") or {}
        return (component.get("type"), component.get("label"), component.get("custom_id"),
                component.get("style"), emoji.get("id"), emoji.get("name"),
                bool(emoji.get("animated")), bool(component.get("disabled")),
                component.get("url"), component.get("sku_id"))

    return [(row.get("type"), [button(component) for component in row.get("components", [])])
            for row in rows]


async def sync_panels(cog) -> None:
    guild = cog.bot.get_guild(GUILD_ID)
    if guild is None or guild.me is None or cog.bot.user is None:
        LOGGER.warning("Cannot reconcile ticket panels: guild or bot user unavailable")
        return

    for channel_id in PANELS:
        channel = guild.get_channel_or_thread(channel_id)
        if channel is None:
            try:
                channel = await cog.bot.fetch_channel(channel_id)
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Cannot resolve ticket panel room %s", channel_id)
                continue
        if (not isinstance(channel, (discord.TextChannel, discord.Thread))
                or channel.guild.id != GUILD_ID
                or isinstance(channel, discord.Thread) and channel.archived):
            LOGGER.warning("Ticket panel room %s is unavailable or archived", channel_id)
            continue
        permissions = channel.permissions_for(guild.me)
        if not permissions.view_channel or not permissions.read_message_history:
            LOGGER.warning("Cannot read ticket panel room %s", channel_id)
            continue

        own_panels = []
        count = 0
        try:
            async for message in channel.history(limit=HISTORY_LIMIT + 1):
                count += 1
                if message.author.id == cog.bot.user.id and _is_panel(message):
                    own_panels.append(message)
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Cannot read ticket panel room %s", channel_id)
            continue
        if count > HISTORY_LIMIT or len(own_panels) > 1:
            LOGGER.warning("Skipping ticket panel room %s: incomplete history or duplicate panels", channel_id)
            continue

        fields = panel_message(cog, channel_id)
        try:
            if own_panels:
                message = own_panels[0]
                embeds = [_embed_signature(embed) for embed in message.embeds]
                components = [row.to_dict() for row in message.components]
                if (embeds != [_embed_signature(fields["embed"])]
                        or _component_signature(components) != _component_signature(fields["view"].to_components())):
                    result = await cog.bot.publishing.edit_message(
                        message, **fields, allowed_mentions=discord.AllowedMentions.none(),
                    )
                    if not result:
                        LOGGER.warning("Could not refresh ticket panel in %s: %s", channel_id, result.error)
            else:
                await channel.send(**fields, allowed_mentions=discord.AllowedMentions.none())
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Cannot publish ticket panel in %s", channel_id)
