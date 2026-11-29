"""Bounded, process-local conversations identified by their Discord replies."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
import time
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary
from ..reports.base import ReportArtifact
from .instructions import WorkingState

if TYPE_CHECKING:
    from ...infrastructure.ai.agent import AgentImage
    from ..actions.preview import ConfirmationView


CONVERSATION_IDLE_SECONDS = 6 * 60 * 60
MAX_CONVERSATIONS = 128
MAX_RETAINED_BYTES = 1024 * 1024
MAX_RETAINED_TURNS = 2048
MAX_REPLY_REFERENCES = 512
MAX_CHECKPOINT_BYTES = 64 * 1024
MAX_CHECKPOINT_REQUEST_IDS = 512
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ConversationRecord:
    """Complete permitted turn data, independent of the model-facing excerpt."""

    request_message_id: int
    member_id: int
    created_at: str
    question: str
    generated_answer: str
    delivered_answer: str
    local_context: str
    evidence: tuple[str, ...]
    report_ids: tuple[str, ...]
    reply_ids: tuple[int, ...]
    delivery_complete: bool
    delivery_unknown: bool = False
    attempted_nonces: tuple[int, ...] = ()
    uncertain_nonce: int | None = None
    generated_parts: tuple[str, ...] = ()
    image_sources: tuple[tuple[int, int], ...] = ()
    lookup_results: tuple[str, ...] = ()
    # What the bot did besides the text it said: emojis put on the request, and (filename, is_google_sheet) files sent.
    reactions: tuple[str, ...] = ()
    files_sent: tuple[tuple[str, bool], ...] = ()
    retained_bytes: int = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.reactions, tuple)
            or any(not isinstance(value, str) for value in self.reactions)
            or not isinstance(self.files_sent, tuple)
            or any(not isinstance(item, tuple) or len(item) != 2 or not isinstance(item[0], str)
                   or type(item[1]) is not bool for item in self.files_sent)
        ):
            raise ValueError("Invalid conversation reaction or file record")
        if (
            type(self.request_message_id) is not int
            or self.request_message_id <= 0
            or type(self.member_id) is not int or self.member_id <= 0
            or type(self.delivery_complete) is not bool
            or type(self.delivery_unknown) is not bool
            or not isinstance(self.generated_parts, tuple)
            or not isinstance(self.lookup_results, tuple)
            or any(not isinstance(value, str) for value in self.lookup_results)
            or any(not isinstance(value, str) for value in self.generated_parts)
            or not isinstance(self.image_sources, tuple)
            or any(not isinstance(source, tuple) or len(source) != 2
                   or any(type(value) is not int or value <= 0 for value in source)
                   for source in self.image_sources)
            or len(self.image_sources) != len(set(self.image_sources))
            or self.delivery_complete and self.delivery_unknown
            or not isinstance(self.reply_ids, tuple)
            or len(self.reply_ids) != len(set(self.reply_ids))
            or any(type(value) is not int or value <= 0 for value in self.reply_ids)
            or not isinstance(self.attempted_nonces, tuple)
            or len(self.attempted_nonces) != len(set(self.attempted_nonces))
            or any(
                type(value) is not int or not 0 <= value < 2 ** 63
                for value in self.attempted_nonces
            )
            or (self.uncertain_nonce is None) != (not self.delivery_unknown)
            or (
                self.uncertain_nonce is not None
                and self.uncertain_nonce not in self.attempted_nonces
            )
        ):
            raise ValueError("Invalid conversation delivery record")
        values = (
            self.created_at, self.question, self.generated_answer, self.delivered_answer,
            self.local_context, *self.evidence, *self.report_ids, *self.generated_parts, *self.lookup_results,
            *self.reactions, *(name for name, _ in self.files_sent),
        )
        size = sum(len(value.encode("utf-8")) for value in values) + 8 * (
            2 + len(self.reply_ids) + len(self.attempted_nonces) + 2 * len(self.image_sources)
        )
        object.__setattr__(self, "retained_bytes", size)


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    text: str
    source_channels: frozenset[int]
    record: ConversationRecord | None = None
    retention_limited: bool = False
    required_access: frozenset[str] = frozenset()
    retained_bytes: int = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        size = (
            len(self.text.encode("utf-8")) + 8 * len(self.source_channels)
            + sum(len(value.encode("utf-8")) for value in self.required_access)
            + (self.record.retained_bytes if self.record else 0)
        )
        object.__setattr__(self, "retained_bytes", size)


def _with_delivery_record(turn: ConversationTurn, record: ConversationRecord) -> ConversationTurn:
    """Keep the model-facing answer aligned with acknowledged delivery only."""
    text = turn.text
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            data.update(
                answer=record.delivered_answer[:16_000],
                answer_truncated=len(record.delivered_answer) > 16_000,
                delivery_complete=record.delivery_complete,
                delivery_unknown=record.delivery_unknown,
            )
            text = json.dumps(data, ensure_ascii=False)
    except ValueError:
        pass
    return replace(turn, text=text, record=record)


@dataclass(frozen=True, slots=True)
class ConversationCheckpoint:
    covered_turn_count: int
    covered_request_ids: tuple[int, ...]
    summary: str
    source_channels: frozenset[int]
    required_access: frozenset[str]
    input_hash: str
    created_at: str
    format_version: str = "deterministic_record_digest_v1"

    def __post_init__(self) -> None:
        if (
            type(self.covered_turn_count) is not int
            or self.covered_turn_count < 1
            or len(self.covered_request_ids) > MAX_CHECKPOINT_REQUEST_IDS
            or len(self.covered_request_ids) != len(set(self.covered_request_ids))
            or any(type(value) is not int or value <= 0 for value in self.covered_request_ids)
            or not self.summary
            or len(self.summary.encode("utf-8")) > MAX_CHECKPOINT_BYTES
            or not self.source_channels
            or any(type(value) is not int or value <= 0 for value in self.source_channels)
            or not isinstance(self.input_hash, str)
            or len(self.input_hash) != 64
            or any(character not in "0123456789abcdef" for character in self.input_hash)
            or not isinstance(self.created_at, str)
            or not self.created_at
            or self.format_version != "deterministic_record_digest_v1"
        ):
            raise ValueError("Invalid conversation checkpoint")


def checkpoint_input_hash(turns: tuple[ConversationTurn, ...]) -> str:
    payload = json.dumps([{
        "text": turn.text,
        "source_channels": sorted(turn.source_channels),
        "required_access": sorted(turn.required_access),
        "request_message_id": (
            turn.record.request_message_id if turn.record else None
        ),
    } for turn in turns], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class Conversation:
    guild_id: int
    channel_id: int
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    turns: list[ConversationTurn] = field(default_factory=list)
    reports: dict[str, ReportArtifact] = field(default_factory=dict)
    report_sources: dict[str, frozenset[int]] = field(default_factory=dict)
    report_access_requirements: dict[str, frozenset[str]] = field(default_factory=dict)
    reply_ids: list[int] = field(default_factory=list)
    pending: int = 0
    touched_at: float = field(default_factory=time.monotonic)
    version: int = 0
    evicted_turns: int = 0
    working: WorkingState = field(default_factory=WorkingState)
    checkpoint: ConversationCheckpoint | None = None
    # Pictures of earlier turns, read once per (channel, message) and kept while this conversation is in memory.
    # Never written to a snapshot: the codec lists its fields by name.
    earlier_pictures: dict[tuple[int, int], tuple[AgentImage, ...]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    pending_confirmations: WeakValueDictionary[int, ConfirmationView] = field(
        default_factory=WeakValueDictionary, init=False, repr=False, compare=False,
    )

    def _open_confirmation(self, message_id: int, owner_id: int) -> ConfirmationView | None:
        view = self.pending_confirmations.get(message_id)
        if (view is not None and view.owner_id == owner_id
                and not (view.used or view.expired or view.superseded or view.is_finished())):
            return view
        return None

    def open_confirmation_ids(self, owner_id: int) -> frozenset[int]:
        return frozenset(message_id for message_id in self.pending_confirmations
                         if self._open_confirmation(message_id, owner_id) is not None)

    def register_confirmation(self, message_id: int, view: ConfirmationView) -> None:
        """Retire the named or directly replied-to card once the new card is sent."""
        previous_id = view.context.state.replaces_card_id
        if previous_id is None:
            source = view.context.source_message
            reference = getattr(source, "reference", None)
            if reference is not None and reference.channel_id in (None, source.channel.id):
                previous_id = reference.message_id
        previous = self._open_confirmation(previous_id, view.owner_id) if previous_id is not None else None
        if previous is not None and previous is not view:
            previous.supersede()
            self.append(previous.closed_turn("replaced"))
        self.pending_confirmations[message_id] = view

    def append(self, turn: ConversationTurn) -> None:
        if turn.retained_bytes > MAX_RETAINED_BYTES:
            # Keep the bounded context excerpt if the full record is too large.
            # Never damage JSON by slicing its serialized text.
            turn = ConversationTurn(
                turn.text, turn.source_channels, retention_limited=True,
                required_access=turn.required_access,
            )
            LOGGER.warning("Agent turn exceeds full-record retention budget")
        if turn.retained_bytes > MAX_RETAINED_BYTES:
            LOGGER.warning("Agent turn excerpt exceeds retention budget")
            return
        self.turns.append(turn)
        retained_bytes = sum(item.retained_bytes for item in self.turns)
        while len(self.turns) > MAX_RETAINED_TURNS or retained_bytes > MAX_RETAINED_BYTES:
            retained_bytes -= self.turns[0].retained_bytes
            self.turns.pop(0)
            self.evicted_turns += 1
        if self.checkpoint is not None and (
            self.checkpoint.covered_turn_count > len(self.turns)
            or checkpoint_input_hash(tuple(
                self.turns[:self.checkpoint.covered_turn_count]
            )) != self.checkpoint.input_hash
        ):
            self.checkpoint = None
        self.version += 1
        self.touched_at = time.monotonic()

    def record_for_request(self, message_id: int) -> ConversationTurn | None:
        """Internal lookup; callers must authorize the returned source channels."""
        return next((turn for turn in self.turns
                     if turn.record and turn.record.request_message_id == message_id), None)

    def record_answer_delivery(
        self, request_id: int, answer: str, reply_ids: tuple[int, ...],
        complete: bool, unknown: bool, attempted_nonces: tuple[int, ...],
        uncertain_nonce: int | None,
        *, replaced_reply_id: int | None = None, generated_parts: tuple[str, ...] = (),
    ) -> None:
        """Replace a private-answer notice's delivery with the posted answer."""
        for index, turn in enumerate(self.turns):
            if turn.record is None or turn.record.request_message_id != request_id:
                continue
            previous = turn.record
            if replaced_reply_id is not None and replaced_reply_id in previous.reply_ids:
                position = previous.reply_ids.index(replaced_reply_id)
                before, after = previous.reply_ids[:position], previous.reply_ids[position + 1:]
                parts_before = previous.generated_parts[:position]
                parts_after = previous.generated_parts[position + 1:]
                delivered_after = previous.generated_parts[position + 1:len(previous.reply_ids)]
                answer = "\n".join((*parts_before, answer, *delivered_after))
                reply_ids = (*before, *reply_ids, *after)
                attempted_nonces = (*previous.attempted_nonces[:position], *attempted_nonces,
                                    *previous.attempted_nonces[position + 1:])
                generated_parts = (*parts_before, *generated_parts, *parts_after)
                complete = complete and previous.delivery_complete
                unknown = unknown or previous.delivery_unknown
                if uncertain_nonce is None:
                    uncertain_nonce = previous.uncertain_nonce
            record = replace(
                turn.record, delivered_answer=answer, reply_ids=reply_ids,
                delivery_complete=complete, delivery_unknown=unknown,
                attempted_nonces=attempted_nonces, uncertain_nonce=uncertain_nonce,
                generated_parts=generated_parts,
            )
            self.turns[index] = _with_delivery_record(turn, record)
            if self.checkpoint is not None and index < self.checkpoint.covered_turn_count:
                self.checkpoint = None
            self.version += 1
            self.touched_at = time.monotonic()
            return

    def replace_reply_content(self, request_id: int, reply_id: int, content: str) -> None:
        """Retain an in-place part edit without losing other replies or delivery state."""
        for index, turn in enumerate(self.turns):
            previous = turn.record
            if (previous is None or previous.request_message_id != request_id
                    or reply_id not in previous.reply_ids):
                continue
            position = previous.reply_ids.index(reply_id)
            parts = list(previous.generated_parts)
            if position >= len(parts):
                return
            parts[position] = content
            delivered = "\n".join(parts[:len(previous.reply_ids)])
            record = replace(previous, generated_parts=tuple(parts), delivered_answer=delivered)
            self.turns[index] = _with_delivery_record(turn, record)
            self.checkpoint = None
            self.version += 1
            self.touched_at = time.monotonic()
            return

    def record_additional_delivery(
        self, request_id, answer, reply_ids, complete, unknown, attempted_nonces,
        uncertain_nonce, generated_parts,
    ) -> None:
        for index, turn in enumerate(self.turns):
            previous = turn.record
            if previous is None or previous.request_message_id != request_id:
                continue
            record = replace(
                previous, delivered_answer="\n".join(filter(None, (previous.delivered_answer, answer))),
                reply_ids=(*previous.reply_ids, *reply_ids),
                generated_parts=(*previous.generated_parts, *generated_parts),
                attempted_nonces=(*previous.attempted_nonces, *attempted_nonces),
                delivery_complete=previous.delivery_complete and complete,
                delivery_unknown=previous.delivery_unknown or unknown,
                uncertain_nonce=uncertain_nonce if uncertain_nonce is not None else previous.uncertain_nonce,
            )
            self.turns[index] = _with_delivery_record(turn, record)
            self.checkpoint = None
            self.version += 1
            self.touched_at = time.monotonic()
            return

    def reconcile_unknown_delivery(
        self, *, request_message_id: int, reply_id: int, nonce: int,
        delivered_part: str, delivery_complete: bool,
    ) -> ConversationRecord:
        """Confirm one previously uncertain Discord send without regenerating it."""
        matches = [
            (index, turn) for index, turn in enumerate(self.turns)
            if turn.record
            and turn.record.request_message_id == request_message_id
        ]
        if len(matches) != 1:
            raise ValueError("Unknown delivery request is not retained exactly once")
        index, turn = matches[0]
        record = turn.record
        if (
            not record.delivery_unknown
            or record.uncertain_nonce != nonce
            or reply_id in record.reply_ids
            or type(reply_id) is not int or reply_id <= 0
            or not isinstance(delivered_part, str)
            or type(delivery_complete) is not bool
            or delivery_complete
            and len(record.reply_ids) + 1 != len(record.attempted_nonces)
        ):
            raise ValueError("Delivery cannot be reconciled with this record")
        delivered_answer = record.delivered_answer
        if delivered_part:
            delivered_answer = (
                f"{delivered_answer}\n{delivered_part}"
                if delivered_answer else delivered_part
            )
        updated = replace(
            record, delivered_answer=delivered_answer,
            reply_ids=(*record.reply_ids, reply_id),
            delivery_complete=delivery_complete,
            delivery_unknown=False, uncertain_nonce=None,
        )
        self.turns[index] = _with_delivery_record(turn, updated)
        if self.checkpoint is not None and index < self.checkpoint.covered_turn_count:
            self.checkpoint = None
        self.version += 1
        self.touched_at = time.monotonic()
        return updated


