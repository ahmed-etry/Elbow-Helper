"""Request contexts and completed turns retained for a conversation."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import replace

from .state import ConversationRecord, ConversationTurn
from .instructions import WorkingState
from .reply_context import saved_reply
from elbow_helper.agent.engine.models import AgentRequestContext, AgentTurnState
from ..actions.targets import target_links
from ..actions.codec import outcome_reason, outcome_result

LOGGER = logging.getLogger(__name__)


def _sent_files(attachments):
    """The files and spreadsheet links a reply carried, which its text does not mention."""
    return tuple((item.filename, bool(item.google_link)) for item in attachments)


class AgentTurnMixin:
    async def _record_action_outcome(self, context, run, message) -> None:
        await self._append_outcome_turn(context, ConversationTurn(
            text=json.dumps({
                "proposal_request_id": context.source_message.id,
                "action_run_id": run["run_id"],
                "status": run["status"],
                "actions": [self._action_outcome_entry(context, step) for step in run["steps"]],
            }, ensure_ascii=False),
            source_channels=frozenset(context.state.source_channels),
            required_access=frozenset(context.state.required_access),
        ), message)
        if context.state.after_confirm and run["status"] == "completed" and message is not None:
            self._continue_request(context, message)

    @staticmethod
    def _action_outcome_entry(context, step):
        entry = {
            "name": step["action_name"],
            "label": step["action_label"],
            "status": step["status"],
            "target_links": list(dict.fromkeys((
                *target_links(context.guild.id, json.loads(step["values_json"])),
                *target_links(context.guild.id, outcome_result(step.get("outcome_json")))))),
        }
        if (reason := outcome_reason(step.get("outcome_json"))) is not None:
            entry["reason"] = reason
        return entry

    async def _record_unconfirmed(self, view, how) -> None:
        """A Confirm card that was cancelled or expired, so a later request can tell nothing ran."""
        await self._append_outcome_turn(view.context, view.closed_turn(how), None)

    async def _append_outcome_turn(self, context, turn, message) -> None:
        root_id = context.conversation_root_id
        if root_id is None:
            return
        conversation = self._conversations.get(root_id)
        if conversation is None:
            return
        async with conversation.lock:
            conversation.append(turn)
            if message is not None:
                self._conversations.register_reply(conversation, message.id)
            if self.persistence is not None:
                await self.persistence.save(self._conversations, conversation)

    def _request_context(self, message, member, referenced, conversation,
                         deadline_monotonic):
        root_id = (next(key for key, value in self._conversations.entries()
                        if value is conversation) if conversation is not None else None)
        context = AgentRequestContext(
            bot=self.bot,
            guild=message.guild,
            member=member,
            asker_display_name=member.display_name,
            source_message=message,
            account_links=self.account_links,
            message_search=self.message_search,
            thread_discovery=self.thread_discovery,
            state=AgentTurnState(
                source_channels={message.channel.id},
                working=conversation.working if conversation is not None else WorkingState(),
                earlier_pictures=conversation.earlier_pictures if conversation is not None else {},
                open_confirmation_ids=(conversation.open_confirmation_ids(member.id)
                                       if conversation is not None else frozenset()),
            ),
            history=tuple(conversation.turns) if conversation is not None else (),
            roster_queries=self.roster_queries,
            cwl_queries=self.cwl_queries,
            war_queries=self.war_queries,
            transfer_queries=self.transfer_queries,
            hibernation_queries=self.hibernation_queries,
            support_queries=self.support_queries,
            recruitment_queries=self.recruitment_queries,
            examination_queries=self.examination_queries,
            achievement_queries=self.achievement_queries,
            event_queries=self.event_queries,
            member_lifecycle_queries=self.member_lifecycle_queries,
            clan_reporting_queries=self.clan_reporting_queries,
            role_connection_queries=self.role_connection_queries,
            knowledge_store=self.knowledge_store,
            research_jobs=self.research_jobs,
            action_repository=self.action_repository,
            meme_usage_repository=self.meme_usage_repository,
            action_runner=self.action_runner,
            conversation_root_id=root_id,
            attachment_sources=tuple(item for item in (message, referenced) if item is not None),
            deadline_monotonic=deadline_monotonic,
            application_owner=self.application_owner,
            transcript_archive=self.transcript_archive,
            read_cache=self.read_cache,
        )
        async def send_reply(local, text):
            return await self.send_post_reply(message, text, referenced, local, conversation)

        return replace(context, send_reply=send_reply), root_id

    async def _record_turn(self, message, member, question, response,
                           local_context, context, delivery, conversation):
        if delivery.attempted_nonces or context.state.reactions.emojis:
            self._commit_reports(conversation, context.state)
            conversation.working = context.state.working
            reactions = tuple(context.state.reactions.emojis)
            files_sent = _sent_files(context.state.attachments) if delivery.complete else ()
            delivered_answer = "\n".join(filter(None, delivery.text_parts))
            visible_previews = tuple(action.preview for action in context.state.proposed_changes
                                     if not action.details_hidden)
            entity_ids = set(context.state.resolved_members)
            reply = context.state.reply_context
            replied_author = reply.get('author', {}).get('member_id')
            if type(replied_author) is int and replied_author != getattr(getattr(context.guild, 'me', None), 'id', None):
                entity_ids.add(replied_author)
            resolved_entities = []
            for identifier in sorted(entity_ids):
                entity = context.guild.get_member(identifier)
                if entity is not None and entity.id == identifier:
                    resolved_entities.append({'kind': 'member', 'id': identifier, 'display_name': entity.display_name})
            conversation.append(ConversationTurn(
                text=json.dumps({
                    "asker": context.asker_display_name, "member_id": member.id,
                    "question": question, "answer": delivered_answer[:16_000],
                    "answer_truncated": len(delivered_answer) > 16_000,
                    "local_context": local_context[:12_000],
                    "report_ids": list(context.state.reports),
                    "resolved_entities": resolved_entities,
                    **saved_reply(reply),
                    **({"media_sources": context.state.media_sources} if context.state.media_sources else {}),
                    **({"reactions": list(reactions)} if reactions else {}),
                    **({"files_sent": [{"name": name, "google_sheet": sheet} for name, sheet in files_sent]}
                       if files_sent else {}),
                }, ensure_ascii=False),
                source_channels=frozenset(context.state.source_channels).union(
                    *(preview.disclosure_sources for preview in visible_previews)),
                required_access=frozenset(context.state.required_access | context.state.knowledge_title_access).union(
                    *(preview.detail_access for preview in visible_previews)),
                record=ConversationRecord(
                    request_message_id=message.id,
                    member_id=member.id,
                    created_at=message.created_at.isoformat(),
                    question=question,
                    generated_answer="\n\n".join(filter(None, (
                        (context.state.preview_reply, response) if context.state.preview_first
                        else (response, context.state.preview_reply)
                    ))),
                    delivered_answer=delivered_answer,
                    reactions=reactions,
                    files_sent=files_sent,
                    local_context=local_context,
                    evidence=tuple(context.state.evidence),
                    report_ids=tuple(context.state.reports),
                    reply_ids=tuple(delivery.message_ids),
                    delivery_complete=delivery.complete,
                    delivery_unknown=delivery.unknown,
                    attempted_nonces=tuple(delivery.attempted_nonces),
                    uncertain_nonce=delivery.uncertain_nonce,
                    generated_parts=tuple(delivery.generated_parts),
                    image_sources=tuple(context.state.image_sources),
                    lookup_results=tuple(context.state.lookup_results),
                ),
            ))
            self._refresh_history_checkpoint(
                conversation, context.state,
                created_at=message.created_at,
                previous_turn_count=len(conversation.turns) - 1,
            )
            if self.persistence is not None:
                try:
                    await self.persistence.save(self._conversations, conversation)
                except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError):
                    LOGGER.exception("Agent checkpoint save failed: request=%s", message.id)
