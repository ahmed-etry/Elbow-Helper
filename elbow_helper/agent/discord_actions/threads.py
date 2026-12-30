"""Confirmed thread creation, state changes, and membership."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

import discord

from ..engine.capability_contract import CapabilityContract
from ..plan.executor import resolve_arguments

from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.infrastructure.discord.renames import edit_keeping_archived, rename_notice
from elbow_helper.agent.safety.access import require_evidence_access
from ..actions.contracts import (
    ActionClass, ChangePreview, PreparedAction, audit_reason, earlier_result_label,
)
from ..actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_THREAD_ACTIONS, ACTION_THREAD_MEMBER_ADD, ACTION_THREAD_MEMBER_REMOVE, ACTION_THREAD_CREATE_LABEL, ACTION_THREAD_CREATE_LINE, ACTION_THREAD_NEW_LABEL, ACTION_THREAD_MEMBER_LABEL, ACTION_THREAD_MEMBER_LINE, ACTION_THREAD_UPDATE_LABEL, ACTION_THREAD_UPDATE_LINE, ACTION_UNDO_CHANGED
from .management import guard
from .safety import (DiscordActionRefused, check_member, check_view_access,
                             resolve_channel, resolve_member)


THREAD_OPERATIONS = ("rename", "archive", "unarchive", "lock", "unlock")
MEMBER_OPERATIONS = ("add", "remove")


THREAD_TARGET = {"anyOf": [
    {"type": "integer", "minimum": 1},
    {"type": "object", "properties": {
        "step": {"type": "string"},
        "path": {"type": "array", "items": {"type": "string", "enum": ["thread_id"]},
                 "minItems": 1, "maxItems": 1},
    }, "required": ["step", "path"], "additionalProperties": False},
]}


def discord_thread_tools() -> tuple[RegisteredAgentTool, ...]:
    return (
        RegisteredAgentTool(AgentToolDefinition(
            name="create_discord_thread",
            description="Create a public or private Discord thread.",
            parameters={"type": "object", "properties": {
                "parent_channel_id": {"type": "integer", "minimum": 1},
                "name": {"type": "string", "minLength": 1, "maxLength": 100},
                "private": {"type": "boolean"},
                "initial_message": {"type": "string", "minLength": 1, "maxLength": 2000},
            }, "required": ["parent_channel_id", "name"], "additionalProperties": False},
            usage_note=(
                "Forum threads need initial_message; text threads need a later post. thread_id "
                "identifies the new thread."
            ),
        ), prepare_create_thread, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("parent_channel_id", "parent_discord_channel"),),
                source_scope="request_context",
                filter_fields=("name", "private", "initial_message"),
            ),
        ),
        RegisteredAgentTool(AgentToolDefinition(
            name="update_discord_thread",
            description="Rename, archive, unarchive, lock or unlock a thread.",
            parameters={"type": "object", "properties": {
                "thread_id": THREAD_TARGET,
                "operation": {"type": "string", "enum": list(THREAD_OPERATIONS)},
                "name": {"type": "string", "minLength": 1, "maxLength": 100},
            }, "required": ["thread_id", "operation"], "additionalProperties": False},
        ), prepare_update_thread, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("thread_id", "discord_channel"),),
                source_scope="request_context", filter_fields=("operation", "name"),
            ),
        ),
        RegisteredAgentTool(AgentToolDefinition(
            name="change_discord_thread_members",
            description="Add or remove selected members of a thread.",
            parameters={"type": "object", "properties": {
                "thread_id": THREAD_TARGET,
                "operation": {"type": "string", "enum": list(MEMBER_OPERATIONS)},
                "member_ids": {"type": "array", "items": {"type": "integer", "minimum": 1},
                               "minItems": 1, "maxItems": 25, "uniqueItems": True},
            }, "required": ["thread_id", "operation", "member_ids"],
               "additionalProperties": False},
        ), prepare_thread_members, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
            contract=CapabilityContract(entity_fields=(
                    ("thread_id", "discord_channel"),
                    ("member_ids", "discord_member_set"),
                ), source_scope="request_context", filter_fields=("operation",)),
        ),
    )


async def _thread(context: AgentRequestContext, thread_id: int,
                  *, fresh: bool = False) -> Any:
    try:
        thread = (await context.bot.fetch_channel(thread_id) if fresh else
                  await resolve_channel(context, thread_id))
    except discord.NotFound as error:
        raise DiscordActionRefused(
            "That thread is unavailable.", reason="The thread no longer exists.",
        ) from error
    if not isinstance(thread, discord.Thread) or thread.guild.id != context.guild.id:
        raise DiscordActionRefused("That thread is unavailable.")
    check_view_access(thread, context.member, context.guild.me)
    return thread


def _creates_thread(actions, reference) -> bool:
    return any(action.step_id == reference["step"] and action.path == "create_discord_thread"
               for action in actions)


async def _check_thread_power(context: AgentRequestContext, thread: Any, *,
                              owner_may: bool, created_here: bool = False) -> None:
    """The bot acts with its own Manage Threads, so the asker needs it too. Discord lets a
    thread's owner rename, archive and manage its members without it; a thread the bot
    created for the asker, in this plan or an earlier request, counts as theirs."""
    if owner_may and (created_here or thread.owner_id == context.member.id
                      or await asyncio.to_thread(context.action_repository.thread_requester,
                                                 thread_id=thread.id) == context.member.id):
        return
    guard(context, "manage_threads", channel=thread, bot_permissions=())


async def _parent(context: AgentRequestContext, channel_id: int,
                  *, private: bool) -> Any:
    channel = await resolve_channel(context, channel_id)
    if not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
        raise DiscordActionRefused("Choose a text or forum channel for the thread.")
    check_view_access(channel, context.member, context.guild.me)
    if private and isinstance(channel, discord.ForumChannel):
        raise DiscordActionRefused("Forum threads cannot be private.")
    permission = "create_private_threads" if private else "create_public_threads"
    # A forum post is created by sending its opening message.
    needed = (permission, "send_messages") if isinstance(channel, discord.ForumChannel) else (permission,)
    for who, actor in (("The requester", context.member), ("The bot", context.guild.me)):
        allowed = channel.permissions_for(actor)
        for name in needed:
            if not getattr(allowed, name, False):
                operation = "post in that forum" if name == "send_messages" else "create that kind of thread"
                raise DiscordActionRefused(
                    "Both you and the bot need permission to create that thread.",
                    cause="access_denied",
                    reason=f"{who} no longer has permission to {operation}.",
                )
    return channel


async def prepare_create_thread(context: AgentRequestContext,
                                arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    try:
        parent = await _parent(context, arguments["parent_channel_id"],
                               private=bool(arguments.get("private", False)))
    except DiscordActionRefused as error:
        return error.result()
    if isinstance(parent, discord.ForumChannel) and not arguments.get("initial_message"):
        return {"error": "A forum thread needs its opening message."}
    if isinstance(parent, discord.ForumChannel) and parent.flags.require_tag:
        return {"error": "This forum requires a tag. Use create_discord_forum_post."}
    if isinstance(parent, discord.TextChannel) and arguments.get("initial_message"):
        return {"error": "Post the opening message after creating the text thread."}
    name = arguments["name"].strip()
    private = bool(arguments.get("private", False))
    initial = arguments.get("initial_message")
    created_id: int | None = None

    async def recheck() -> str | None:
        await _parent(context, parent.id, private=private)
        return None

    async def run() -> ActionOutcome:
        nonlocal created_id
        live_parent = await _parent(context, parent.id, private=private)
        if isinstance(live_parent, discord.ForumChannel):
            created = await live_parent.create_thread(
                name=name, content=initial,
                allowed_mentions=discord.AllowedMentions.none(),
                reason=audit_reason(context.member),
            )
            thread = created.thread
        else:
            thread = await live_parent.create_thread(
                name=name, type=(discord.ChannelType.private_thread if private else
                                 discord.ChannelType.public_thread),
                reason=audit_reason(context.member),
            )
        created_id = thread.id
        return ActionOutcome(
            "complete", text=f"Created <#{thread.id}>.",
            after={"thread_id": thread.id},
            result={"thread_id": thread.id, "channel_id": thread.id},
        )

    async def verify() -> bool:
        if created_id is None:
            return False
        try:
            thread = await _thread(context, created_id, fresh=True)
        except (DiscordActionRefused, discord.NotFound):
            return False
        return thread.name == name

    lines = (ACTION_THREAD_CREATE_LINE.format(name=name, channel=parent.mention),)
    details = tuple(initial.split("\n")) if initial else ()
    context.state.proposed_changes.append(PreparedAction(
        "create_discord_thread", dict(arguments),
        ChangePreview(lines, recheck, summary=ACTION_THREAD_CREATE_LABEL,
                      result_label=ACTION_THREAD_NEW_LABEL.format(name=name), details=details,
                      message_body=slice(None), detail_sources=frozenset({parent.id})),
        run, verify=verify, permission="Manage Threads",
    ))
    return {"status": "confirmation_required"}


def _thread_change(operation: str, name: str | None = None) -> tuple[str, Any, str]:
    if operation == "rename":
        if not name or not name.strip():
            raise DiscordActionRefused("Choose a name for the thread.")
        return "name", name.strip(), f" to **{name.strip()}**"
    return {
        "archive": ("archived", True, ""),
        "unarchive": ("archived", False, ""),
        "lock": ("locked", True, ""),
        "unlock": ("locked", False, ""),
    }[operation]


async def _thread_value(context: AgentRequestContext, thread: Any, field: str) -> Any:
    if field == "name":
        return await context.bot.channel_renames.name(thread)
    return getattr(thread, field)


def _thread_update_action(context: AgentRequestContext, thread_id: int,
                          *, field: str, before: Any, after: Any,
                          operation: str, detail: str = "", undo: bool = False,
                          changed: bool = False,
                          created_here: bool = False) -> PreparedAction:
    verb, finished = ACTION_THREAD_ACTIONS[operation]
    owner_may = operation in ("rename", "archive", "unarchive")
    async def recheck() -> str | None:
        thread = await _thread(context, thread_id, fresh=True)
        await _check_thread_power(context, thread, owner_may=owner_may, created_here=created_here)
        live = await _thread_value(context, thread, field)
        if live == before:
            return None
        if field == "name":
            return "The thread's name has changed."
        if field == "archived":
            return "The thread is already archived." if live else "The thread is already open."
        return "The thread is already locked." if live else "The thread is already unlocked."

    async def run() -> ActionOutcome:
        thread = await _thread(context, thread_id, fresh=True)
        await _check_thread_power(context, thread, owner_may=owner_may, created_here=created_here)
        done = f"{finished} {label}{detail}."
        if field == "name":
            due_at = await context.bot.channel_renames.rename(
                thread, after, reason=audit_reason(context.member))
            if due_at:
                done = rename_notice(thread, due_at)
        elif field == "archived":
            await thread.edit(archived=after, reason=audit_reason(context.member))
        else:
            await edit_keeping_archived(thread, **{field: after}, reason=audit_reason(context.member))
        return ActionOutcome(
            "complete", text=done,
            after={field: after}, result={"thread_id": thread_id},
        )

    async def verify() -> bool:
        thread = await _thread(context, thread_id, fresh=True)
        return await _thread_value(context, thread, field) == after

    thread = context.guild.get_channel_or_thread(thread_id)
    label = thread.mention if thread is not None else f"<#{thread_id}>"
    lines = (ACTION_THREAD_UPDATE_LINE.format(
        action=verb, thread=label, detail=detail,
    ), *((ACTION_UNDO_CHANGED,) if changed else ()))
    return PreparedAction(
        "undo_discord_thread_update" if undo else "update_discord_thread",
        {"thread_id": thread_id, "operation": operation,
         **({"name": after} if field == "name" else {})},
        ChangePreview(lines, recheck, summary=ACTION_THREAD_UPDATE_LABEL,
                      before={field: before}, result_label=label,
                      detail_sources=frozenset({thread_id})),
        run, verify=verify, permission="Manage Threads",
    )


async def prepare_update_thread(context: AgentRequestContext,
                                arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    reference = arguments["thread_id"]
    if isinstance(reference, Mapping) and set(reference) == {"step", "path"}:
        try:
            field, after, detail = _thread_change(
                arguments["operation"], arguments.get("name"),
            )
        except DiscordActionRefused as error:
            return error.result()
        verb = ACTION_THREAD_ACTIONS[arguments["operation"]][0]
        try:
            label = earlier_result_label(context.state.proposed_changes, reference)
        except ValueError as error:
            return {"error": str(error)}
        created_here = _creates_thread(context.state.proposed_changes, reference)
        async def bind(results: Mapping[str, Mapping[str, Any]]) -> PreparedAction:
            thread_id = resolve_arguments({"thread_id": reference}, results)["thread_id"]
            if type(thread_id) is not int:
                raise DiscordActionRefused("The earlier action did not return a thread.")
            thread = await _thread(context, thread_id)
            return _thread_update_action(
                context, thread_id, field=field,
                before=await _thread_value(context, thread, field),
                after=after, operation=arguments["operation"], detail=detail,
                created_here=created_here,
            )
        async def recheck() -> None:
            return None
        async def unavailable() -> ActionOutcome:
            raise RuntimeError("The earlier action result was not bound")
        context.state.proposed_changes.append(PreparedAction(
            "update_discord_thread", dict(arguments),
            ChangePreview((ACTION_THREAD_UPDATE_LINE.format(
                action=verb, thread=label, detail=detail,
            ),), recheck, summary=ACTION_THREAD_UPDATE_LABEL,
            result_label=label),
            unavailable, permission="Manage Threads", bind=bind,
        ))
        return {"status": "confirmation_required"}
    try:
        thread = await _thread(context, reference)
        field, after, detail = _thread_change(
            arguments["operation"], arguments.get("name"),
        )
        await _check_thread_power(context, thread, owner_may=arguments["operation"] in (
            "rename", "archive", "unarchive"))
    except DiscordActionRefused as error:
        return error.result()
    before = await _thread_value(context, thread, field)
    if before == after:
        return {"status": "no_change"}
    context.state.proposed_changes.append(_thread_update_action(
        context, thread.id, field=field, before=before, after=after,
        operation=arguments["operation"], detail=detail,
    ))
    return {"status": "confirmation_required"}


async def prepare_thread_update_undo(context: AgentRequestContext,
                                     log: Mapping[str, Any]) -> PreparedAction:
    values = log["targets"]
    thread = await _thread(context, values["thread_id"])
    field = next(iter(log["before"]))
    expected = log["after"][field]
    previous = log["before"][field]
    operation = ("rename" if field == "name" else
                 ("archive" if previous else "unarchive") if field == "archived" else
                 ("lock" if previous else "unlock"))
    detail = f" to **{previous}**" if field == "name" else ""
    return _thread_update_action(
        context, thread.id, field=field, before=expected, after=previous,
        operation=operation, detail=detail, undo=True,
        changed=await _thread_value(context, thread, field) != expected,
    )


async def _member_ids(thread: Any) -> frozenset[int]:
    return frozenset(item.id for item in await thread.fetch_members())


def _thread_member_action(context: AgentRequestContext, thread_id: int,
                          member_id: int, *, add: bool, before: bool,
                          undo: bool = False, changed: bool = False,
                          created_here: bool = False) -> PreparedAction:
    verb, finished, relation = (ACTION_THREAD_MEMBER_ADD if add
                                else ACTION_THREAD_MEMBER_REMOVE)
    async def recheck() -> str | None:
        thread = await _thread(context, thread_id, fresh=True)
        await _check_thread_power(context, thread, owner_may=True, created_here=created_here)
        member = await resolve_member(context.guild, member_id, fresh=True)
        check_member(member, context.guild.me, requester=context.member, guild=context.guild)
        live = member_id in await _member_ids(thread)
        if live == before:
            return None
        return ("The member is already in the thread." if live
                else "The member is no longer in the thread.")

    async def run() -> ActionOutcome:
        thread = await _thread(context, thread_id, fresh=True)
        await _check_thread_power(context, thread, owner_may=True, created_here=created_here)
        member = await resolve_member(context.guild, member_id, fresh=True)
        check_member(member, context.guild.me, requester=context.member, guild=context.guild)
        if before != add:
            if add:
                await thread.add_user(member)
            else:
                await thread.remove_user(member)
        return ActionOutcome("complete",
                              text=f"{finished} {label_member} {relation} {label_thread}.",
                              after={"has_member": add},
                              result={"thread_id": thread_id})

    async def verify() -> bool:
        thread = await _thread(context, thread_id, fresh=True)
        return (member_id in await _member_ids(thread)) == add

    thread = context.guild.get_channel_or_thread(thread_id)
    member = context.guild.get_member(member_id)
    label_thread = thread.mention if thread is not None else f"<#{thread_id}>"
    label_member = member.mention if member is not None else f"<@{member_id}>"
    lines = (ACTION_THREAD_MEMBER_LINE.format(
        action=verb, member=label_member,
        relation=relation, thread=label_thread,
    ), *((ACTION_UNDO_CHANGED,) if changed else ()))
    return PreparedAction(
        "undo_discord_thread_member" if undo else "change_discord_thread_members",
        {"thread_id": thread_id, "member_id": member_id,
         "operation": "add" if add else "remove"},
        ChangePreview(lines, recheck, summary=ACTION_THREAD_MEMBER_LABEL,
                      before={"has_member": before}, result_label=label_thread,
                      detail_sources=frozenset({thread_id})),
        run, verify=verify, permission="Manage Threads",
    )


async def prepare_thread_members(context: AgentRequestContext,
                                 arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    reference = arguments["thread_id"]
    if isinstance(reference, Mapping) and set(reference) == {"step", "path"}:
        add = arguments["operation"] == "add"
        try:
            label = earlier_result_label(context.state.proposed_changes, reference)
        except ValueError as error:
            return {"error": str(error)}
        created_here = _creates_thread(context.state.proposed_changes, reference)
        selected = []
        try:
            for member_id in arguments["member_ids"]:
                member = await resolve_member(context.guild, member_id)
                check_member(member, context.guild.me,
                    requester=context.member, guild=context.guild)
                selected.append(member)
        except DiscordActionRefused as error:
            return error.result()
        for member in selected:
            async def bind(results: Mapping[str, Mapping[str, Any]],
                           member_id: int = member.id) -> PreparedAction:
                thread_id = resolve_arguments({"thread_id": reference}, results)["thread_id"]
                if type(thread_id) is not int:
                    raise DiscordActionRefused("The earlier action did not return a thread.")
                thread = await _thread(context, thread_id)
                before = member_id in await _member_ids(thread)
                return _thread_member_action(
                    context, thread_id, member_id, add=add, before=before,
                    created_here=created_here,
                )
            async def recheck() -> None:
                return None
            async def unavailable() -> ActionOutcome:
                raise RuntimeError("The earlier action result was not bound")
            verb, _, relation = (ACTION_THREAD_MEMBER_ADD if add
                                 else ACTION_THREAD_MEMBER_REMOVE)
            context.state.proposed_changes.append(PreparedAction(
                "change_discord_thread_members",
                {"thread_id": dict(reference), "member_id": member.id,
                 "operation": arguments["operation"]},
                ChangePreview((ACTION_THREAD_MEMBER_LINE.format(
                    action=verb, member=member.mention, relation=relation,
                    thread=label,
                ),), recheck, summary=ACTION_THREAD_MEMBER_LABEL,
                result_label=label),
                unavailable, permission="Manage Threads", bind=bind,
            ))
        return {"status": "confirmation_required"}
    try:
        thread = await _thread(context, reference)
        await _check_thread_power(context, thread, owner_may=True)
        present = await _member_ids(thread)
        selected = []
        for member_id in arguments["member_ids"]:
            member = await resolve_member(context.guild, member_id)
            check_member(member, context.guild.me, requester=context.member, guild=context.guild)
            add = arguments["operation"] == "add"
            if (member_id in present) != add:
                selected.append(member_id)
    except DiscordActionRefused as error:
        return error.result()
    for member_id in selected:
        context.state.proposed_changes.append(_thread_member_action(
            context, thread.id, member_id, add=add, before=not add,
        ))
    return {"status": "confirmation_required" if selected else "no_change"}


async def prepare_thread_member_undo(context: AgentRequestContext,
                                     log: Mapping[str, Any]) -> PreparedAction:
    values = log["targets"]
    thread = await _thread(context, values["thread_id"])
    present = values["member_id"] in await _member_ids(thread)
    expected = log["after"]["has_member"]
    return _thread_member_action(
        context, thread.id, values["member_id"],
        add=log["before"]["has_member"], before=expected,
        undo=True, changed=present != expected,
    )


UNDO_HANDLERS = {
    'update_discord_thread': prepare_thread_update_undo,
    'undo_discord_thread_update': prepare_thread_update_undo,
    'change_discord_thread_members': prepare_thread_member_undo,
    'undo_discord_thread_member': prepare_thread_member_undo,
}
