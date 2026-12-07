"""Read and resolve recruiter account suggestions."""

from __future__ import annotations

import asyncio

from collections.abc import Mapping
from typing import Any

from elbow_helper.configuration.channels import CLAN_LEADERSHIP_CHANNELS
from elbow_helper.domain.player_tags import normalize_player_tag
from elbow_helper.features.account_links.config import REVIEW_CHANNEL_ID
from elbow_helper.features.account_links.review import AccountSuggestionRefused
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_ACCOUNT_ADD_LINE, ACTION_SUGGESTION_IGNORE, ACTION_SUGGESTION_LINK_LABEL, ACTION_SUGGESTION_IGNORE_LABEL
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, check_member, resolve_channel, resolve_member
from .commands import link_owner_change_reason


def account_suggestion_tools() -> tuple[RegisteredAgentTool, ...]:
    tag_schema = {"type": "object", "properties": {
        "player_tag": {"type": "string"},
        "member_id": {"type": "integer", "minimum": 1},
    }, "required": ["player_tag"], "additionalProperties": False}
    return (
        RegisteredAgentTool(
            AgentToolDefinition(
                name="link_account_suggestion",
                description="Confirm or correct a pending account match.",
                parameters=tag_schema,
            ),
            prepare_suggestion_link,
            AgentCapabilityEffect.COMMAND,
            ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("player_tag", "clash_account"), ("member_id", "discord_member")),
                source_scope="request_context",
            ),
        ),
        RegisteredAgentTool(
            AgentToolDefinition(
                name="ignore_account_suggestion",
                description="Permanently ignore a pending account match.",
                parameters={
                    "type": "object",
                    "properties": {"player_tag": {"type": "string"}},
                    "required": ["player_tag"],
                    "additionalProperties": False,
                },
            ),
            prepare_suggestion_ignore,
            AgentCapabilityEffect.COMMAND,
            ActionClass.IRREVERSIBLE,
            contract=CapabilityContract(
                entity_fields=(("player_tag", "clash_account"),),
                source_scope="request_context",
            ),
        ),
    )


async def _workflow(context: AgentRequestContext):
    await require_evidence_access(context)
    workflow = context.bot.get_cog("AccountLinks")
    if workflow is None or not workflow.can_review_links(context.member):
        raise ActionRefused("That account suggestion isn't available.")
    review = await resolve_channel(context, REVIEW_CHANNEL_ID)
    return workflow, review


async def prepare_suggestion_link(context: AgentRequestContext,
                                  values: Mapping[str, Any]) -> Mapping[str, Any]:
    return await _prepare(context, values, ignore=False)


async def prepare_suggestion_ignore(context: AgentRequestContext,
                                    values: Mapping[str, Any]) -> Mapping[str, Any]:
    return await _prepare(context, values, ignore=True)


async def _prepare(context: AgentRequestContext, values: Mapping[str, Any],
                   *, ignore: bool) -> Mapping[str, Any]:
    workflow, review = await _workflow(context)
    check_bot_post_access(review, context.guild.me)
    tag = normalize_player_tag(values["player_tag"])
    if tag is None:
        return {"status": "needs_input", "issue": "That player tag is not valid."}
    suggestion = (await asyncio.to_thread(workflow.account_suggestion_snapshot, tag))
    if suggestion is None:
        raise ActionRefused("That account suggestion isn't available.")
    member = None
    old = (await asyncio.to_thread(workflow.get_links_by_tags, [tag])).get(tag)
    if not ignore:
        member_id = values.get("member_id") or int(
            suggestion.get("proposed_discord_user_id") or 0)
        if not member_id:
            return {"status": "needs_input", "issue": "Which member owns this Clash account?"}
        member = await resolve_member(context.guild, member_id)
        check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    board_id = CLAN_LEADERSHIP_CHANNELS.get(str(suggestion.get("current_clan_code") or ""))
    board = await resolve_channel(context, board_id) if board_id and not ignore else None
    if board is not None:
        check_bot_post_access(board, context.guild.me)
    lines = [(ACTION_SUGGESTION_IGNORE if ignore else ACTION_ACCOUNT_ADD_LINE).format(
        name=suggestion.get("player_name") or tag, tag=tag,
        member=member.mention if member else "")]
    if old:
        owner = f"<@{old['discord_user_id']}>"
        if ignore:
            lines.append(f"It stays linked to {owner}.")
        elif int(old["discord_user_id"]) != member.id:
            lines.append(f"Moves from {owner}.")

    async def recheck() -> str | None:
        requester = context.guild.get_member(context.member.id)
        if requester is None or not workflow.can_review_links(requester):
            return "The requester no longer has permission to review account suggestions."
        live = await asyncio.to_thread(workflow.account_suggestion_snapshot, tag)
        if live is None:
            return "The account suggestion is no longer pending."
        live_review = await resolve_channel(context, review.id)
        check_bot_post_access(live_review, context.guild.me)
        if member is not None:
            if not values.get("member_id") and int(live.get("proposed_discord_user_id") or 0) != member.id:
                return "The suggestion no longer names the same member."
            live_member = await resolve_member(context.guild, member.id, fresh=True)
            check_member(live_member, context.guild.me, requester=requester, guild=context.guild)
            live_board_id = CLAN_LEADERSHIP_CHANNELS.get(str(live.get("current_clan_code") or ""))
            if live_board_id:
                live_board = await resolve_channel(context, live_board_id)
                check_bot_post_access(live_board, context.guild.me)
        if ignore and old is None:
            return None
        live_link = (await asyncio.to_thread(workflow.get_links_by_tags, [tag])).get(tag)
        return link_owner_change_reason(old, live_link)

    async def run() -> ActionOutcome:
        requester = context.guild.get_member(context.member.id)
        if requester is None:
            raise ActionRefused("You don't have permission to review player links.")
        try:
            await workflow.resolve_account_suggestion(
                tag, requester,
                discord_user_id=member.id if member is not None else None,
                ignore=ignore)
        except AccountSuggestionRefused as error:
            raise ActionRefused(str(error)) from error
        account = f"**{suggestion.get('player_name') or tag}** `{tag}`"
        text = (f"Ignored the suggestion for {account}." if ignore
                else f"Linked {account} to {member.mention}.")
        return ActionOutcome("complete", "private", text=text)

    label = ACTION_SUGGESTION_IGNORE_LABEL if ignore else ACTION_SUGGESTION_LINK_LABEL
    context.state.proposed_changes.append(PreparedAction(
        "ignore_account_suggestion" if ignore else "link_account_suggestion",
        {"player_tag": tag, **({"member_id": member.id} if member else {})},
        ChangePreview(tuple(lines), recheck, summary=label,
                      preview_only_sources=frozenset({review.id})),
        run, action_class=(ActionClass.IRREVERSIBLE if ignore else ActionClass.CHANGE),
    ))
    return {"status": "confirmation_required"}
