"""The rest of a request, picked up once its Confirm card has run."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import discord


class ContinuationMessage:
    """Stands in for a new message from the asker: the finished card gives it an ID and a place to reply."""

    attachments: tuple[Any, ...] = ()
    embeds: tuple[Any, ...] = ()
    stickers: tuple[Any, ...] = ()

    def __init__(self, source, card, content: str):
        # The member's own message, also when one continuation leads to another.
        self.origin = getattr(source, "origin", source)
        self.card = card
        self.id = card.id
        self.content = content
        self.created_at = datetime.now(timezone.utc)
        self.reference = discord.MessageReference(
            message_id=self.origin.id, channel_id=self.origin.channel.id, guild_id=self.origin.guild.id,
            fail_if_not_exists=False,
        )
        self.reference.resolved = self.origin

    def __getattr__(self, name):
        return getattr(self.origin, name)

    async def reply(self, content=None, **options):
        return await self.card.reply(content, **options)


def continuation_question(remaining: str) -> str:
    return f"(Automatic: the Confirm card ran. Do what is left of this member's request: {remaining})"


def asked_since(conversation, member_id: int, request_id: int) -> bool:
    """True when this member has had a newer request answered in the conversation."""
    return any(turn.record is not None and turn.record.member_id == member_id
               and turn.record.request_message_id > request_id for turn in conversation.turns)
