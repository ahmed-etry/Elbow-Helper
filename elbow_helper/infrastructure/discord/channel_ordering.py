"""Publish ticket order without moving other channels in the category."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import discord


def _positions(
    channels: list[discord.TextChannel],
    tickets: list[discord.TextChannel],
    sort_key: Callable[[discord.TextChannel], Any],
    *,
    pending: bool,
) -> list[dict[str, int]]:
    """Reuse the ticket slots in Discord's (position, id) order, resolving ties."""
    desired = sorted(tickets, key=sort_key)
    if not pending and tickets == desired:
        return []

    movable = {ticket.id for ticket in tickets}
    fixed = {channel.position for channel in channels if channel.id not in movable}
    positions = []
    previous = -1
    for slot, ticket in zip(tickets, desired):
        position = max(previous + 1, slot.position)
        while position != slot.position and position in fixed:
            position += 1
        previous = position
        # A previous request may still be moving a ticket that looks correct.
        if pending or ticket.position != position:
            positions.append({"id": ticket.id, "position": position})
    return positions


async def reorder_ticket_channels(
    category: discord.CategoryChannel,
    bot,
    *,
    is_ticket: Callable[[discord.TextChannel], bool],
    sort_key: Callable[[discord.TextChannel], Any],
    reason: str,
    warn: Callable[..., None],
    clear: Callable[..., None],
) -> None:
    """Coalesce changes for this category and send one position-only update."""
    guild = category.guild
    group = (category.id, "text")
    pending = bot.publishing.order_pending(guild.id, group)
    tickets = [channel for channel in category.text_channels if is_ticket(channel)]
    desired = sorted(tickets, key=sort_key)
    if not pending and tickets == desired:
        return

    async def apply_order() -> bool:
        me = guild.me
        if me is None and bot.user:
            me = guild.get_member(bot.user.id)
        if me is None and bot.user:
            try:
                me = await guild.fetch_member(bot.user.id)
            except discord.HTTPException as error:
                warn("member_resolve", "Skipping ticket reorder: unable to resolve bot member object: %s", error)
                return False
        if me is None:
            warn("member_missing", "Skipping ticket reorder: bot member object unavailable.")
            return False
        clear("member_resolve", "member_missing")

        # A channel can be closed or moved while this order waits in the queue.
        channels = category.text_channels
        movable = []
        blocked = []
        for channel in channels:
            if not is_ticket(channel):
                continue
            permissions = channel.permissions_for(me)
            if permissions.manage_channels and permissions.view_channel:
                movable.append(channel)
            else:
                blocked.append(channel.id)
        if blocked:
            warn("permissions", "%s: missing permissions for tickets %s", reason, blocked)
        else:
            clear("permissions")

        positions = _positions(channels, movable, sort_key, pending=pending)
        if positions:
            # Individual move() calls would each rebuild the whole category from
            # cached positions before Discord has confirmed the preceding move.
            await bot.http.bulk_channel_update(guild.id, positions, reason=reason)
        return not blocked

    order = tuple(ticket.id for ticket in desired)
    await bot.publishing.reorder(guild.id, group, order, apply_order)
