"""Confirmed direct messages to current server members."""

import asyncio
import io
import logging

import discord

from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.loop.names import access_labels
from elbow_helper.agent.safety.access import ACCESS_LEAD, ACCESS_ROLE_SETS, LookupAccessDenied, has_access_requirements, require_evidence_access
from ..actions.contracts import (
    PreparedAction,
    ChangePreview,
    ActionClass,
    ActionRefused,
)
from ..actions.outcomes import ActionOutcome
from ..engine.capability_contract import CapabilityContract
from elbow_helper.agent.engine.models import RegisteredAgentTool, AgentCapabilityEffect
from ..files.delivery import spreadsheet_links
from elbow_helper.agent.conversation.wording import ACTION_DM_LINE, ACTION_DM_LABEL, ACTION_DM_TARGET, ACTION_PINGS_LINE, DM_SENT_FOR
from .messages import resolve_post_attachment
from .message_parts import image_attachment, outgoing_parts
from .member_labels import member_label, mentioned_member_labels
from .safety import resolve_member

LOGGER = logging.getLogger(__name__)


class DirectMessageAccessDenied(LookupAccessDenied, ActionRefused):
    """A DM recipient choice requires Lead access."""

    def __init__(self, guild):
        label = access_labels(guild, {ACCESS_LEAD: ACCESS_ROLE_SETS[ACCESS_LEAD]})[ACCESS_LEAD]
        ActionRefused.__init__(
            self, f"DMs to other members need {label}.",
            reason="The requester no longer has Lead access to DM other members.",
        )
        self.requirements = frozenset({ACCESS_LEAD})


def _check_recipient_ids(identifiers):
    if (
        not isinstance(identifiers, list)
        or not 1 <= len(identifiers) <= 50
        or any(type(identifier) is not int for identifier in identifiers)
        or len(set(identifiers)) != len(identifiers)
    ):
        raise ActionRefused("Choose 1 to 50 distinct current server members.")


def _check_recipients(context, members):
    if any(member.bot for member in members):
        raise ActionRefused("Bots can't receive DMs.")
    if any(member.id != context.member.id for member in members) and not has_access_requirements(
        context.guild, context.member.id, {ACCESS_LEAD},
    ):
        raise DirectMessageAccessDenied(context.guild)


def dm_recipients(context, identifiers):
    _check_recipient_ids(identifiers)
    members = [context.guild.get_member(identifier) for identifier in identifiers]
    if any(member is None for member in members):
        raise ActionRefused("Choose 1 to 50 distinct current server members.",
                            reason="A direct message recipient is no longer available in the server.")
    _check_recipients(context, members)
    return members


async def _current_recipients(context, identifiers):
    members = [await resolve_member(context.guild, identifier) for identifier in identifiers]
    _check_recipients(context, members)
    return members


async def deliver_dms(context, identifiers, text, attachment=None, *,
                      view_factory=None, recipient_allowed=None, on_error=None):
    delivery = context.state.direct_messages
    async with delivery.lock:
        return await _deliver_dms(context, identifiers, text, attachment, delivery,
                                 view_factory, recipient_allowed, on_error)


