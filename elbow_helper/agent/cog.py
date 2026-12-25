"""Mention-driven Discord surface for the agent."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import logging
import sqlite3
import time
from weakref import WeakValueDictionary

import discord
from discord.ext import commands

from elbow_helper.configuration.guild import GUILD_ID

from .conversation.continuation import ContinuationMessage, asked_since, continuation_question
from .conversation.preparation import ConversationContextMixin
from .conversation.turns import AgentTurnMixin
from elbow_helper.agent.conversation.delivery import AgentDeliveryMixin, AgentDeliveryUnknown
from elbow_helper.agent.conversation.status import request_status
from elbow_helper.agent.safety.access import AgentAccessLost, require_evidence_access
from elbow_helper.agent.safety.access import has_agent_entry_access
from elbow_helper.agent.safety.access import require_access
from .conversation.state import Conversation, ConversationStore
from elbow_helper.agent.conversation.text import message_text
from elbow_helper.agent.engine.models import AgentRequestContext, AgentIdentity, ChannelReactions
from elbow_helper.agent.conversation.identity import agent_identity, member_identity
from .conversation.wording import FAILURE_MESSAGE, OUT_OF_CREDIT_MESSAGE
from .engine.tool_call import AgentOutOfCreditError, AgentUnavailableError
from .loop import LoopService
from .discord_actions.gifs import GIF_CONTEXT_MESSAGES, channel_gif_history
from .discord_actions.gif_library import channel_gif_urls, own_message_text
from .discord_actions.reactions import channel_reaction_history, reaction_key
from .discord_actions.reaction_pacing import channel_combo_history
from .conversation.transcripts import TranscriptArchive
from .conversation.persistence import ConversationPersistence
from elbow_helper.agent.reads.cache import ReadCache


LOGGER = logging.getLogger(__name__)
LOCAL_CONTEXT_MESSAGES = 8
LOCAL_MESSAGE_CHARACTER_LIMIT = 1_200
AGENT_REQUEST_TIMEOUT_SECONDS = 480.0
AGENT_QUEUE_WAIT_TIMEOUT_SECONDS = 120.0
AGENT_CONCURRENCY = 4
MAX_PENDING_REQUESTS = 64


class AgentCog(AgentTurnMixin, ConversationContextMixin, AgentDeliveryMixin, commands.Cog):
    """Answer eligible mentions and run confirmed member requests."""

    def __init__(
        self,
        bot: commands.Bot,
        *,
        account_links,
        message_search,
        thread_discovery=None,
        roster_queries,
        cwl_queries=None,
        war_queries=None,
        transfer_queries=None,
        hibernation_queries=None,
        support_queries=None,
        recruitment_queries=None,
        examination_queries=None,
        achievement_queries=None,
        event_queries=None,
        member_lifecycle_queries=None,
        clan_reporting_queries=None,
        role_connection_queries=None,
        knowledge_store=None,
        stored_data,
        research_jobs=None,
        research_runner=None,
        action_runner=None,
        action_repository=None,
        meme_usage_repository=None,
        transcript_archive: TranscriptArchive | None = None,
        persistence: ConversationPersistence | None = None,
    ):
        self.bot = bot
        self.account_links = account_links
        self.message_search = message_search
        self.thread_discovery = thread_discovery
        self.roster_queries = roster_queries
        self.cwl_queries = cwl_queries
        self.war_queries = war_queries
        self.transfer_queries = transfer_queries
        self.hibernation_queries = hibernation_queries
        self.support_queries = support_queries
        self.recruitment_queries = recruitment_queries
        self.examination_queries = examination_queries
        self.achievement_queries = achievement_queries
        self.event_queries = event_queries
        self.member_lifecycle_queries = member_lifecycle_queries
        self.clan_reporting_queries = clan_reporting_queries
        self.role_connection_queries = role_connection_queries
        self.knowledge_store = knowledge_store
        self.research_jobs = research_jobs
        self.research_runner = research_runner
        self.action_runner = action_runner
        self.scheduled_runner = None
        if self.action_runner is not None:
            self.action_runner.on_finish = self._record_action_outcome
            self.action_runner.on_unconfirmed = self._record_unconfirmed
        self.action_repository = action_repository
        self.meme_usage_repository = meme_usage_repository
        self.transcript_archive = transcript_archive
        self.persistence = persistence
        self._cleanup_task: asyncio.Task | None = None
        self.service = LoopService(bot.agent_model, stored_data, transcript_archive=transcript_archive)
        self._conversations = ConversationStore()
        self.read_cache = ReadCache()
        if self.research_runner is not None:
            self.research_runner.read_cache = self.read_cache
        self._member_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._tasks: set[asyncio.Task] = set()
        self._semaphore = asyncio.Semaphore(AGENT_CONCURRENCY)
        self._application_owner: AgentIdentity | None = None
        self._application_owner_loaded = False
        self._channel_reactions: dict[int, ChannelReactions] = {}

    @property
    def application_owner(self) -> AgentIdentity | None:
        return self._application_owner

    async def cog_load(self) -> None:
        await self._load_application_owner()
        if self.persistence is not None:
            await self.persistence.restore(self._conversations, guild_id=GUILD_ID)
        if (
            self.persistence is not None or self.research_jobs is not None
            or self.transcript_archive is not None
        ):
            self._cleanup_task = asyncio.create_task(self._prune_checkpoints())
        if self.research_runner is not None:
            self.research_runner.start()
        if self.action_runner is not None:
            self.action_runner.start()
        if self.scheduled_runner is not None:
            self.scheduled_runner.start()

    async def _load_application_owner(self) -> None:
        if self._application_owner_loaded:
            return
        self._application_owner_loaded = True
        application_info = getattr(self.bot, "application_info", None)
        if not callable(application_info):
            return
        try:
            async with asyncio.timeout(10):
                info = await application_info()
            team = getattr(info, "team", None)
            owner = getattr(team, "owner", None) if team is not None else getattr(info, "owner", None)
            self._application_owner = member_identity(owner)
        except (discord.DiscordException, OSError, TimeoutError):
            LOGGER.warning("Agent application owner identity is unavailable", exc_info=True)

    async def _prune_checkpoints(self) -> None:
        while True:
            await asyncio.sleep(60)
            if self.transcript_archive is not None:
                try:
                    self.transcript_archive.enqueue_debug_prune()
                except Exception:
                    LOGGER.exception("Agent debug transcript expiry failed")
            if self.persistence is not None:
                try:
                    await self.persistence.prune(self._conversations)
                except Exception:
                    LOGGER.exception("Agent checkpoint expiry failed")
            if self.research_jobs is not None:
                try:
                    await asyncio.to_thread(self.research_jobs.prune)
                except Exception:
                    LOGGER.exception("Agent research job expiry failed")
            if self.action_repository is not None:
                try:
                    await asyncio.to_thread(self.action_repository.prune_log)
                except Exception:
                    LOGGER.exception("Agent action log expiry failed")

    async def _run_member_request(self, message, member, question, conversation,
                                  queued_at, *, continues=None):
        member_lock = self._member_locks.setdefault(member.id, asyncio.Lock())
        async with AsyncExitStack() as locks:
            async with asyncio.timeout(AGENT_QUEUE_WAIT_TIMEOUT_SECONDS):
                await locks.enter_async_context(conversation.lock)
                await locks.enter_async_context(member_lock)
                await locks.enter_async_context(self._semaphore)
            request_started_at = time.monotonic()
            async with asyncio.timeout(AGENT_REQUEST_TIMEOUT_SECONDS):
                LOGGER.info(
                    "Agent queue: request=%s invoker=%s wait_ms=%s",
                    message.id, member.id,
                    int((time.monotonic() - queued_at) * 1_000),
                )
                require_access(message.guild, member.id, message.channel)
                reconciled = await self._reconcile_unknown_deliveries(
                    conversation, message.channel,
                )
                if reconciled and self.persistence is not None:
                    try:
                        await self.persistence.save(
                            self._conversations, conversation,
                        )
                    except (
                        OSError, sqlite3.Error, RuntimeError,
                        TypeError, ValueError,
                    ):
                        LOGGER.exception(
                            "Agent delivery reconciliation save failed: request=%s",
                            message.id,
                        )
                if conversation.record_for_request(message.id) is not None:
                    LOGGER.debug("Ignoring already delivered agent request: message=%s", message.id)
                    return
                if continues is not None and asked_since(conversation, member.id, continues):
                    LOGGER.info("Agent continuation dropped for a newer request: request=%s", continues)
                    return
                await self._answer(
                    message, member, question, conversation,
                    deadline_monotonic=request_started_at + AGENT_REQUEST_TIMEOUT_SECONDS,
                )

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        self.read_cache.invalidate_history(payload.channel_id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        self.read_cache.invalidate_history(payload.channel_id)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        self.read_cache.invalidate_history(payload.channel_id)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not self._is_agent_request(message):
            if not await self._restore_persisted_reply(message):
                return
        member = message.author
        if not isinstance(member, discord.Member):
            return
        if not has_agent_entry_access(member):
            return
        question = self._extract_question(message)
        if not question:
            return
        await self._handle_request(message, member, question)

    def _continue_request(self, context, card) -> None:
        """Do what the asker's request still needs now that its Confirm card has run."""
        conversation = self._conversations.get(context.conversation_root_id)
        if conversation is None:
            return
        source = context.source_message
        question = continuation_question(context.state.after_confirm)
        LOGGER.info("Agent request continues after Confirm: request=%s card=%s", source.id, card.id)
        # The request holds its own task from its first step to its last.
        asyncio.create_task(self._handle_request(
            ContinuationMessage(source, card, question), context.member, question,
            conversation=conversation, continues=source.id,
        ))

    async def _handle_request(self, message, member, question, *, conversation=None, continues=None) -> None:
        if len(self._tasks) >= MAX_PENDING_REQUESTS:
            await self._send_failure(message, "I'm handling several requests. Please try again shortly.")
            return
        task = asyncio.current_task()
        self._tasks.add(task)
        queued_at = time.monotonic()
        try:
            if conversation is None:
                conversation = self._reply_conversation(message) or self._conversations.create(
                    message.guild.id, message.channel.id, message.id,
                )
            conversation.pending += 1
            await self._run_member_request(
                message, member, question, conversation, queued_at, continues=continues,
            )
        except AgentAccessLost as error:
            self._archive_request_failure(message.id, str(error), "access_lost")
            LOGGER.warning(
                "Agent access lost: request=%s invoker=%s channel=%s error=%s",
                message.id, member.id, message.channel.id, error,
            )
            try:
                require_access(message.guild, member.id, message.channel)
            except AgentAccessLost:
                pass
            else:
                await self._send_failure(message, "You no longer have access to this request here.")
        except AgentDeliveryUnknown as error:
            self._archive_request_failure(message.id, str(error), "delivery_unknown")
            LOGGER.warning(
                "Agent delivery outcome unknown: request=%s invoker=%s",
                message.id, member.id,
            )
        except TimeoutError:
            self._archive_request_failure(message.id, "Agent request timed out", "timeout")
            LOGGER.warning(
                "Agent request timed out: request=%s invoker=%s channel=%s elapsed_ms=%s",
                message.id, member.id, message.channel.id,
                int((time.monotonic() - queued_at) * 1_000),
            )
            await self._send_failure(message, "That request ran out of time.")
        except asyncio.CancelledError:
            self._archive_request_failure(message.id, "Agent request cancelled", "cancelled")
            LOGGER.warning(
                "Agent request cancelled: request=%s invoker=%s channel=%s elapsed_ms=%s",
                message.id, member.id, message.channel.id,
                int((time.monotonic() - queued_at) * 1_000),
            )
            raise
        except Exception as error:
            self._archive_request_failure(message.id, f"{type(error).__name__}: {error}", "failed")
            # This is the Discord event boundary: unexpected failures need the
            # same reply as known failures, without restarting paid generation.
            LOGGER.exception(
                "Agent request failed: request=%s invoker=%s channel=%s",
                message.id, member.id, message.channel.id,
            )
            await self._send_failure(message, "That request stopped before I could finish.")
        finally:
            if conversation is not None:
                conversation.pending -= 1
            self._tasks.discard(task)

    def _archive_request_failure(self, request_id, error, terminal_cause):
        if self.transcript_archive is not None:
            self.transcript_archive.enqueue_write(self.transcript_archive.record_request_failure,
                request_id=request_id, error=error, terminal_cause=terminal_cause)

    def cog_unload(self):
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
        if self.research_runner is not None:
            self.research_runner.cancel()
        if self.action_runner is not None:
            self.action_runner.cancel()
        if self.scheduled_runner is not None:
            self.scheduled_runner.cancel()
        for task in tuple(self._tasks):
            task.cancel()


    def _is_agent_request(self, message: discord.Message) -> bool:
        bot_user = self.bot.user
        return bool(
            bot_user is not None
            and message.guild is not None
            and message.guild.id == GUILD_ID
            and not message.author.bot
            and not getattr(message, "webhook_id", None)
            and (bot_user.id in message.raw_mentions or self._reply_conversation(message) is not None)
        )

    def _reply_conversation(self, message: discord.Message) -> Conversation | None:
        reference = getattr(message, "reference", None)
        if reference is None or reference.channel_id not in (None, message.channel.id):
            return None
        return self._conversations.find(message.guild.id, message.channel.id, reference.message_id)

    async def _restore_persisted_reply(self, message: discord.Message) -> bool:
        if self.persistence is None or message.guild is None:
            return False
        bot_user = self.bot.user
        reference = getattr(message, "reference", None)
        if (
            bot_user is None
            or message.guild.id != GUILD_ID
            or getattr(message.author, "bot", True)
            or getattr(message, "webhook_id", None)
            or reference is None
            or reference.message_id is None
            or reference.channel_id not in (None, message.channel.id)
            or not has_agent_entry_access(message.author)
        ):
            return False
        try:
            conversation = await self.persistence.restore_reply(
                self._conversations, guild_id=message.guild.id,
                channel_id=message.channel.id, reply_id=reference.message_id,
            )
        except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError):
            LOGGER.exception(
                "Agent reply checkpoint lookup failed: reply=%s",
                reference.message_id,
            )
            return False
        return conversation is not None

    def _extract_question(self, message: discord.Message) -> str:
        bot_user = self.bot.user
        if bot_user is None:
            return ""
        mention_forms = (f'<@{bot_user.id}>', f'<@!{bot_user.id}>')
        content = message.content or ""
        remaining = content
        for mention in mention_forms:
            remaining = remaining.replace(mention, '')
        if not remaining.strip():
            from .files.gif_media import has_image_content
            if has_image_content(message):
                return "Respond to the image, sticker or GIF in this message."
            identity = agent_identity(self.bot, getattr(message, "guild", None))
            return f"@{identity.display_name}" if identity is not None else ""
        identity = agent_identity(self.bot, getattr(message, "guild", None))
        if identity is None:
            return content.strip()
        for mention in mention_forms:
            content = content.replace(mention, f'@{identity.display_name}')
        return content.strip()


    async def _answer(
        self,
        message: discord.Message,
        member: discord.Member,
        question: str,
        conversation: Conversation,
        *,
        deadline_monotonic: float | None = None,
    ) -> None:
        member = require_access(message.guild, member.id, message.channel)
        reply_activity = AsyncExitStack()
        try:
            status = await reply_activity.enter_async_context(request_status(self.bot, message))
            context, root_id = self._request_context(
                message, member, None, conversation, deadline_monotonic,
            )
            from elbow_helper.agent.safety.disclosure import request_scope
            await request_scope(context)
            referenced = await self._resolve_referenced_message(message)
            context = replace(context, attachment_sources=tuple(
                item for item in (message, referenced) if item is not None
            ))
            context = replace(context, stop_typing=reply_activity.aclose, show_lookup=status.show_lookup)
            context.state.request_text = question
            await self._load_authorized_reports(conversation, context)
            await self._check_sources(context)
            if self.transcript_archive is not None:
                try:
                    self.transcript_archive.enqueue_write(
                        self.transcript_archive.record_request, message_id=message.id,
                        guild_id=message.guild.id, channel_id=message.channel.id,
                        root_message_id=root_id, member_id=member.id, created_at=message.created_at.isoformat(),
                        content=message.content,
                        replied_to_message_id=getattr(message.reference, "message_id", None),
                        attachment_names=tuple(item.filename for item in getattr(message, "attachments", ())),
                    )
                except Exception:
                    LOGGER.exception("Agent transcript request enqueue failed: request=%s", message.id)
            # Prepares channel pacing and local messages on the context; the loop reads no nearby chat text.
            local_context = await self._build_local_context(message, referenced, conversation, context=context)

            response = await self.service.answer(question=question, context=context)
            require_access(message.guild, member.id, message.channel)
            await self._check_sources(context)
            delivery = context.state.reply_delivery.delivery
            try:
                if delivery.message_ids and not context.state.proposed_changes:
                    pass
                else:
                    await self.send_response(
                        message, response, referenced, context.state.attachments, conversation,
                        delivery=delivery, context=context,
                    )
            finally:
                # Delivery is terminal even when it leaves requester controls.
                # Persistence can take time; it must not keep refreshing typing.
                await reply_activity.aclose()
                await self._record_turn(
                    message, member, question, response, local_context,
                    context, delivery, conversation,
                )
        except AgentAccessLost:
            raise
        except AgentUnavailableError as error:
            LOGGER.warning(
                "Agent unavailable: request=%s invoker=%s channel=%s error=%s",
                message.id,
                member.id,
                message.channel.id,
                error,
            )
            await reply_activity.aclose()
            await self._send_failure(
                message, OUT_OF_CREDIT_MESSAGE if isinstance(error, AgentOutOfCreditError) else FAILURE_MESSAGE)
        finally:
            await reply_activity.aclose()

    @staticmethod
    async def _check_sources(context: AgentRequestContext) -> None:
        await require_evidence_access(context)

    async def _build_local_context(
        self,
        message: discord.Message,
        referenced: discord.Message | None,
        conversation: Conversation | None = None,
        *, context: AgentRequestContext | None = None,
    ) -> str:
        recent: list[discord.Message] = []
        if context is not None:
            context.state.channel_reactions = self._channel_reactions.setdefault(
                message.channel.id, ChannelReactions(emojis=None),
            )
        try:
            if context is not None:
                # Pacing spans conversations without exposing their text to the
                # model. Always inspect the current channel, even for old replies.
                channel_recent = [item async for item in message.channel.history(
                    limit=GIF_CONTEXT_MESSAGES, before=message, oldest_first=False,
                )]
                channel_recent.reverse()
                bot_id = getattr(getattr(self.bot, "user", None), "id", None)
                context.state.channel_bot_gifs = channel_gif_history(channel_recent, bot_id)
                context.state.channel_gif_urls = channel_gif_urls([
                    item for item in channel_recent if item.author.id == bot_id
                ])
                channel = context.state.channel_reactions
                async with channel.lock:
                    reaction_message_id, emojis = channel_reaction_history(channel_recent)
                    if channel.emojis is None or reaction_message_id > channel.message_id:
                        channel.emojis = emojis
                        channel.message_id = reaction_message_id
                    recent_reactions = []
                    seen_reactions = set()
                    for emoji in (*channel.emojis, *(
                        str(reaction.emoji)
                        for item in reversed(channel_recent)
                        for reaction in getattr(item, "reactions", ())
                        if getattr(reaction, "me", False)
                    )):
                        key = reaction_key(emoji)
                        if key not in seen_reactions:
                            seen_reactions.add(key)
                            recent_reactions.append(emoji)
                            if len(recent_reactions) == 10:
                                break
                    context.state.recent_channel_reactions = tuple(recent_reactions)
                    context.state.channel_bot_combos = channel_combo_history(
                        channel_recent, bot_id, last_combo_message_id=channel.combo_message_id,
                    )
                    context.state.reaction_combo_revision = channel.combo_revision
                recent = channel_recent[-LOCAL_CONTEXT_MESSAGES:]
            if context is None or referenced is not None:
                anchor = referenced if referenced is not None else message
                recent = [
                    item
                    async for item in message.channel.history(
                        limit=LOCAL_CONTEXT_MESSAGES,
                        before=anchor,
                        oldest_first=False,
                    )
                ]
                recent.reverse()
            if referenced is not None:
                recent = [item for item in recent if item.id != referenced.id]
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.debug(
                "Could not load local agent context: channel=%s",
                message.channel.id,
                exc_info=True,
            )

        identity = agent_identity(self.bot, getattr(message, "guild", None))

        def include(item: discord.Message) -> bool:
            guild = getattr(message, "guild", None)
            owner = (self._conversations.find_message(guild.id, message.channel.id, item.id)
                     if guild is not None else None)
            if owner is not None:
                return owner is conversation
            bot_id = getattr(getattr(self.bot, "user", None), "id", None)
            is_request = bot_id is not None and bot_id in getattr(item, "raw_mentions", ())
            is_agent_reply = bot_id is not None and item.author.id == bot_id
            reference = getattr(item, "reference", None)
            reply_owner = (
                self._conversations.find(guild.id, message.channel.id, reference.message_id)
                if guild is not None and reference is not None
                and reference.channel_id in (None, message.channel.id) else None
            )
            if reply_owner is not None:
                return reply_owner is conversation
            resolved_author = getattr(getattr(reference, "resolved", None), "author", None)
            replies_to_agent = bot_id is not None and getattr(resolved_author, "id", None) == bot_id
            return not (is_request or is_agent_reply or replies_to_agent)

        visible = [item for item in recent if include(item)]
        if context is not None:
            # Keep the same bounded text the model sees, with trusted IDs and
            # links from Discord rather than parsing user-controlled prose.
            context.state.local_messages = [
                _local_message_record(item, identity=identity)
                for item in (*visible, *((referenced,) if referenced is not None else ()))
            ]
            context.state.source_channels.add(message.channel.id)
        lines = [
            "Immediate channel conversation (oldest to newest):",
            *(_render_local_message(item, identity=identity) for item in visible),
        ]
        if referenced is not None:
            lines.extend(
                (
                    "Message directly replied to by the asker:",
                    _render_local_message(referenced, identity=identity),
                )
            )
        targets = [
            target
            for target in message.mentions
            if self.bot.user is None or target.id != self.bot.user.id
        ]
        if targets:
            lines.append("Members explicitly mentioned by the asker:")
            lines.extend(
                f"- {target.display_name} (member_id={target.id}, mention={target.mention})"
                for target in targets
            )
        return "\n".join(line for line in lines if line).strip()

    async def _resolve_referenced_message(
        self,
        message: discord.Message,
    ) -> discord.Message | None:
        reference = message.reference
        if reference is None or reference.message_id is None:
            return None
        if (
            reference.channel_id is not None
            and reference.channel_id != message.channel.id
        ):
            return None
        if isinstance(reference.resolved, discord.Message):
            resolved = reference.resolved
            if (
                getattr(getattr(resolved, "guild", None), "id", None) == message.guild.id
                and getattr(getattr(resolved, "channel", None), "id", None) == message.channel.id
            ):
                return resolved
            return None
        try:
            return await message.channel.fetch_message(reference.message_id)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            return None


def _local_message_record(
    message: discord.Message, *, identity: AgentIdentity | None = None,
) -> dict:
    own = identity is not None and message.author.id == identity.member_id
    content = (own_message_text(message, identity=identity) if own
               else message_text(message, identity=identity))
    if len(content) > LOCAL_MESSAGE_CHARACTER_LIMIT:
        content = f"{content[: LOCAL_MESSAGE_CHARACTER_LIMIT - 3]}..."
    return {"message_id": message.id, "author_id": message.author.id,
            "author": message.author.display_name, "content": content or "[no text]",
            "source": message.jump_url, "timestamp": message.created_at.isoformat()}


def _render_local_message(
    message: discord.Message, *, identity: AgentIdentity | None = None,
) -> str:
    row = _local_message_record(message, identity=identity)
    author_type = ("you" if identity is not None and message.author.id == identity.member_id
                   else "bot" if message.author.bot else "member")
    return (
        f"- {message.author.display_name} ({author_type}, member_id={message.author.id}, "
        f"message_id={message.id}, timestamp={message.created_at.isoformat()}, "
        f"source={message.jump_url}): {row['content']}"
    )
