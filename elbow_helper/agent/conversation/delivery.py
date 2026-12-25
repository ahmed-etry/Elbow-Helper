"""Discord reply delivery, nonce reconciliation, and transcript acknowledgement."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
import sqlite3
from dataclasses import replace

import discord

from elbow_helper.agent.safety.access import AgentAccessLost, require_access, require_evidence_access, assert_answer_scope
from elbow_helper.agent.safety.disclosure import log_scope
from elbow_helper.agent.knowledge.answers import private_check_offered
from elbow_helper.agent.conversation.wording import AGENT_PRIVATE_OFFER, ACTION_PREVIEW_HEADER, FAILURE_MESSAGE, LONG_REPLY_FILENAME
from elbow_helper.agent.conversation.wording import ACTION_NOT_PREPARED, ACTION_PRIVATE_ANSWER, ACTION_PRIVATE_NOTE, ACTION_UNAVAILABLE, AGENT_ANSWER_UNFINISHED, AGENT_PLAN_UNFINISHED, AGENT_RESEARCH_UNFINISHED, AI_BANTER_NOTICE, AI_NOTICE
from elbow_helper.agent.conversation.state import Conversation
from elbow_helper.agent.engine.models import AgentAttachment, AgentDelivery, AgentRequestContext
from elbow_helper.agent.engine.social_reply import SOCIAL_REPLY_NAME

from elbow_helper.agent.actions.private_view import PrivateResultView
from elbow_helper.agent.actions.answer_view import PrivateAnswerView
from elbow_helper.agent.actions.preview import CONFIRMATION_TIMEOUT, ConfirmationView
from elbow_helper.agent.actions.preview import preview_text
from elbow_helper.agent.actions.details import prepare_preview
from elbow_helper.agent.files.delivery import (
    add_spreadsheet_downloads, attachment_files, publish_spreadsheet, spreadsheet_links,
    spreadsheet_response,
)
from elbow_helper.agent.files.gif_media import URLS
from elbow_helper.agent.discord_actions.reply_targets import answer_reply_target
from elbow_helper.agent.discord_actions.reactions import render_server_emojis
from elbow_helper.agent.discord_actions.gif_library import upload_limit
from elbow_helper.agent.discord_actions.meme_usage import record_delivered_meme, usage_repository
from elbow_helper.agent.discord_actions.message_parts import image_attachment
from elbow_helper.agent.discord_actions.messages import post_mentions
from elbow_helper.agent.conversation.text import DISCORD_MESSAGE_LIMIT, discord_text
from elbow_helper.agent.conversation.text import chunk_response as _chunk_response

LOGGER = logging.getLogger(__name__)
MAX_RESPONSE_CHARACTERS = 12_000
AI_NOTICE_INTERVAL = 5
_USER_MENTION = re.compile(r"<@!?(\d+)>")


def _log_visibility(message, context, visibility, reason, *, controls=()):
    requester = getattr(context, "member", None) or getattr(message, "author", None)
    LOGGER.info(
        "Agent answer visibility: request=%s requester=%s channel=%s visibility=%s "
        "reason=%s sources=%s levels=%s controls=%s",
        getattr(message, "id", None), getattr(requester, "id", None),
        getattr(getattr(message, "channel", None), "id", None), visibility, reason,
        sorted(context.state.source_channels), sorted(context.state.required_access), controls,
    )


class AgentDeliveryUnknown(RuntimeError):
    """Discord may have accepted a send whose response was not observed."""


class AgentDeliveryMixin:
    """Agent delivery; owns no conversation or provider lifecycle."""

    async def send_post_reply(self, message, text, referenced, context, conversation):
        delivery = context.state.reply_delivery.delivery
        answer_context = replace(context, state=replace(
            context.state, proposed_changes=[], preview_reply=None, outcomes=[],
            research_answer_completed=False,
        ))
        first = len(delivery.message_ids)
        # Only the GIF tool's choice posts as a GIF; quoted links stay in the text.
        gif = context.state.gif_url
        seed = message.id + 1_000_000 + len(context.state.reply_delivery.posts)
        await assert_answer_scope(context, text)
        if gif in {raw.rstrip(").,>") for raw in URLS.findall(text)}:
            await self._send_gif(
                message, gif, context, conversation, delivery, nonce_seed=seed,
            )
        elif text.strip():
            await self._send_response(
                message, text, referenced, conversation=conversation,
                delivery=delivery, context=answer_context,
                _nonce_seed=seed, _post_mentions=True,
                _ai_notice=False,
            )
        identifiers = delivery.message_ids[first:]
        if context.action_repository is not None:
            for identifier in identifiers:
                await asyncio.to_thread(
                    context.action_repository.record_message,
                    message_id=identifier, guild_id=context.guild.id,
                    channel_id=message.channel.id, requester_id=context.member.id,
                )
        return {"message_ids": identifiers, "channel_id": message.channel.id}

    async def send_response(self, message, response, referenced, attachments=(), conversation=None,
                            *, delivery=None, context=None, **options):
        if context is not None and not response and (
                context.state.member_limit_refused or context.state.stays_quiet):
            if context.stop_typing is not None:
                await context.stop_typing()
            return
        active = delivery or AgentDelivery()
        gif = context.state.gif_url if context is not None else None
        media = context.state.gif_attachment if context is not None else None
        if gif:
            context.state.gif_fallback_text = _without_reply_gif(response, gif) or context.state.gif_fallback_text
        if gif and media is not None and len(media.data) > upload_limit(context):
            LOGGER.warning("Skipping agent GIF library file %s: Discord upload limit changed", media.filename)
            gif = context.state.gif_url = None
            context.state.gif_attachment = None
            response = context.state.gif_fallback_text
        if gif and context.state.gif_with_line:
            active.complete = False
            await self._send_response(
                message, context.state.gif_fallback_text, referenced, attachments, conversation,
                delivery=active, context=context, _following_gif=gif, **options,
            )
            return
        if gif:
            active.complete = False
            await assert_answer_scope(context, context.state.gif_fallback_text)
            try:
                await self._send_gif(message, gif, context, conversation, active,
                                     nonce_seed=options.get("_nonce_seed"))
            except discord.HTTPException:
                # An uncertain send is raised as AgentDeliveryUnknown and must
                # never trigger a second visible response.
                if active.message_ids:
                    raise
                context.state.gif_url = context.state.gif_attachment = None
                response = context.state.gif_fallback_text
            else:
                if context.state.proposed_changes:
                    active.complete = False
                    await self._send_response(message, "", referenced, conversation=conversation,
                                              delivery=active, context=context, **options)
                return
        await self._send_response(message, response, referenced, attachments, conversation,
                                  delivery=active, context=context, **options)

    async def _send_gif(self, message, url, context, conversation, delivery, *, nonce_seed=None,
                        follows_line=False):
        if context.stop_typing is not None:
            await context.stop_typing()
        await require_evidence_access(context)
        delivery.complete = False
        channel = message.channel
        target = None
        if not follows_line and not delivery.message_ids:
            target = await answer_reply_target(context, channel)
        sender = (target.reply if target is not None else
                  channel.send if follows_line or delivery.message_ids else message.reply)
        ping_author = bool(target is not None and context.state.ping_author)
        if not follows_line:
            delivery.generated_parts.append(url)
        media = context.state.gif_attachment if url == context.state.gif_url else None
        file = discord.File(io.BytesIO(media.data), filename=media.filename) if media is not None else None
        nonce_seed = nonce_seed or message.id
        try:
            sent = await self._send_delivery_part(
                sender, channel, _delivery_nonce(nonce_seed, 2_000_001),
                delivery, None if file else url,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, users=False, replied_user=ping_author),
                **({"mention_author": True} if ping_author else {}),
                **({"file": file} if file else {}),
            )
        finally:
            if file is not None:
                file.close()
                file.fp.close()
        await self._record_gif_part(message, conversation, delivery, sent, url,
                                    attachment_names=(media.filename,) if file else ())
        if context.state.social_reply_completed:
            LOGGER.info("Agent GIF delivered: request=%s item=%s gif_with_line=%s choice=%s",
                        message.id, context.state.gif_item_id, follows_line, context.state.gif_choice)
        await record_delivered_meme(usage_repository(context), guild_id=context.guild.id,
            channel_id=channel.id, url=url,
            item_id=context.state.gif_item_id if url == context.state.gif_url else None)
        delivery.complete = True

    async def _record_gif_part(self, message, conversation, delivery, sent, part, *, attachment_names=()):
        delivery.record(sent.id, part)
        if conversation is not None:
            self._conversations.register_reply(conversation, sent.id)
        if getattr(message, "archive_reply", True):
            await self._archive_reply(message.id, sent.id, part, attachment_names=attachment_names)

    async def _send_response(
        self,
        message: discord.Message,
        response: str,
        referenced: discord.Message | None,
        attachments: list[AgentAttachment] | tuple[AgentAttachment, ...] = (),
        conversation: Conversation | None = None,
        *,
        delivery: AgentDelivery | None = None,
        context: AgentRequestContext | None = None,
        preview_timeout: float = CONFIRMATION_TIMEOUT,
        mention_requester: bool = False,
        _nonce_seed: int | None = None,
        _post_mentions: bool = False,
        _ai_notice: bool = True,
        _following_gif: str | None = None,
    ) -> None:
        if context is not None and (stop_typing := getattr(context, "stop_typing", None)):
            await stop_typing()
        has_preview = bool(context and context.state.proposed_changes)
        if has_preview:
            previous_preview = preview_text(context.state.proposed_changes)
            if response == previous_preview or response.startswith(previous_preview + "\n\n"):
                response = response[len(previous_preview):].lstrip("\n")
            await prepare_preview(context)
            context.state.preview_reply = preview_text(context.state.proposed_changes)
            context.state.preview_first = False
        has_answer_text = bool(response.strip())
        response = discord_text(response)
        guild = getattr(context, "guild", None) or getattr(message, "guild", None)
        response = render_server_emojis(response, guild)
        if context is not None:
            await assert_answer_scope(context, response)
            if has_preview:
                await assert_answer_scope(context, context.state.preview_reply)
            log_scope(context)
            attachments = await publish_spreadsheet(context, attachments)
            if private_check_offered(context):
                response = "\n\n".join(filter(None, (response, AGENT_PRIVATE_OFFER)))
        response = spreadsheet_response(response, attachments)
        if any(image_attachment(item) for item in attachments):
            response = ""
        allowed_users: dict[int, discord.abc.User] = {
            member.id: member
            for member in message.mentions
            if self.bot.user is None or member.id != self.bot.user.id
        }
        if referenced is not None and not referenced.author.bot:
            allowed_users[referenced.author.id] = referenced.author
        get_member = getattr(getattr(message, "guild", None), "get_member", None)
        if callable(get_member):
            # The model decides who to address; it pings only members it writes as mentions.
            for member_id in dict.fromkeys(int(value) for value in _USER_MENTION.findall(response or "")):
                member = get_member(member_id)
                if member is not None and not getattr(member, "bot", False):
                    allowed_users[member.id] = member
        if mention_requester and not any(image_attachment(item) for item in attachments):
            allowed_users[message.author.id] = message.author
            response = f"<@{message.author.id}> {response}"
        allowed_mentions = discord.AllowedMentions(
            everyone=False,
            roles=False,
            users=list(allowed_users.values()),
            replied_user=False,
        )
        if _post_mentions:
            allowed_mentions = post_mentions(context, {}, response)
        files = attachment_files(attachments)
        if _needs_file(response) or (
                context is not None and context.state.scope_audit.offered
                and len(response) > DISCORD_MESSAGE_LIMIT):
            files.append(discord.File(io.BytesIO(response.encode("utf-8")), filename=LONG_REPLY_FILENAME))
            chunks = [None]
        else:
            chunks = _chunk_response(response)
        if not chunks and (files or any(item.google_link for item in attachments)):
            chunks = [None]
        if has_answer_text and _ai_notice and await self._ai_notice_due(context, response, chunks):
            # Split the original answer first. Never create a message for the notice,
            # move answer text, or change the existing file fallback decision.
            looked_up = any(json.loads(call)["capability"] != SOCIAL_REPLY_NAME
                            for call in context.state.lookup_results)
            suffix = "\n" + (AI_NOTICE if looked_up else AI_BANTER_NOTICE)
            if len(chunks[-1]) + len(suffix) <= DISCORD_MESSAGE_LIMIT:
                chunks[-1] += suffix
                response = response.rstrip() + suffix
        has_answer = bool(chunks or files or any(item.google_link for item in attachments))
        if not has_answer and not has_preview:
            response = "What result do you need?"
            chunks = [response]
        active_delivery = delivery or AgentDelivery()
        active_delivery.generated_parts.extend(
            [response] if chunks == [None] else chunks
        )
        if _following_gif is not None:
            # An unknown line send must reconcile as partial if the GIF was never attempted.
            active_delivery.generated_parts.append(_following_gif)
        try:
            if context is not None:
                await require_evidence_access(context)
            options = {"files": files} if files else {}
            private_view, confirm_view = build_reply_views(
                message, context, getattr(self, "action_runner", None),
                preview_timeout=preview_timeout, private_on_card=not has_answer,
            )
            await self._send_response_parts(
                message, response, chunks, options, private_view, confirm_view,
                allowed_mentions, active_delivery, delivery, context, conversation,
                nonce_seed=_nonce_seed,
                attachments=attachments, following_gif=_following_gif,
            )
        finally:
            for file in files:
                file.close()

    async def _ai_notice_due(self, context, response, chunks):
        if (context is None
                or not chunks or chunks[-1] is None or not response.strip()
                or context.state.proposed_changes or context.state.preview_reply is not None
                or context.private_pass or context.dm_delivery or context.state.scope_audit.offered
                or any(outcome.visibility == "private" for outcome in context.state.outcomes)
                or response in (FAILURE_MESSAGE, AGENT_ANSWER_UNFINISHED,
                                AGENT_PLAN_UNFINISHED, AGENT_RESEARCH_UNFINISHED,
                                ACTION_NOT_PREPARED, ACTION_UNAVAILABLE,
                                ACTION_PRIVATE_NOTE, ACTION_PRIVATE_ANSWER)
                or context.state.provider_failed or context.state.member_limit_refused
                or context.state.gif_url
                or context.state.terminal_cause
                # Keep notices out of follow-up repairs by omitting conversation follow-ups.
                or context.history or context.state.reply_context.get("conversation")
                or context.state.reply_context.get("author", {}).get("member_id", 0)
                   == getattr(getattr(context.guild, "me", None), "id", None)):
            return False
        # An unfinished fence must never swallow the Discord small-text line.
        fence = None
        for line in response.splitlines():
            marker = re.match(r"^[ \t]*(`{3,}|~{3,})(.*)$", line)
            if marker:
                run, rest = marker.groups()
                if fence is None:
                    fence = run
                elif run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                    fence = None
        if fence is not None:
            return False
        archive = getattr(self, "transcript_archive", None)
        if archive is not None:
            try:
                count = await asyncio.to_thread(archive.next_feedback_answer)
            except (OSError, sqlite3.Error):
                LOGGER.exception("Agent notice count save failed")
                return context.state.feedback_lookup_problem
        else:
            # Delivery-only callers may have no agent persistence configured.
            count = getattr(self, "_ai_notice_answers", 0) + 1
            self._ai_notice_answers = count
        return context.state.feedback_lookup_problem or count % AI_NOTICE_INTERVAL == 0

    async def _save_reply_conversation(self, conversation, request_id):
        persistence = getattr(self, "persistence", None)
        if persistence is not None:
            try:
                await persistence.save(self._conversations, conversation)
            except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError):
                LOGGER.exception("Agent checkpoint save failed: request=%s", request_id)

    def _bind_private_answer(self, view, delivery, conversation):
        if not isinstance(view, PrivateAnswerView):
            return

        async def post(answer, attachments, private):
            context = view.context
            destination = context.delivery_channel or context.source_message.channel
            response = spreadsheet_response(
                render_server_emojis(discord_text(answer), context.guild), attachments,
            )
            media_reply = any(image_attachment(item) for item in attachments)
            if media_reply:
                response = ""
            target = view.message
            if target is None:
                raise RuntimeError("Private answer has no public edit target")
            previous = getattr(target, "content", "")
            content = response
            fits = len(content) <= DISCORD_MESSAGE_LIMIT
            files = attachment_files(attachments)
            if not fits:
                files.append(discord.File(io.BytesIO(response.encode("utf-8")), filename=LONG_REPLY_FILENAME))
                content = ""
            original = view.private_view
            public_view = (PrivateResultView(
                view.owner_id, original.parts, original.attachments,
                panels=original.panels, panel_labels=original.panel_labels,
            ) if original is not None else None)
            public_view = spreadsheet_links(public_view, attachments)
            try:
                # Refresh the private evidence immediately before the authorized edit.
                await assert_answer_scope(private, answer)
                require_access(context.guild, view.owner_id, destination)
                edited = await target.edit(
                    content=content, attachments=files, view=public_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                edited = await add_spreadsheet_downloads(edited, public_view, attachments)
            except BaseException:
                if public_view is not None:
                    public_view.stop()
                raise
            finally:
                for file in files:
                    file.close()
            view.message = edited
            if public_view is not None:
                public_view.message = edited
            if getattr(context.source_message, "archive_reply", True):
                await self._archive_reply(
                    context.source_message.id, edited.id, response, previous_content=previous,
                    attachment_names=tuple(file.filename for file in files),
                )
            if conversation is not None:
                async with conversation.lock:
                    conversation.replace_reply_content(context.source_message.id, edited.id, response)
                    await self._save_reply_conversation(conversation, context.source_message.id)
            if target.id in delivery.message_ids:
                index = delivery.message_ids.index(target.id)
                delivery.text_parts[index] = response
            view.stop()

        view.post = post

    async def _send_response_parts(
        self, message, response, chunks, options, private_view, confirm_view,
        allowed_mentions, active_delivery, delivery, context, conversation,
        *, nonce_seed=None, attachments=(), following_gif=None,
    ) -> None:
        gif_part_index = len(active_delivery.generated_parts) - 1
        if confirm_view is not None:
            active_delivery.generated_parts.append(confirm_view.preview)
        self._bind_private_answer(private_view, active_delivery, conversation)
        channel = getattr(message, "channel", None)
        if chunks:
            view = spreadsheet_links(private_view, attachments)
            if view is not None:
                options["view"] = view
            target = await answer_reply_target(context, channel)
            ping_author = bool(target is not None and context.state.ping_author)
            for index, chunk in enumerate(chunks):
                if index and context is not None:
                    await require_evidence_access(context)
                sent = await self._send_delivery_part(
                    (target or message).reply if index == 0 else channel.send,
                    channel, _delivery_nonce(nonce_seed or message.id, index), active_delivery,
                    chunk, allowed_mentions=allowed_mentions.merge(discord.AllowedMentions(
                        replied_user=ping_author and index == 0,
                    )),
                    **({"mention_author": ping_author, **options} if index == 0 else {}),
                )
                await self._record_response_part(
                    message, sent.id, response if chunk is None else chunk, delivery, conversation,
                    attachment_names=tuple(file.filename for file in options.get("files", ()))
                    if index == 0 else (),
                )
                if index == 0:
                    sent = await add_spreadsheet_downloads(sent, view, attachments)
                    if private_view is not None:
                        private_view.message = sent
        if following_gif is not None:
            try:
                await self._send_gif(message, following_gif, context, conversation, active_delivery,
                                     nonce_seed=nonce_seed, follows_line=True)
            except AgentDeliveryUnknown:
                # The line is confirmed. Leave the GIF nonce available for reconciliation.
                LOGGER.warning("Agent follow-up GIF delivery unknown: request=%s", message.id)
                return
            except (AgentAccessLost, discord.HTTPException):
                active_delivery.generated_parts.pop(gif_part_index)
                LOGGER.warning("Agent follow-up GIF was not delivered: request=%s", message.id, exc_info=True)
            active_delivery.complete = confirm_view is None
        if confirm_view is not None:
            try:
                await require_evidence_access(context)
                sent = await self._send_delivery_part(
                    channel.send if chunks or active_delivery.message_ids else message.reply,
                    channel, _delivery_nonce(nonce_seed or message.id, len(chunks)),
                    active_delivery, None, embed=confirm_view.card, view=confirm_view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except BaseException:
                confirm_view.stop()
                raise
            confirm_view.start(sent)
            if confirm_view.private_result is not None:
                confirm_view.private_result.message = sent
            if conversation is not None:
                conversation.register_confirmation(sent.id, confirm_view)
            await self._record_response_part(
                message, sent.id, confirm_view.preview, delivery, conversation, is_answer=False,
            )
        if delivery is not None:
            delivery.complete = True

    async def _record_response_part(self, message, message_id, text, delivery, conversation,
                                    *, attachment_names=(), is_answer=True):
        if delivery is not None:
            delivery.record(message_id, text)
        if conversation is not None:
            self._conversations.register_reply(conversation, message_id)
        if getattr(message, "archive_reply", True):
            await self._archive_reply(
                message.id, message_id, text, attachment_names=attachment_names, is_answer=is_answer,
            )

    async def _send_delivery_part(
        self, sender, channel, nonce: int, delivery: AgentDelivery,
        content: str | None, **kwargs,
    ):
        delivery.attempt(nonce)
        try:
            return await sender(content, nonce=nonce, **kwargs)
        except asyncio.CancelledError:
            delivery.mark_unknown(nonce)
            raise
        except BaseException as error:
            if not _uncertain_delivery_error(error):
                raise
            delivery.mark_unknown(nonce)
            try:
                reconciled = await self._find_delivery_nonce(channel, nonce)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Agent delivery reconciliation failed: nonce=%s", nonce)
                raise AgentDeliveryUnknown(
                    "Discord delivery reconciliation failed"
                ) from error
            if reconciled is not None:
                delivery.reconcile(nonce)
                return reconciled
            raise AgentDeliveryUnknown(
                "Discord delivery could not be reconciled"
            ) from error

    async def _find_delivery_nonce(self, channel, nonce: int):
        history = getattr(channel, "history", None)
        bot_user = self.bot.user
        if not callable(history) or bot_user is None:
            return None
        try:
            async with asyncio.timeout(5):
                async for candidate in history(limit=25):
                    if (
                        getattr(getattr(candidate, "author", None), "id", None)
                        == bot_user.id
                        and str(getattr(candidate, "nonce", "")) == str(nonce)
                    ):
                        return candidate
        except (
            discord.DiscordException, OSError, TimeoutError, TypeError,
        ):
            return None
        return None

    async def _reconcile_unknown_deliveries(
        self, conversation: Conversation, channel,
    ) -> int:
        unknown = [
            turn.record for turn in reversed(conversation.turns)
            if turn.record is not None and turn.record.delivery_unknown
        ][:8]
        reconciled_count = 0
        for record in unknown:
            nonce = record.uncertain_nonce
            if nonce is None:
                continue
            sent = await self._find_delivery_nonce(channel, nonce)
            if sent is None:
                continue
            part_index = len(record.attempted_nonces) - 1
            if record.generated_parts:
                part, total_parts = record.generated_parts[part_index], len(record.generated_parts)
            else:
                part, total_parts = _delivery_part(record.generated_answer, part_index)
            complete = len(record.attempted_nonces) == total_parts
            conversation.reconcile_unknown_delivery(
                request_message_id=record.request_message_id,
                reply_id=sent.id, nonce=nonce, delivered_part=part,
                delivery_complete=complete,
            )
            if (repository := usage_repository(self)) is not None:
                prefix, _, url = part.partition(" ")
                await record_delivered_meme(repository, guild_id=conversation.guild_id,
                                           channel_id=channel.id,
                                           url=url if _USER_MENTION.fullmatch(prefix) else part)
            self._conversations.register_reply(conversation, sent.id)
            await self._archive_reply(
                record.request_message_id, sent.id, part,
                attachment_names=tuple(item.filename for item in getattr(sent, "attachments", ())),
            )
            reconciled_count += 1
        return reconciled_count

    async def _archive_reply(
        self, request_id: int, reply_id: int, content: str,
        *, previous_content: str | None = None,
        attachment_names: tuple[str, ...] | None = None, is_answer: bool = True,
    ) -> None:
        if self.transcript_archive is None:
            return
        try:
            operation = (self.transcript_archive.replace_reply if previous_content is not None
                         else self.transcript_archive.record_reply)
            self.transcript_archive.enqueue_write(operation, message_id=reply_id,
                request_message_id=request_id, content=content,
                **({"previous_content": previous_content, "attachment_names": attachment_names}
                   if previous_content is not None else
                   {"attachment_names": attachment_names or (), "is_answer": is_answer}))
        except Exception:
            # The reply is already visible. Do not send a misleading generation
            # failure or duplicate it because archival failed.
            LOGGER.exception("Agent transcript reply write failed: request=%s reply=%s", request_id, reply_id)

    async def _archive_reply_delivery(self, request_id, reply_id, answer, attachment_names):
        archive = getattr(self, "transcript_archive", None)
        if archive is None:
            return
        try:
            archive.enqueue_write(archive.record_reply_delivery, request_id=request_id,
                                  reply_id=reply_id, answer=answer, attachment_names=attachment_names)
        except Exception:
            LOGGER.exception("Agent transcript reply metadata write failed: request=%s reply=%s", request_id, reply_id)

    @staticmethod
    async def _send_failure(message: discord.Message, text: str = FAILURE_MESSAGE) -> None:
        try:
            await message.reply(
                text,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
                nonce=_delivery_nonce(message.id, 1_000_000),
            )
        except Exception:
            LOGGER.warning(
                "Could not send agent failure response: request=%s channel=%s",
                message.id, message.channel.id, exc_info=True,
            )


def _delivery_part(response: str, part_index: int) -> tuple[str, int]:
    if type(part_index) is not int or part_index < 0:
        raise ValueError("Invalid delivery part index")
    if not response.startswith(ACTION_PREVIEW_HEADER) and _needs_file(response):
        if part_index != 0:
            raise ValueError("Delivery part is outside the generated response")
        return response, 1
    chunks = _chunk_response(response)
    if part_index >= len(chunks):
        raise ValueError("Delivery part is outside the generated response")
    return chunks[part_index], len(chunks)


def _without_reply_gif(text: str, url: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\(" + re.escape(url) + r"\)", r"\1", text)
    text = text.replace("<" + url + ">", "")

    def remove(match):
        value = match.group(0)
        return value[len(url):] if value.rstrip(").,>") == url else value

    return URLS.sub(remove, text).strip()


def _needs_file(response: str) -> bool:
    if len(response) > MAX_RESPONSE_CHARACTERS:
        return True
    chunks = _chunk_response(response)
    open_block = False
    for chunk in chunks[:-1]:
        for _ in re.finditer(r"(?m)^\s*```", chunk):
            open_block = not open_block
        if open_block:
            return True
    return False


def _delivery_nonce(request_message_id: int, part_index: int) -> int:
    if (
        type(request_message_id) is not int or request_message_id <= 0
        or type(part_index) is not int or part_index < 0
    ):
        raise ValueError("Invalid delivery nonce identity")
    digest = hashlib.sha256(
        f"elbow-helper:{request_message_id}:{part_index}".encode("ascii")
    ).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


def _uncertain_delivery_error(error: BaseException) -> bool:
    if isinstance(error, (OSError, TimeoutError)):
        return True
    status = getattr(error, "status", None)
    return (
        isinstance(error, discord.HTTPException)
        and type(status) is int and status >= 500
    )


def build_reply_views(message, context, runner, *, preview_timeout=CONFIRMATION_TIMEOUT,
                      private_on_card=False):
    private_parts = tuple(
        part for outcome in (context.state.outcomes if context else ())
        if outcome.visibility == "private" for part in outcome.private_parts
    )
    private_files = tuple(
        item for outcome in (context.state.outcomes if context else ())
        if outcome.visibility == "private" for item in outcome.attachments
    )
    private_panels = tuple(
        outcome.private_panel for outcome in (context.state.outcomes if context else ())
        if outcome.private_panel is not None
    )
    panel_labels = tuple(
        outcome.command_name for outcome in (context.state.outcomes if context else ())
        if outcome.private_panel is not None
    )
    private_view = (PrivateResultView(
        message.author.id, private_parts, private_files,
        panels=private_panels, panel_labels=panel_labels,
    ) if private_parts or private_files or private_panels else None)
    if context is not None and private_check_offered(context):
        private_view = PrivateAnswerView(context, private_view=private_view)
    if private_view is not None:
        _log_visibility(message, context, "private", "feature_private_result", controls=("view_result",))
    confirm_view = (ConfirmationView(message.author.id,
                                     tuple(context.state.proposed_changes), context,
                                     private_view if private_on_card else None,
                                     runner=runner, timeout=preview_timeout)
                    if context and context.state.proposed_changes else None)
    return private_view, confirm_view
