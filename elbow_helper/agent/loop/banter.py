"""Compose a banter reply and deliver its text, reaction or GIF."""
from __future__ import annotations

import asyncio
import json
import logging
import re

import discord

from elbow_helper.agent.discord_actions.gif_library import ITEM_BY_ID, gif_description
from elbow_helper.agent.discord_actions.meme_usage import preview_candidates
from elbow_helper.agent.engine.social_members import social_member_identity
from elbow_helper.agent.engine.social_reply import SOCIAL_REPLY_NAME, salvage_choice, social_plan, social_reply_definition
from elbow_helper.agent.plan.checker import PlanCheck, argument_issue
from elbow_helper.agent.research.member_provenance import member_target_issue, request_reply_author_id
from elbow_helper.agent.safety.access import require_evidence_access
from elbow_helper.infrastructure.ai import AgentToolDefinition

from .wording import SOCIAL_REPLY_INSTRUCTION

LOGGER = logging.getLogger(__name__)
GIF_NAME = "find_gif"
_UNRESOLVED_MEMBER = "Resolve the member name with find_discord_members first."


def banter_definition(registry):
    """Keep the social tool instructions in the shared prompt prefix."""
    definition = social_reply_definition(registry)
    return AgentToolDefinition(
        definition.name, definition.description + " " + SOCIAL_REPLY_INSTRUCTION, definition.parameters,
    )


class Banter:
    """One request's banter calls. A call ends the request with its line or returns an error."""

    def __init__(self):
        self.reply = None
        self.recipient = None
        self.replied_member = None
        self.replied_name = ""

    async def call(self, execute, context, registry, call, arguments, rate_gifs):
        """The tool result for one call. `self.reply` is set once the line is final."""
        issue = ""
        plan = None
        record = context.operator_debug
        record.submitted([call])
        try:
            choice = salvage_choice(arguments, registry, combo_due=context.state.reaction_combo_due)
            member = social_member_identity(context, choice)
            if member is None and choice.get("member_query"):
                raise ValueError(_UNRESOLVED_MEMBER)
            addressed = member is not None and member.id != context.member.id and choice.get("address_member") is True
            if not choice["text"]:
                raise ValueError("Supply the missing social text.")
            if issue := member_target_issue(context, choice["text"]):
                raise ValueError(issue)
            line_answers = choice.get("line_answers")
            carries = addressed or line_answers is True or any(
                lookup.get("kind") != "action" and lookup["capability"] not in (SOCIAL_REPLY_NAME, GIF_NAME)
                for lookup in map(json.loads, context.state.lookup_results)
            )
            scores = []
            if GIF_NAME in registry and choice["meme_shortlist"]:
                candidates = await asyncio.to_thread(
                    preview_candidates, context, choice["meme_shortlist"], choice["gif_requested"])
                if candidates:
                    scores = await rate_gifs(context, member if addressed else context.member, choice, candidates)
                    await require_evidence_access(context)
            plan, with_line = await asyncio.to_thread(
                social_plan, choice, call.call_id, scores, carries=carries,
                channel_bot_gifs=context.state.channel_bot_gifs, context=context)
            issue = next((found.error for found in (
                argument_issue(registry, step["capability"], step["arguments"], None, step_id=step["id"])
                for step in plan["steps"]) if found is not None), "")
        except (TypeError, ValueError) as error:
            issue = str(error)
        record.checked(call.call_id, PlanCheck(not issue, issue))
        if issue or plan is None:
            return json.dumps({"error": issue}, ensure_ascii=False)
        context.state.gif_requested = choice["gif_requested"]
        for step in plan["steps"]:
            await execute(context, registry, step["capability"], step["arguments"])
        await require_evidence_access(context)
        if addressed:
            self._addressed(context, member)
        state = context.state
        sent_id = state.gif_item_id if state.gif_url else None
        state.gif_with_line = bool(state.gif_url and with_line)
        state.gif_choice = {
            "shortlist": scores,
            "line_answers": line_answers,
            "carries": carries,
            "form": "line_then_gif" if state.gif_with_line else "gif_alone" if state.gif_url else "line_alone",
        }
        LOGGER.info("Agent GIF choice: request=%s sent=%s skipped_recent=%s choice=%s",
                    getattr(context.source_message, "id", None), sent_id,
                    state.gif_skipped_recent, state.gif_choice)
        text = plan["reply"]
        if self.recipient is not None and f"<@{self.recipient}>" not in text and f"<@!{self.recipient}>" not in text:
            text = f"<@{self.recipient}> {text}"
        if self.replied_member is not None:
            # The reply already pings them; a written mention would ping twice.
            text = re.sub(rf"^\s*<@!?{self.replied_member}>\s*", "", text)
            text = re.sub(rf"<@!?{self.replied_member}>", self.replied_name, text)
        if state.gif_url:
            state.gif_fallback_text = text
        self.reply = "" if state.gif_url and not state.gif_with_line else text
        state.social_reply_completed = True
        # The GIF's meaning rides in the result: this call ends the request, so the model sees it only in later turns.
        return json.dumps({"sent": sent_id, **({"shows": gif_description(ITEM_BY_ID[sent_id])} if sent_id else {}),
                           "reactions": list(state.reactions.emojis)}, ensure_ascii=False)

    def _addressed(self, context, member):
        """Note who the reply is for; the replied-to message's author is pinged by the reply itself."""
        recipient = member.id
        if recipient != request_reply_author_id(context):
            self.recipient = recipient
            return
        # Their message is here: the line replies to it and pings them once.
        context.state.reply_to = context.source_message.reference.message_id
        context.state.ping_author = True
        self.replied_member = recipient
        self.replied_name = discord.utils.escape_mentions(discord.utils.escape_markdown(
            member.display_name))
