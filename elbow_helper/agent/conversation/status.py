"""One temporary reply per request, updated as lookups start."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import logging

import discord

from elbow_helper.infrastructure.discord.application_emojis import loading_status
from .typing import reply_typing
from .wording import lookup_group_status, thinking_line


LOGGER = logging.getLogger(__name__)
EDIT_INTERVAL_SECONDS = 2.0
CLOSE_WAIT_SECONDS = 3.0
_workers: set[asyncio.Task] = set()


class RequestStatus:
    def __init__(self, bot, message):
        self.bot = bot
        self.message = message
        self.text = None
        self.changed = asyncio.Event()
        self.closed = asyncio.Event()

    def show_lookup(self, calls, line=None):
        """Show the model's own line, or the fixed label when it wrote none."""
        text = thinking_line(line) or lookup_group_status(calls)
        if text:
            for index, character in enumerate(text):
                if character.isalpha():
                    text = text[:index] + character.upper() + text[index + 1:]
                    break
        if text and text != self.text:
            self.text = text
            self.changed.set()

    async def close(self, worker):
        self.closed.set()
        self.changed.set()
        # A slow Discord call must not hold the answer back. The worker still removes its line.
        await asyncio.wait({worker}, timeout=CLOSE_WAIT_SECONDS)

    async def run(self, stop_typing):
        sent = shown = None
        try:
            while not self.closed.is_set():
                await self.changed.wait()
                self.changed.clear()
                if self.closed.is_set() or self.text == shown:
                    continue
                text = self.text
                content = await loading_status(self.bot, f"**{text}**")
                if self.closed.is_set():
                    break
                if sent is None:
                    sent = await self.message.reply(
                        content, mention_author=False, allowed_mentions=discord.AllowedMentions.none())
                    await stop_typing()
                else:
                    await sent.edit(content=content)
                shown = text
                # Coalesce rapid changes without delaying cleanup when the answer is ready.
                try:
                    async with asyncio.timeout(EDIT_INTERVAL_SECONDS):
                        await self.closed.wait()
                except TimeoutError:
                    pass
        except discord.HTTPException:
            # Usually the member deleted their message. The answer has its own error handling.
            LOGGER.debug("Agent status line not shown: request=%s", self.message.id, exc_info=True)
        except Exception:
            LOGGER.warning("Agent status line failed: request=%s", self.message.id, exc_info=True)
        finally:
            if sent is not None:
                try:
                    await sent.delete()
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    LOGGER.warning("Agent status line could not be removed: request=%s", self.message.id, exc_info=True)


@asynccontextmanager
async def request_status(bot, message):
    async with AsyncExitStack() as typing:
        await typing.enter_async_context(reply_typing(message.channel))
        status = RequestStatus(bot, message)
        worker = asyncio.create_task(status.run(typing.aclose))
        _workers.add(worker)
        worker.add_done_callback(_workers.discard)
        try:
            yield status
        finally:
            await status.close(worker)