class ConversationStore:
    def __init__(self):
        self._conversations: OrderedDict[int, Conversation] = OrderedDict()
        self._replies: dict[tuple[int, int, int], int] = {}

    def find(self, guild_id: int, channel_id: int, reply_id: int | None) -> Conversation | None:
        self._prune()
        key = self._replies.get((guild_id, channel_id, reply_id))
        return self._conversations.get(key)

    def find_message(self, guild_id: int, channel_id: int, message_id: int) -> Conversation | None:
        """Find the conversation that owns an agent request or reply."""
        self._prune()
        reply = self.find(guild_id, channel_id, message_id)
        if reply is not None:
            return reply
        for root_id, conversation in self._conversations.items():
            if (conversation.guild_id, conversation.channel_id) != (guild_id, channel_id):
                continue
            if root_id == message_id or conversation.record_for_request(message_id) is not None:
                return conversation
        return None

    def get(self, root_message_id: int) -> Conversation | None:
        self._prune()
        return self._conversations.get(root_message_id)

    def create(self, guild_id: int, channel_id: int, message_id: int) -> Conversation:
        self._prune()
        existing = self._conversations.get(message_id)
        if existing is not None:
            if (existing.guild_id, existing.channel_id) != (guild_id, channel_id):
                raise ValueError("Conversation root identity conflicts with its scope")
            return existing
        if len(self._conversations) >= MAX_CONVERSATIONS:
            for key, value in self._conversations.items():
                if not self._is_active(value):
                    self._drop(key)
                    break
            else:
                raise RuntimeError("Agent conversation capacity reached")
        result = Conversation(guild_id, channel_id)
        self._conversations[message_id] = result
        return result

    def register_reply(self, conversation: Conversation, message_id: int) -> None:
        key = next(key for key, value in self._conversations.items() if value is conversation)
        reply_key = (conversation.guild_id, conversation.channel_id, message_id)
        if reply_key in self._replies:
            if self._replies[reply_key] != key:
                raise ValueError("Reply already belongs to another conversation")
            return
        self._replies[(conversation.guild_id, conversation.channel_id, message_id)] = key
        conversation.reply_ids.append(message_id)
        while len(conversation.reply_ids) > MAX_REPLY_REFERENCES:
            expired = conversation.reply_ids.pop(0)
            self._replies.pop((conversation.guild_id, conversation.channel_id, expired), None)
        conversation.touched_at = time.monotonic()
        self._conversations.move_to_end(key)

    def restore(self, root_message_id: int, conversation: Conversation) -> None:
        """Install decoded state without refreshing its retention lifetime.

        Validate identities before mutating indexes. Never replace a conversation
        already owned by running handlers with a stale disk copy.
        """
        if root_message_id in self._conversations:
            raise ValueError("Conversation root is already loaded")
        if conversation.pending or conversation.lock.locked():
            raise ValueError("Cannot restore an active conversation")
        if time.monotonic() - conversation.touched_at >= CONVERSATION_IDLE_SECONDS:
            raise ValueError("Cannot restore an expired conversation")
        if len(conversation.reply_ids) > MAX_REPLY_REFERENCES or len(set(conversation.reply_ids)) != len(conversation.reply_ids):
            raise ValueError("Invalid restored reply identities")
        identities = [(conversation.guild_id, conversation.channel_id, reply_id) for reply_id in conversation.reply_ids]
        if any(identity in self._replies for identity in identities):
            raise ValueError("Restored reply already belongs to a loaded conversation")
        self._prune()
        if len(self._conversations) >= MAX_CONVERSATIONS:
            for key, value in self._conversations.items():
                if not self._is_active(value):
                    self._drop(key)
                    break
            else:
                raise RuntimeError("Conversation restore capacity reached")
        self._conversations[root_message_id] = conversation
        self._replies.update((identity, root_message_id) for identity in identities)

    def entries(self) -> tuple[tuple[int, Conversation], ...]:
        """Snapshot identities for bounded persistence/cleanup coordination."""
        return tuple(self._conversations.items())

    def protected_roots(self) -> tuple[int, ...]:
        return tuple(key for key, value in self._conversations.items() if self._is_active(value))

    def loaded_roots(self) -> tuple[int, ...]:
        """Return live memory identities after applying normal idle expiry."""
        self._prune()
        return tuple(self._conversations)

    def _prune(self) -> None:
        now = time.monotonic()
        for key, value in list(self._conversations.items()):
            if (
                not self._is_active(value)
                and now - value.touched_at >= CONVERSATION_IDLE_SECONDS
            ):
                self._drop(key)

    @staticmethod
    def _is_active(conversation: Conversation) -> bool:
        return bool(conversation.pending or conversation.lock.locked())

    def _drop(self, key: int) -> None:
        conversation = self._conversations.pop(key)
        for reply_id in conversation.reply_ids:
            self._replies.pop((conversation.guild_id, conversation.channel_id, reply_id), None)
