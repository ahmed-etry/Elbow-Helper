"""Scheduled request contexts and saved-work orchestration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
import json
import logging
import time
from typing import Any
from uuid import uuid4

import discord
from discord.ext import commands

from elbow_helper.agent.safety.disclosure import can_show_in_dm
from elbow_helper.agent.safety.access import AgentAccessLost, leadership_asker
from elbow_helper.agent.engine.member_usage import MemberUsageLimit
from elbow_helper.agent.engine.usage import RequestUsage
from elbow_helper.agent.conversation.debug import OperatorDebugRecord

from elbow_helper.agent.engine.models import AgentRequestContext, AgentTurnState, AgentIdentity
from ..loop import LoopService
from ..actions.runner import AgentActionRunner
from ..actions.outcomes import command_reply
from .scope import within_scope
from . import watchers

LOGGER = logging.getLogger(__name__)

DeliveryFunction = Callable[..., Awaitable[Any]]
ContextFactory = Callable[["ScheduledMessage", discord.Member], AgentRequestContext]


class StandingDMUnavailable(RuntimeError):
    """The scheduled destination DM could not be delivered."""


async def dm_message(context, message):
    if not await can_show_in_dm(
        context.guild, context.member.id,
        context.state.source_channels, context.state.required_access,
        examination_queries=getattr(context, "examination_queries", None),
    ):
        raise AgentAccessLost("Scheduled DM evidence access is no longer available")
    try:
        channel = await context.member.create_dm()
    except discord.HTTPException as error:
        raise StandingDMUnavailable() from error
    return replace(message, channel=channel)


@dataclass(frozen=True, slots=True)
class ScheduledResult:
    last_result: Any = None
    holding: bool | None = None
    completed: bool = False
    action_run: Mapping[str, Any] | None = None
    skipped: bool = False


class ScheduledContextFactory:
    def __init__(
        self,
        *,
        bot: commands.Bot,
        collaborators: Mapping[str, Any],
        timeout_seconds: float,
        application_owner: Callable[[], AgentIdentity | None] | None = None,
    ) -> None:
        self.bot = bot
        self.collaborators = dict(collaborators)
        self.timeout_seconds = timeout_seconds
        self.application_owner = application_owner

    def __call__(
        self, message: ScheduledMessage, member: discord.Member
    ) -> AgentRequestContext:
        return AgentRequestContext(
            bot=self.bot,
            guild=message.guild,
            member=member,
            source_message=message,
            state=AgentTurnState(source_channels={message.channel.id}),
            attachment_sources=(),
            deadline_monotonic=time.monotonic() + self.timeout_seconds,
            application_owner=self.application_owner() if self.application_owner is not None else None,
            **self.collaborators,
        )


@dataclass(slots=True)
class ScheduledMessage:
    guild: Any
    channel: Any
    author: Any
    content: str
    id: int = field(default_factory=lambda: int(uuid4().hex[:15], 16))
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    reference: None = None
    mentions: tuple[Any, ...] = ()
    raw_mentions: tuple[int, ...] = ()
    attachments: tuple[Any, ...] = ()
    embeds: tuple[Any, ...] = ()
    archive_reply: bool = False
    scheduled_run: bool = True

    async def reply(self, content=None, **kwargs):
        kwargs.pop("mention_author", None)
        return await self.channel.send(content, **kwargs)


async def run_saved_request(
    context: AgentRequestContext,
    rule: Mapping[str, Any],
    *,
    service: LoopService,
    action_runner: AgentActionRunner,
    delivery: DeliveryFunction,
) -> ScheduledResult:
    message = context.source_message
    original_delivery = delivery
    if rule.get("deliver_to") == "dm":
        context = replace(context, dm_delivery=True)
        async def delivery(message, *args, **kwargs):
            destination = await dm_message(context, message)
            if kwargs.get("context") is not None:
                kwargs["context"] = replace(kwargs["context"], delivery_channel=destination.channel)
            try:
                return await original_delivery(destination, *args, **kwargs)
            except discord.HTTPException as error:
                raise StandingDMUnavailable() from error
    allowed = rule.get("allowed_actions", [])
    standing_scope = "Confirmed standing scope: " + json.dumps(
        allowed,
        ensure_ascii=False,
        default=str,
    )
    response = await service.answer(
        question=rule["request"],
        context=context,
        standing_scope=standing_scope,
    )
    if rule.get("deliver_to") == "dm":
        destination = await dm_message(context, message)
        context = replace(context, delivery_channel=destination.channel)
    proposals = tuple(context.state.proposed_changes)
    if proposals and within_scope(proposals, allowed):
        run_id = await action_runner.submit(
            context,
            proposals,
            confirmer_id=context.member.id,
        )
        run = await action_runner.wait_run(run_id)
        if context.state.preview_reply or context.state.outcomes or context.state.attachments:
            output_context = replace(
                context,
                state=replace(context.state, proposed_changes=[], preview_reply=None),
            )
            await delivery(
                message,
                (
                    response if context.state.preview_reply else (
                        command_reply(context.state.outcomes) if context.state.outcomes else ""
                    )
                ),
                None,
                context.state.attachments,
                context=output_context,
            )
        return ScheduledResult(action_run=run)
    await delivery(
        message,
        response,
        None,
        context.state.attachments,
        context=context,
        **({"preview_timeout": 3600.0, "mention_requester": True} if proposals else {}),
    )
    return ScheduledResult()


async def check_watcher(
    context: AgentRequestContext,
    saved: Mapping[str, Any],
    *,
    service: LoopService,
) -> ScheduledResult:
    rule = saved["rule"]
    if rule.get("deliver_to") == "dm":
        context = replace(context, dm_delivery=True)
    results = await watchers.read_current(context, rule["reads"])
    if results == saved["last_result"]:
        return ScheduledResult(last_result=results, holding=bool(saved["holding"]))
    if service.transcript_archive is None or leadership_asker(context):
        holds, alert = await watchers.evaluate(context, rule["condition"], results, RequestUsage())
    else:
        try:
            holds, alert = await _evaluate_charged(context, rule, results, service)
        except MemberUsageLimit:
            return ScheduledResult(
                last_result=saved["last_result"], holding=bool(saved["holding"]), skipped=True,
            )
    started = holds and not saved["holding"]
    if started:
        await watchers.send_alert(
            context, alert, **({"deliver_to": "dm"} if rule.get("deliver_to") == "dm" else {}),
        )
    return ScheduledResult(
        last_result=results,
        holding=holds,
        completed=bool(started and not rule.get("repeat", False)),
    )


async def _evaluate_charged(context, rule, results, service):
    """Judge a watcher on its owner's allowance, and record the model spend against that owner."""
    limiter = service.member_usage
    archive = service.transcript_archive
    async with limiter.lock(context.guild.id, context.member.id):
        await limiter.check(archive, context.guild.id, context.member.id,
                            datetime.now(timezone.utc), notify=False)
        usage = RequestUsage()
        started = datetime.now(timezone.utc).isoformat()
        try:
            return await watchers.evaluate(context, rule["condition"], results, usage)
        finally:
            if usage.reported_rounds:
                record = OperatorDebugRecord(question=rule["condition"], usage_started_at=started,
                                             usage=asdict(usage))
                try:
                    await archive.write_member_usage(replace(context, private_pass=True), record)
                except Exception:
                    LOGGER.exception("Agent watcher usage archive write failed")