async def _deliver_dms(context, identifiers, text, attachment, delivery,
                       view_factory, recipient_allowed, on_error=None):
    if recipient_allowed is not None:
        identifiers = [identifier for identifier in identifiers
                       if await recipient_allowed(identifier)]
        if not identifiers:
            return []
    _check_recipient_ids(identifiers)
    members = await _current_recipients(context, identifiers)
    results = []
    for member in members:
        if delivery.sent:
            await asyncio.sleep(1)
        if recipient_allowed is not None and not await recipient_allowed(member.id):
            continue
        delivery.sent = True
        _check_recipients(context, members)
        member = await resolve_member(context.guild, member.id)
        asker = context.guild.get_member(context.member.id) or context.member
        footer = (
            "\n\n" + DM_SENT_FOR.format(member=asker.display_name)
            if member.id != context.member.id else ""
        )
        delivered = True
        image = image_attachment(attachment)
        parts = outgoing_parts(text + ("" if image else footer), attachment=attachment)
        try:
            for part_index, part in enumerate(parts):
                if recipient_allowed is not None and not await recipient_allowed(member.id):
                    break
                view = view_factory(member.id) if view_factory is not None else None
                file = None
                if attachment is not None and part_index == 0:
                    if attachment.google_link:
                        view = spreadsheet_links(view, (attachment,))
                    else:
                        file = discord.File(io.BytesIO(attachment.data), filename=attachment.filename)
                try:
                    await member.send(
                        part,
                        allowed_mentions=discord.AllowedMentions.none() if image
                        else discord.AllowedMentions(
                            everyone=False, roles=False, users=True,
                        ),
                        **({"file": file} if file else {}),
                        **({"view": view} if view is not None else {}),
                    )
                finally:
                    if file:
                        file.close()
        except discord.HTTPException as error:
            delivered = False
            if on_error is not None:
                on_error(error)
            LOGGER.info("Agent DM was not delivered: member=%s code=%s", member.id, error.code)
            if error.code not in (50007, 50278):
                LOGGER.warning(
                    "Agent DM was not delivered: member=%s code=%s", member.id, error.code,
                )
        results.append({
            "member_id": member.id,
            "member": member.display_name,
            "delivered": delivered,
            "label": ACTION_DM_TARGET.format(member=member.display_name),
        })
    return results


async def prepare_direct_messages(context, arguments):
    await require_evidence_access(context)
    members = dm_recipients(context, arguments["member_ids"])
    identifiers = tuple(arguments["member_ids"])
    pending = sum(
        len(action.values.get("member_ids", ()))
        for action in context.state.proposed_changes if action.path == "send_direct_messages"
    )
    if pending + len(members) > 50:
        raise ActionRefused("A confirmation can DM at most 50 members.")
    text = arguments["text"]
    if not isinstance(text, str) or not 1 <= len(text) <= 4000:
        raise ActionRefused("The DM text must be 1 to 4,000 characters.")
    attachment = await resolve_post_attachment(context, arguments)
    text = '\n'.join(outgoing_parts(text, attachment=attachment))
    labels = await mentioned_member_labels(context.guild, text)

    async def recheck() -> str | None:
        await require_evidence_access(context)
        await _current_recipients(context, identifiers)
        return None

    async def run():
        await require_evidence_access(context)
        results = await deliver_dms(context, list(identifiers), text, attachment)
        return ActionOutcome("complete", result={"direct_messages": results})

    context.state.proposed_changes.append(PreparedAction(
        "send_direct_messages",
        dict(arguments),
        ChangePreview(
            (ACTION_DM_LINE.format(members=", ".join(member_label(member, guild=context.guild) for member in members)),
             *((ACTION_PINGS_LINE.format(targets=", ".join(labels.values())),) if labels else ())),
            recheck,
            summary=ACTION_DM_LABEL,
            count=len(members),
            result_label=ACTION_DM_LABEL,
            details=tuple(text.split("\n")), message_body=slice(None),
        ),
        run,
    ))
    return {"status": "confirmation_required"}


def direct_message_tools():
    return (RegisteredAgentTool(
        AgentToolDefinition(
            "send_direct_messages",
            "Send confirmed DMs to current members.",
            {
                "type": "object",
                "properties": {
                    "member_ids": {
                        "type": "array", "minItems": 1, "maxItems": 50, "uniqueItems": True,
                        "items": {"type": "integer", "minimum": 1},
                    },
                    "text": {"type": "string", "minLength": 1, "maxLength": 4000},
                    "file_name": {"type": "string", "minLength": 1, "maxLength": 255},
                    "file_message_id": {"type": "integer", "minimum": 1},
                },
                "required": ["member_ids", "text"],
                "additionalProperties": False,
            },
        ),
        prepare_direct_messages,
        AgentCapabilityEffect.COMMAND,
        ActionClass.CHANGE,
        contract=CapabilityContract(source_scope="request_context"),
    ),)
