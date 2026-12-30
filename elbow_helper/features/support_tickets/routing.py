from __future__ import annotations

import asyncio
import logging

import discord
from discord.ext import commands, tasks

from elbow_helper.configuration.channels import SUPPORT_TICKET_CATEGORY
from elbow_helper.configuration.tickets import TICKET_BASE_PREFIX, legacy_ticket_name
from elbow_helper.infrastructure.discord.channel_ordering import reorder_ticket_channels
from elbow_helper.infrastructure.discord.message_text import normalize_message

from .config import SCAN_RETRY_COUNT, SCAN_RETRY_DELAY_SECONDS, STARTUP_SCAN_DELAY_SECONDS, TICKET_TYPES
from .config import SUPPORT_TICKET_ORDER
from .publishing import sync_panels

LOGGER = logging.getLogger(__name__)


def _support_group(name: str) -> int | None:
    return next((i for i, prefix in enumerate(SUPPORT_TICKET_ORDER) if name.startswith(prefix)), None)


class RoutingMixin:
    def _warn_support_order(self, key, message, *args):
        if key not in self._order_warnings:
            self._order_warnings.add(key)
            LOGGER.warning(message, *args)

    @tasks.loop(minutes=15)
    async def organize_support_tickets(self):
        category = self.bot.get_channel(SUPPORT_TICKET_CATEGORY)
        if not isinstance(category, discord.CategoryChannel):
            return
        await reorder_ticket_channels(
            category, self.bot,
            is_ticket=lambda channel: channel.name.startswith(SUPPORT_TICKET_ORDER),
            sort_key=lambda channel: (_support_group(channel.name), channel.id),
            reason="Group support tickets by type",
            warn=self._warn_support_order,
            clear=lambda *keys: self._order_warnings.difference_update(keys),
        )

    @organize_support_tickets.before_loop
    async def before_organize_support_tickets(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        if not isinstance(after, discord.TextChannel) or after.category_id != SUPPORT_TICKET_CATEGORY:
            return
        # Ignore position updates from the reorder itself.
        if before.category_id == after.category_id and before.name == after.name:
            return
        group = _support_group(after.name)
        if group is not None and (before.category_id != after.category_id or group != _support_group(before.name)):
            await self.organize_support_tickets()

    async def detect_ticket_type(self, channel: discord.TextChannel) -> dict[str, str] | None:
        try:
            async for msg in channel.history(limit=10, oldest_first=True):
                norm = normalize_message(msg.content)
                if not norm:
                    continue
                for info in TICKET_TYPES.values():
                    if info["trigger"] in norm:
                        return info
        except (discord.Forbidden, discord.HTTPException) as exc:
            LOGGER.warning("Failed to read history in #%s: %s", channel.name, exc)
        return None

    async def find_ticket_opener(self, channel: discord.TextChannel) -> discord.Member | None:
        try:
            async for msg in channel.history(limit=25, oldest_first=True):
                if msg.mentions:
                    member = channel.guild.get_member(msg.mentions[0].id)
                    if member:
                        return member
                if msg.author and not msg.author.bot:
                    return msg.author
        except (discord.Forbidden, discord.HTTPException) as exc:
            LOGGER.warning("Failed to resolve opener in #%s: %s", channel.name, exc)
        return None

    async def rename_ticket(self, channel: discord.TextChannel, details: dict[str, str], opener: discord.abc.User):
        new_name = legacy_ticket_name(details, opener.name)
        if channel.name == new_name:
            return
        old_name = channel.name
        try:
            await self.bot.channel_renames.rename(channel, new_name, reason="Rename support ticket")
        except discord.Forbidden:
            LOGGER.warning("Missing permissions to rename #%s", old_name)
        except discord.HTTPException as exc:
            LOGGER.warning("HTTP error renaming #%s: %s", old_name, exc)

    async def process_ticket_channel(self, channel: discord.TextChannel, *, explain: str):
        LOGGER.debug("Processing #%s (%s)", channel.name, explain)
        if channel.category_id != SUPPORT_TICKET_CATEGORY:
            return
        if not channel.name.startswith(TICKET_BASE_PREFIX):
            return

        details = await self.detect_ticket_type(channel)
        if not details:
            return

        opener = await self.find_ticket_opener(channel)
        if not opener:
            return

        await self.rename_ticket(channel, details, opener)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        if not isinstance(channel, discord.TextChannel):
            return
        if channel.category_id != SUPPORT_TICKET_CATEGORY:
            return
        if channel.name.startswith(SUPPORT_TICKET_ORDER):
            await self.organize_support_tickets()
            return
        if not channel.name.startswith(TICKET_BASE_PREFIX):
            return

        for attempt in range(1, SCAN_RETRY_COUNT + 1):
            await asyncio.sleep(SCAN_RETRY_DELAY_SECONDS)
            await self.process_ticket_channel(channel, explain=f"create attempt {attempt}")
            if not channel.name.startswith(TICKET_BASE_PREFIX):
                break

    async def scan_existing_tickets(self):
        await self.bot.wait_until_ready()
        await sync_panels(self)
        await self.recover_ticket_closures()
        await self.resume_panel_intake()
        try:
            for guild in self.bot.guilds:
                category = discord.utils.get(guild.categories, id=SUPPORT_TICKET_CATEGORY)
                if not category:
                    continue
                for channel in list(category.channels):
                    if isinstance(channel, discord.TextChannel) and channel.name.startswith(TICKET_BASE_PREFIX):
                        await self.process_ticket_channel(channel, explain="startup scan")
                        await asyncio.sleep(STARTUP_SCAN_DELAY_SECONDS)
        except (discord.Forbidden, discord.HTTPException, RuntimeError):
            LOGGER.exception("Startup scan failed")
