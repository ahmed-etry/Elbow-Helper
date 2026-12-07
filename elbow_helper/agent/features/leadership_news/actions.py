"""Confirmed publication of a lead update to public news."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.configuration.channels import LEAD_NEWS, PUBLIC_NEWS
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import ACCESS_LEAD, has_access_requirements, require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_NEWS_PUBLISH_LINE, ACTION_NEWS_PUBLISH_FILE, ACTION_NEWS_PUBLISH_DONE, ACTION_NEWS_PUBLISH_LABEL, ACTION_NEWS_DISMISS_LINE, ACTION_NEWS_DISMISS_LABEL, ACTION_NEWS_DISMISS_DONE, ACTION_NEWS_PUBLISH_PROMPT
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, check_view_access, resolve_channel


def leadership_news_tools() -> tuple[RegisteredAgentTool, ...]:
    return (RegisteredAgentTool(AgentToolDefinition(
        name="publish_lead_news",
        description="Publish an existing lead update to the public news channel.",
        parameters={"type": "object", "properties": {
            "message_id": {"type": "integer", "minimum": 1},
        }, "required": ["message_id"], "additionalProperties": False},
    ), prepare_lead_news, AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(
            entity_fields=(("message_id", "discord_message"),),
            source_scope="request_context",
        ),
            ),
        RegisteredAgentTool(AgentToolDefinition(
            name="dismiss_lead_news_prompt",
            description="Dismiss a lead news publication prompt.",
            parameters={"type": "object", "properties": {
                "prompt_message_id": {"type": "integer", "minimum": 1},
            }, "required": ["prompt_message_id"], "additionalProperties": False},
        ), prepare_news_dismiss, AgentCapabilityEffect.COMMAND,
            ActionClass.IRREVERSIBLE,
            contract=CapabilityContract(
                entity_fields=(("prompt_message_id", "discord_message"),),
                source_scope="request_context",
            ),
        ),)


async def prepare_news_dismiss(context: AgentRequestContext,
                               values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("LeadNews")
    if workflow is None or not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
        raise ActionRefused('That lead update is unavailable.')
    source = await resolve_channel(context, LEAD_NEWS)
    check_view_access(source, context.member, context.guild.me)
    prompt = await source.fetch_message(values["prompt_message_id"])
    source_id = workflow.public_news_prompt_source(prompt)
    if source_id is None:
        raise ActionRefused('That lead update is unavailable.')
    lines = (ACTION_NEWS_DISMISS_LINE.format(
        channel=source.mention),)

    async def recheck() -> str | None:
        if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
            return "The requester no longer has leadership access to manage this news prompt."
        check_view_access(source, context.member, context.guild.me)
        current = await source.fetch_message(prompt.id)
        if workflow.public_news_prompt_source(current) != source_id:
            return "That prompt no longer belongs to the news post on the card."
        return None

    async def run() -> ActionOutcome:
        current = await source.fetch_message(prompt.id)
        if not await workflow.dismiss_public_news_prompt(current):
            raise ActionRefused('That lead update is unavailable.')
        return ActionOutcome("complete", "private", text=ACTION_NEWS_DISMISS_DONE.format(channel=source.mention))

    context.state.proposed_changes.append(PreparedAction(
        "dismiss_lead_news_prompt", {"prompt_message_id": prompt.id},
        ChangePreview(lines, recheck, summary=ACTION_NEWS_DISMISS_LABEL,
                      detail_sources=frozenset({source.id})),
        run, action_class=ActionClass.IRREVERSIBLE,
    ))
    return {"status": "confirmation_required"}


async def prepare_lead_news(context: AgentRequestContext,
                            values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("LeadNews")
    if workflow is None or not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
        raise ActionRefused('That lead update is unavailable.')
    source = await resolve_channel(context, LEAD_NEWS)
    target = await resolve_channel(context, PUBLIC_NEWS)
    check_view_access(source, context.member, context.guild.me)
    check_bot_post_access(target, context.guild.me)
    message = await source.fetch_message(values["message_id"])
    prepared = workflow.public_news_preview(message)
    if not prepared["content"] and not prepared["attachments"]:
        raise ActionRefused('That lead update is unavailable.')
    lines = [ACTION_NEWS_PUBLISH_LINE.format(
        target=target.mention)]
    content = str(prepared["content"])
    details = content.split("\n") if content else []
    message_body = slice(0, len(details))
    details.extend(ACTION_NEWS_PUBLISH_FILE.format(name=file.filename)
                 for file in prepared["attachments"])
    prompts = await workflow.find_public_news_prompts(message)
    details.extend(ACTION_NEWS_PUBLISH_PROMPT.format(
        channel=source.mention) for prompt in prompts)
    fingerprint = (prepared["content"], tuple(
        (file.id, file.filename, file.size) for file in prepared["attachments"]))

    async def recheck() -> str | None:
        if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
            return "The requester no longer has leadership access to publish this news post."
        check_view_access(source, context.member, context.guild.me)
        check_bot_post_access(target, context.guild.me)
        current = await source.fetch_message(message.id)
        latest = workflow.public_news_preview(current)
        if latest["content"] != fingerprint[0]:
            return "The news post's text changed after the card was shown."
        if tuple((file.id, file.filename, file.size) for file in latest["attachments"]) != fingerprint[1]:
            return "The news post's attachments changed after the card was shown."
        latest_prompts = await workflow.find_public_news_prompts(current)
        if tuple(prompt.id for prompt in latest_prompts) != tuple(prompt.id for prompt in prompts):
            return "The news prompts that would be removed changed after the card was shown."
        return None

    async def run() -> ActionOutcome:
        current = await source.fetch_message(message.id)
        current_prompts = await workflow.find_public_news_prompts(current)
        sent = await workflow.publish_public_news(
            current, target, prepared=workflow.public_news_preview(current),
            prompts=current_prompts, actor_kind="agent", actor_discord_id=context.member.id, via="agent")
        return ActionOutcome("complete", "private",
                              text=ACTION_NEWS_PUBLISH_DONE.format(target=target.mention, url=sent.jump_url))

    context.state.proposed_changes.append(PreparedAction(
        "publish_lead_news", {"source_channel_id": source.id,
                              "message_id": message.id, "target_channel_id": target.id},
        ChangePreview(tuple(lines), recheck, summary=ACTION_NEWS_PUBLISH_LABEL,
                      details=tuple(details), message_body=message_body,
                      detail_sources=frozenset({source.id})),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
