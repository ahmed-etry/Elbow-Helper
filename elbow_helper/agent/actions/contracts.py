"""Typed proposals for confirmed changes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import logging
from typing import Any
import discord

from elbow_helper.agent.conversation.wording import (
    ACTION_AUDIT_REASON, ACTION_PREVIEW_BLANK, ACTION_PROGRESS_VERBS, ACTION_UNAVAILABLE,
)

LOGGER = logging.getLogger(__name__)


FINAL_CHECK_ERROR = "The final check hit an error, so nothing was changed."


def _guard_recheck(
    check: Callable[[], Awaitable[str | None]],
) -> Callable[[], Awaitable[str | None]]:
    async def guarded() -> str | None:
        try:
            reason = await check()
        except Exception as error:
            return final_check_error(error, handler=check)
        if reason is None or isinstance(reason, str) and reason.strip():
            return reason
        LOGGER.warning("Agent action recheck returned %s: handler=%s",
                       type(reason).__name__, getattr(check, "__qualname__", type(check).__name__))
        return FINAL_CHECK_ERROR

    return guarded


def final_check_error(error: Exception, *, handler: Callable | None = None) -> str:
    from elbow_helper.agent.safety.access import AgentAccessLost

    if isinstance(error, ActionRefused):
        if error.refusal_reason and error.refusal_reason != ACTION_UNAVAILABLE:
            return error.refusal_reason
        return FINAL_CHECK_ERROR
    if isinstance(error, AgentAccessLost):
        return error.reason
    if isinstance(error, discord.Forbidden):
        return "Discord refused the bot access during the final check."
    if isinstance(error, discord.NotFound):
        return "Something needed for the change no longer exists on Discord."
    if isinstance(error, discord.DiscordException):
        return "Discord returned an error during the final check."
    if handler is not None:
        LOGGER.exception("Agent action recheck failed: handler=%s",
                         getattr(handler, "__qualname__", type(handler).__name__))
    return FINAL_CHECK_ERROR


class ActionClass(StrEnum):
    READ = "read"
    OUTPUT = "output"
    CHANGE = "change"
    IRREVERSIBLE = "irreversible"


class ActionRefused(ValueError):
    """An expected action refusal whose message may be shown to a member."""

    def __init__(self, message: str, *, cause: str | None = None, reason: str | None = None):
        super().__init__(message)
        self.cause = cause
        # Supply a separate reason when the display message includes a target or other private data.
        self.refusal_reason = reason if reason is not None else (
            message if isinstance(message, str) and message.strip() else None
        )

    def result(self) -> dict[str, Any]:
        return {"error": str(self), **({"cause": self.cause} if self.cause else {})}


@dataclass(frozen=True, slots=True)
class ChangePreview:
    lines: tuple[str, ...]
    recheck: Callable[[], Awaitable[str | None]]
    summary: str = ""
    count: int = 1
    before: Any = None
    result_label: str = ""
    details: tuple[str, ...] = ()
    detail_sources: frozenset[int] = frozenset()
    detail_access: frozenset[str] = frozenset()
    # A workflow can authorize the change separately from access to its draft.
    preview_only_sources: frozenset[int] = frozenset()
    message_body: slice | None = None

    @property
    def disclosure_sources(self) -> frozenset[int]:
        return self.detail_sources | self.preview_only_sources

    def __post_init__(self) -> None:
        if not (self.lines or self.summary) or not callable(self.recheck) or self.count < 1:
            raise ValueError("A change needs a preview and a precondition")
        if self.summary and self.summary.partition(" ")[0] not in ACTION_PROGRESS_VERBS:
            # The run shows this label's progress form; a label without one could never run.
            raise ValueError(f"Action label {self.summary!r} has no progress form")
        object.__setattr__(self, "recheck", _guard_recheck(self.recheck))
        first, last, _ = (self.message_body or slice(0, 0)).indices(len(self.details))
        object.__setattr__(self, "lines", tuple(
            line if line.strip() else ACTION_PREVIEW_BLANK for line in self.lines
        ))
        object.__setattr__(self, "details", tuple(
            line if first <= index < last or line.strip() else ACTION_PREVIEW_BLANK
            for index, line in enumerate(self.details)
        ))


@dataclass(frozen=True, slots=True)
class PreparedAction:
    path: str
    values: Mapping[str, Any]
    preview: ChangePreview
    run: Callable[[], Awaitable[Any]]
    action_class: ActionClass = ActionClass.CHANGE
    verify: Callable[[], Awaitable[bool | None]] | None = None
    undo: Callable[[], Awaitable[Any]] | None = None
    permission: str = ""
    step_id: str = ""
    bind: Callable[[Mapping[str, Mapping[str, Any]]], Awaitable["PreparedAction"]] | None = None
    details_hidden: bool = False
    capability_name: str = ""
    checked_arguments: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.action_class not in (ActionClass.CHANGE, ActionClass.IRREVERSIBLE):
            raise ValueError("Only changes may be prepared for confirmation")
        if not callable(self.run):
            raise ValueError("A change needs a run handler")


def check_bundle(actions: tuple[PreparedAction, ...]) -> None:
    if not actions:
        raise ValueError("No changes were prepared")
    dm_count = sum(
        action.preview.count for action in actions
        if action.path == "send_direct_messages"
        or (
            action.path == "save_standing_rule"
            and action.values.get("kind") == "reminder"
            and action.values.get("dm_member_ids")
        )
    )
    if dm_count > 50:
        raise ActionRefused(ACTION_UNAVAILABLE)
    if len(actions) > 1 and any(
        action.action_class is ActionClass.IRREVERSIBLE for action in actions
    ) and not all(
        action.action_class is ActionClass.IRREVERSIBLE
        and action.path == actions[0].path for action in actions
    ):
        raise ValueError("Only irreversible changes of the same kind may share a preview")


def audit_reason(member: Any) -> str:
    return ACTION_AUDIT_REASON.format(
        member=str(getattr(member, "display_name", member))[:80],
        member_id=member.id,
    )[:512]


def earlier_result_label(actions: Sequence[PreparedAction],
                         reference: Mapping[str, Any]) -> str:
    """Describe a referenced action using its preview, never its plan step ID."""
    for action in reversed(actions):
        if action.step_id == reference.get("step"):
            return (action.preview.result_label
                    or (action.preview.lines[0].strip() if action.preview.lines
                        else action.preview.summary))
    raise ValueError("The earlier action has no preview label")
