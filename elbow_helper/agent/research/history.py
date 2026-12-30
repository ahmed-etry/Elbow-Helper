"""Discord history tools with asker-specific permission enforcement."""

from __future__ import annotations

from typing import Any
from typing import Mapping
from datetime import datetime, timezone
import json
import math
from types import SimpleNamespace
from dataclasses import replace

from .cursors import scope_digest as _scope_digest

import discord


from elbow_helper.agent.safety.access import accessible_message_channel, can_access_message_channel, hidden_matches, message_channel_unavailable
from elbow_helper.agent.engine.models import AgentRequestContext
from elbow_helper.agent.conversation.text import forwarded_message_text, message_text
from elbow_helper.agent.conversation.transcripts import ALLOWANCE_REFUSED, allowance_refusals
from elbow_helper.agent.discord_actions.safety import post_access
from elbow_helper.agent.discord_actions.gif_library import own_message_text, sent_gif_name_lines, with_sent_gifs
from elbow_helper.agent.engine.validation import bounded_int, invalid_arguments
from elbow_helper.agent.engine.validation import positive_int
from .history_cache import history_page
from .dates import search_date, message_time


SEARCH_RESULT_LIMIT = 25
CHANNEL_RESULT_LIMIT = 20
CONTEXT_MESSAGE_LIMIT = 50
HISTORY_PAGE_LIMIT = 25
INTERACTIVE_HISTORY_PAGE_LIMIT = 100
HISTORY_MESSAGE_CHARACTER_BUDGET = 12_000
COMPLETE_HISTORY_CHARACTER_BUDGET = 48_000


def discussion_envelope_characters() -> int:
    """Room a result keeps beyond its rows: what a tool result allows over a plain history read."""
    from elbow_helper.agent.engine.budgets import MAX_TOOL_RESULT_CHARACTERS
    return MAX_TOOL_RESULT_CHARACTERS - HISTORY_MESSAGE_CHARACTER_BUDGET


def _search_snapshots(message):
    return tuple(SimpleNamespace(
        content=snapshot.get("content") or "",
        embeds=[discord.Embed.from_dict(item) for item in (snapshot.get("embeds") or ())
                if isinstance(item, dict)],
        attachments=[SimpleNamespace(filename=item["filename"], content_type=item.get("content_type"))
                     for item in (snapshot.get("attachments") or ())
                     if isinstance(item, dict) and isinstance(item.get("filename"), str)],
    ) for snapshot in getattr(message, "message_snapshots", ()))


def search_message_text(message, guild) -> str:
    own = message.author_id == guild.me.id
    names = list(message.attachment_names)
    if own:
        names = [name for name in names if not sent_gif_name_lines([name])]
    text = message_text(SimpleNamespace(
        content=message.content,
        embeds=[discord.Embed.from_dict(item) for item in message.embeds],
        attachments=[SimpleNamespace(filename=name) for name in names],
        message_snapshots=_search_snapshots(message),
        guild=guild,
    ))
    return with_sent_gifs(text, message.attachment_names) if own else text


def history_content(message, guild, complete_content: bool) -> str:
    if not complete_content:
        return search_message_text(message, guild)
    forwarded = forwarded_message_text(SimpleNamespace(message_snapshots=_search_snapshots(message), guild=guild))
    content = "\n".join(filter(None, (message.content, forwarded)))
    if message.author_id == guild.me.id:
        return with_sent_gifs(content, message.attachment_names)
    return content


def message_author_name(message, guild) -> str:
    member = guild.get_member(message.author_id)
    return getattr(member, "display_name", message.author_name)


async def read_discord_channel_history(
    context: AgentRequestContext,
    arguments: Mapping[str, Any], *, complete_content: bool = False, whole_period: bool = False,
) -> Mapping[str, Any]:
    if arguments.get('fresh'):
        context = replace(context, fresh_reads=True)
    # A cursor already issued in this request carries its original window and
    # author selection. Omitting them avoids copying or changing the window.
    if "text_filter" in arguments:
        return {"error": "Read conversation chunks without a text filter; select relevant messages by meaning."}
    token = arguments.get("cursor")
    saved = context.state.history_cursors.get(token) if isinstance(token, str) else None
    if saved is not None:
        # The cursor already holds its period and filters. Repeating them is
        # harmless; naming different ones contradicts it.
        clashes = _cursor_clashes(saved, arguments)
        if clashes:
            return {"error": (
                "That continuation cursor does not match this channel history "
                "period and its filters. Drop " + " and ".join(clashes) + " to continue it."
            )}
        arguments = {**saved, **arguments}
    pages = arguments.get("pages", 1)
    if type(pages) is not int or not 1 <= pages <= 8:
        return {"error": "Choose between one and eight history pages."}
    # A conversation period is read whole, as far as the result may carry it.
    if whole_period and (arguments.get("after") is not None or arguments.get("before") is not None):
        pages = 8
    result = None
    # A plain read returns the whole window; the result pager splits it. Only
    # conversation chunks (complete_content) are sized here.
    remaining = COMPLETE_HISTORY_CHARACTER_BUDGET if complete_content else math.inf
    used = 0
    page_arguments = dict(arguments)
    for _ in range(pages):
        reserve = getattr(context, "reserve_search_page", None)
        if whole_period and reserve is not None:
            # Rows must fit what the request can still carry, or delivery cuts
            # them and the cursor would skip the cut rows.
            available = await reserve(used) - discussion_envelope_characters()
            if available <= 0:
                if result is None:
                    return {"error": "The request reached its evidence limit."}
                result["coverage"]["stopped_at_request_budget"] = True
                break
            remaining = min(remaining, available)
        page = await _read_history_page(context, page_arguments, character_budget=remaining,
                                        **({"complete_content": True} if complete_content else {}))
        if "error" in page:
            # Access failures must discard earlier pages, too.
            return page
        batch = page["messages"]
        characters = sum(_row_characters(row, complete_content) for row in batch)
        remaining -= characters
        used += characters
        if result is None:
            result = page
        else:
            result["messages"].extend(batch)
            previous = result["coverage"]
            coverage = page["coverage"]
            for field in ("scanned_messages_in_window", "returned_messages", "scanned_count", "matched_count"):
                previous[field] += coverage[field]
            for field in ("next_cursor", "reached_requested_start", "stopped_at_message_budget"):
                previous[field] = coverage[field]
        cursor = page["coverage"]["next_cursor"]
        if (cursor is None or remaining <= 0 or page["coverage"]["scanned_count"] == 0
                or page["coverage"]["stopped_at_message_budget"]):
            break
        page_arguments["cursor"] = cursor
    cursor = result["coverage"]["next_cursor"]
    if cursor is not None:
        context.state.history_cursors[cursor] = {
            key: value for key, value in arguments.items()
            if key in ("channel_id", "after", "before", "author_id")
        }
    result["coverage"]["pages_scanned"] = _ + 1
    if whole_period and result["messages"] and not result["coverage"]["reached_requested_start"]:
        # The oldest message read bounds what is still unread.
        result["coverage"]["unread_period"] = {
            "after": result["coverage"]["requested_after"],
            "before": result["messages"][-1]["timestamp"],
        }
    return result


def forum_history_refusal(channel: Any) -> dict[str, Any] | None:
    """A forum holds posts, and each post is a thread with its own history."""
    if not isinstance(channel, discord.ForumChannel):
        return None
    return {"error": "This is a forum. Search it with search_discord_messages, or list its posts with "
                     "find_discord_threads and read each one.", "cause": "invalid_arguments"}


def _row_characters(row, complete_content):
    """Size of a row as the model receives it: values only, with the reply column always counted."""
    if complete_content:
        row = {**row, "reply_to_message_id": row.get("reply_to_message_id")}
        row = list(readable_history_row(row).values())
    return len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))) + 1


def _cursor_clashes(saved, arguments):
    """Arguments that name a different channel, period or author than the cursor was issued for."""
    clashes = []
    for key in ("channel_id", "after", "before", "author_id"):
        if key not in arguments:
            continue
        given, issued = arguments[key], saved.get(key)
        if key in ("after", "before"):
            try:
                given, issued = search_date(given), search_date(issued)
            except (ValueError, TypeError, AttributeError):
                pass
        if given != issued:
            clashes.append(key)
    return clashes


async def _read_history_page(context, arguments, *, character_budget, complete_content=False):
    channel_id = positive_int(arguments.get("channel_id"))
    author_id = arguments.get("author_id")
    if channel_id is None or (
        author_id is not None and positive_int(author_id) is None
    ):
        return {"error": "Valid channel and author IDs are required."}
    channel = await accessible_message_channel(context, channel_id)
    if channel is None:
        return message_channel_unavailable(context, channel_id)
    if refusal := forum_history_refusal(channel):
        return refusal
    try:
        after = search_date(arguments.get("after"))
        before = search_date(arguments.get("before"))
        effective_before = before or message_time(context)
        if after is not None and after >= effective_before:
            raise ValueError("Invalid history period")
    except ValueError:
        return {
            "error": (
                "Use a valid ISO 8601 start before the requested history end."
            )
        }
    after_id = discord.utils.time_snowflake(after) - 1 if after is not None else 0
    requested_before_id = (
        discord.utils.time_snowflake(before) if before is not None else None
    )
    if after_id < 0:
        return {"error": "The requested history start is outside Discord history."}
    base_scope = {
        "guild_id": context.guild.id,
        "channel_id": channel_id,
        "author_id": author_id,
        "after_id": after_id,
        "requested_before_id": requested_before_id,
    }
    try:
        page_before_id, cursor_scope = _historycursor_state(
            arguments.get("cursor"), base_scope,
            requested_before_id or request_message_boundary(context),
        )
    except ValueError:
        return {
            "error": (
                "That continuation cursor does not match this channel history "
                "period and its filters."
            )
        }
    limit = bounded_int(
        arguments.get("limit"), default=HISTORY_PAGE_LIMIT,
        minimum=1, maximum=INTERACTIVE_HISTORY_PAGE_LIMIT,
    )
    page = await history_page(context,
        channel_id=channel_id, before_id=page_before_id,
        after_id=after_id, limit=limit, refresh_head=not arguments.get('cursor'),
    )
    if await accessible_message_channel(context, channel_id) is None:
        return message_channel_unavailable(context, channel_id)
    if (
        page.before_id != page_before_id
        or page.after_id != after_id
        or page.limit != limit
        or page.reached_window_start != (page.next_before_id is None)
        or (
            page.next_before_id is not None
            and not after_id < page.next_before_id < page_before_id
        )
        or any(
            message.channel_id != channel_id
            or not after_id < message.message_id < page_before_id
            for message in page.messages
        )
    ):
        return {
            "error": "Discord returned messages outside the requested history scope."
        }
    refused = await allowance_refusals(context, (message.message_id for message in page.messages))
    messages = []
    message_characters = 0
    scanned_messages = 0
    stopped_at_message_budget = False
    next_before_id = page.next_before_id
    for message in page.messages:
        if author_id is not None and message.author_id != author_id:
            scanned_messages += 1
            continue
        content = history_content(message, context.guild, complete_content)
        if complete_content:
            # The channel and content status hold for the whole chunk.
            entry = {
                "message_id": message.message_id,
                "author_id": message.author_id,
                "author": message_author_name(message, context.guild),
                "timestamp": message.timestamp,
                "content": content,
                "source": jump_url(context.guild.id, channel_id, message.message_id),
            }
            if message.reply_to_message_id is not None:
                entry["reply_to_message_id"] = message.reply_to_message_id
            if message.embeds:
                entry["embeds"] = readable_embeds(message.embeds)
            if message.attachment_names:
                entry["attachment_names"] = list(message.attachment_names)
        else:
            entry = {
                "message_id": message.message_id,
                "channel_id": channel_id,
                "channel": getattr(channel, "name", str(channel_id)),
                "author_id": message.author_id,
                "author": message_author_name(message, context.guild),
                "timestamp": message.timestamp,
                "content": content,
                "content_complete": True,
                "source": jump_url(context.guild.id, channel_id, message.message_id),
            }
            if message.reply_to_message_id is not None:
                entry["reply_to_message_id"] = message.reply_to_message_id
        if message.message_id in refused:
            entry.update(ALLOWANCE_REFUSED)
        # Complete family chunks are encoded as columns and rows for the model.
        # Budget that readable representation rather than repeating every JSON
        # field name for every short chat message.
        entry_characters = _row_characters(entry, complete_content)
        if (message_characters + entry_characters > character_budget
                and (messages or character_budget < HISTORY_MESSAGE_CHARACTER_BUDGET)):
            # Discord pages are newest first. Resume immediately before the
            # last examined message, including filtered-out authors, so no
            # omitted matching message is skipped when a large page is cut.
            next_before_id = (page.messages[scanned_messages - 1].message_id
                              if scanned_messages else page_before_id)
            stopped_at_message_budget = True
            break
        messages.append(entry)
        message_characters += entry_characters
        scanned_messages += 1
    context.state.source_channels.add(channel_id)
    return {
        "channel_id": channel_id,
        "channel": getattr(channel, "name", str(channel_id)),
        "messages": messages,
        "coverage": {
            "order": "newest_first",
            "requested_after": after.isoformat() if after is not None else None,
            "requested_before": before.isoformat() if before is not None else None,
            "window_after_message_id": after_id,
            "snapshot_before_message_id": cursor_scope["effective_before_id"],
            "page_before_message_id": page.before_id,
            "scanned_messages_in_window": scanned_messages,
            "returned_messages": len(messages),
            "scanned_count": scanned_messages,
            "matched_count": len(messages),
            "stopped_at_message_budget": stopped_at_message_budget,
            "next_cursor": (
                _history_cursor(next_before_id, cursor_scope)
                if next_before_id is not None else None
            ),
            "reached_requested_start": next_before_id is None,
            "covers_currently_available_messages_only": True,
        },
    }


def readable_embeds(embeds):
    """Keep all embed text, excluding binary placeholders and media transport metadata."""
    rows = []
    for embed in embeds:
        row = {key: embed[key] for key in ("title", "description") if key in embed}
        for key, field in (("author", "name"), ("footer", "text")):
            if field in embed.get(key, {}):
                row[key] = {field: embed[key][field]}
        if embed.get("fields"):
            row["fields"] = [{key: field[key] for key in ("name", "value") if key in field}
                             for field in embed["fields"]]
        if row:
            rows.append(row)
    return rows


def readable_history_row(row):
    """Channel and content-status metadata are shared by the whole chunk."""
    return {key: value for key, value in row.items()
            if key not in ("channel_id", "channel", "content_complete", "attachment_contents_read")}


def cursor_state(
    value: Any,
    base_scope: Mapping[str, Any],
    default_max_id: int,
) -> tuple[int, int, dict[str, Any]]:
    if value is None:
        scope = {**base_scope, "effective_max_id": default_max_id}
        return 0, default_max_id, scope
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid Discord search cursor")
    parts = value.split(".")
    if (
        len(parts) != 4
        or parts[0] != "v1"
        or not parts[1].isdigit()
        or not parts[2].isdigit()
    ):
        raise ValueError("Invalid Discord search cursor")
    offset = int(parts[1])
    max_id = int(parts[2])
    scope = {**base_scope, "effective_max_id": max_id}
    if (
        not 0 <= offset <= 9_975
        or max_id <= 0
        or parts[3] != _scope_digest(scope)
    ):
        raise ValueError("Invalid Discord search cursor")
    return offset, max_id, scope


def search_cursor(offset: int, scope: Mapping[str, Any]) -> str:
    return (
        f"v1.{offset}.{scope['effective_max_id']}.{_scope_digest(scope)}"
    )


def _historycursor_state(
    value: Any,
    base_scope: Mapping[str, Any],
    default_before_id: int,
) -> tuple[int, dict[str, Any]]:
    if value is None:
        if default_before_id <= base_scope["after_id"]:
            raise ValueError("Invalid Discord history window")
        scope = {**base_scope, "effective_before_id": default_before_id}
        return default_before_id, scope
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid Discord history cursor")
    parts = value.split(".")
    if (
        len(parts) != 4
        or parts[0] != "h1"
        or not parts[1].isdigit()
        or not parts[2].isdigit()
    ):
        raise ValueError("Invalid Discord history cursor")
    page_before_id = int(parts[1])
    effective_before_id = int(parts[2])
    scope = {**base_scope, "effective_before_id": effective_before_id}
    if (
        not base_scope["after_id"] < page_before_id < effective_before_id
        or parts[3] != _scope_digest(scope)
    ):
        raise ValueError("Invalid Discord history cursor")
    return page_before_id, scope


def _history_cursor(before_id: int, scope: Mapping[str, Any]) -> str:
    return (
        f"h1.{before_id}.{scope['effective_before_id']}."
        f"{_scope_digest(scope)}"
    )


def request_message_boundary(context: AgentRequestContext) -> int:
    message_id = getattr(context.source_message, "id", None)
    if type(message_id) is int and message_id > 0:
        return message_id
    created_at = getattr(context.source_message, "created_at", None)
    if not isinstance(created_at, datetime):
        raise ValueError("Missing Discord search snapshot boundary")
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return discord.utils.time_snowflake(created_at.astimezone(timezone.utc))


def _channel_entry(context: AgentRequestContext, channel_id: int, name: str, channel: Any) -> dict[str, Any]:
    """Reading a channel is checked separately; viewing and posting are reported for the asker and the bot separately."""
    return {"channel_id": channel_id, "name": name,
            **post_access(channel, context.guild.get_member(context.member.id), context.guild.me)}


async def find_discord_channels(context: AgentRequestContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    query = str(arguments["query"]).strip().casefold()
    numeric = query.removeprefix("<#").removesuffix(">")
    if numeric.isdecimal():
        channel = await accessible_message_channel(context, int(numeric))
        if channel is None:
            return {"channels": [], "matched_count": 0, "next_offset": None,
                    **hidden_matches(context, (int(numeric),))}
        context.state.source_channels.add(channel.id)
        return {"channels": [_channel_entry(context, channel.id, channel.name, channel)], "matched_count": 1,
                "next_offset": None}
    channels, left_out = [], []
    for channel in (*context.guild.channels, *context.guild.threads):
        name = str(getattr(channel, "name", ""))
        if query.lstrip("#") not in name.casefold():
            continue
        if await can_access_message_channel(context, channel, relevant=bool(query)):
            channels.append(_channel_entry(context, channel.id, name, channel))
        elif query:
            left_out.append(channel.id)
    offset = arguments.get("offset", 0)
    page = channels[offset:offset + CHANNEL_RESULT_LIMIT]
    context.state.source_channels.update(item["channel_id"] for item in page)
    end = offset + len(page)
    return {"channels": page, "matched_count": len(channels),
            "next_offset": end if end < len(channels) else None, **hidden_matches(context, left_out)}


async def read_message_context(
    context: AgentRequestContext,
    arguments: Mapping[str, Any], *, complete_content: bool = False,
) -> Mapping[str, Any]:
    channel_id = positive_int(arguments.get("channel_id"))
    message_id = positive_int(arguments.get("message_id"))
    if channel_id is None or message_id is None:
        return {"error": "Valid channel_id and message_id values are required."}
    channel = await accessible_message_channel(context, channel_id)
    if channel is None:
        return message_channel_unavailable(context, channel_id)
    history = getattr(channel, "history", None)
    if not callable(history):
        return {"error": "That Discord location does not expose message history."}
    limit = bounded_int(
        arguments.get("limit"),
        default=15,
        minimum=3,
        maximum=CONTEXT_MESSAGE_LIMIT,
    )
    dates = {}
    for key in ("after", "before"):
        try:
            dates[key] = search_date(arguments.get(key))
        except ValueError:
            return invalid_arguments(f"Use an ISO 8601 date or timestamp for {key}.", key)
    after, before = dates["after"], dates["before"]
    if after is not None or before is not None:
        if after is None or before is None:
            missing = "after" if after is None else "before"
            return {"error": f"Give after and before together; {missing} is missing.",
                    "cause": "invalid_arguments", "missing_fields": [missing]}
        if after >= before:
            return invalid_arguments("after must be earlier than before.", "after", "before")
        lower = discord.utils.time_snowflake(after) - 1
        upper = discord.utils.time_snowflake(before)
        if not lower < message_id < upper:
            return invalid_arguments("That message is outside the after-before period.", "after", "before")
        preceding = [message async for message in history(
            limit=limit // 2 + 1, after=discord.Object(id=lower),
            before=discord.Object(id=message_id + 1), oldest_first=False,
        )]
        following = [message async for message in history(
            limit=limit - len(preceding), after=discord.Object(id=message_id),
            before=discord.Object(id=upper), oldest_first=True,
        )]
        messages = [*reversed(preceding), *following]
    else:
        messages = [message async for message in history(
            limit=limit, around=discord.Object(id=message_id), oldest_first=True,
        )]
    anchor = next((message for message in messages if message.id == message_id), None)
    reply_target = await _read_reply_target(
        context.guild.id, channel, anchor, messages, after=after, before=before, complete_content=complete_content,
    ) if anchor is not None else None
    if await accessible_message_channel(context, channel_id) is None:
        return message_channel_unavailable(context, channel_id)
    evidence = [
        {**discord_message_evidence(context.guild.id, message, complete_content=complete_content),
         "is_requested_message": message.id == message_id}
        for message in messages
    ]
    shown = [*evidence]
    if reply_target is not None and reply_target["status"] == "read":
        shown.append(reply_target)
    refused = await allowance_refusals(context, (entry["message_id"] for entry in shown))
    for entry in shown:
        if entry["message_id"] in refused:
            entry.update(ALLOWANCE_REFUSED)
    if await accessible_message_channel(context, channel_id) is None:
        return message_channel_unavailable(context, channel_id)
    context.state.source_channels.add(channel_id)
    return {
        "channel_id": channel_id,
        "channel": getattr(channel, "name", str(channel_id)),
        "requested_message_id": message_id,
        "requested_message_found": anchor is not None,
        "reply_target": reply_target,
        "messages": evidence,
    }


async def _read_reply_target(guild_id, channel, anchor, messages, *, after, before, complete_content=False):
    """Resolve one explicit same-channel reply, independently of nearby topics."""
    target_id = discord_message_evidence(guild_id, anchor).get("reply_to_message_id")
    if target_id is None:
        return None
    if after is not None and not (
        discord.utils.time_snowflake(after) - 1 < target_id < discord.utils.time_snowflake(before)
    ):
        return {"message_id": target_id, "source": jump_url(guild_id, channel.id, target_id),
                "status": "outside_requested_period"}
    target = next((message for message in messages if message.id == target_id), None)
    if target is None:
        fetch = getattr(channel, "fetch_message", None)
        if callable(fetch):
            try:
                target = await fetch(target_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                target = None
    if (target is None or target.id != target_id
            or target.channel.id != channel.id):
        return {"message_id": target_id, "source": jump_url(guild_id, channel.id, target_id), "status": "unavailable"}
    return {**discord_message_evidence(guild_id, target, complete_content=complete_content), "status": "read"}


async def searchable_channel_ids(context: AgentRequestContext, *, limit: int | None = 500) -> tuple[int, ...]:
    allowed = []
    for channel in (*context.guild.channels, *context.guild.threads):
        if isinstance(channel, (discord.CategoryChannel, discord.StageChannel, discord.VoiceChannel)):
            continue
        if await can_access_message_channel(context, channel, relevant=False):
            allowed.append(channel.id)
            if limit is not None and len(allowed) >= limit:
                break
    return tuple(allowed)


def discord_message_evidence(guild_id: int, message: discord.Message, *, complete_content=False) -> dict[str, Any]:
    content = ("\n".join(filter(None, (getattr(message, "content", ""), forwarded_message_text(message))))
               if complete_content else message_text(message))
    if message.author.id == getattr(getattr(getattr(message, "guild", None), "me", None), "id", None):
        if not complete_content:
            content = own_message_text(message)
        else:
            content = with_sent_gifs(content, (item.filename for item in getattr(message, "attachments", ())))
    entry = {
        "message_id": message.id,
        "author_id": message.author.id,
        "author": message.author.display_name,
        "timestamp": message.created_at.isoformat(),
        "content": content,
        "content_complete": True,
        "source": jump_url(guild_id, message.channel.id, message.id),
    }
    if complete_content:
        entry.update(content_complete=True, mentioned_member_ids=list(getattr(message, "raw_mentions", ())),
                     mentioned_members=[{'member_id': member.id, 'display_name': member.display_name}
                                        for member in getattr(message, 'mentions', ())],
                     embeds=readable_embeds(embed.to_dict() for embed in getattr(message, "embeds", ())),
                     attachment_contents_read=False,
                     attachments=[{"filename": item.filename, "url": getattr(item, "url", None),
                                   "size": getattr(item, "size", None)}
                                  for item in getattr(message, "attachments", ())])
    reference = getattr(message, "reference", None)
    target = getattr(reference, "message_id", None)
    reference_channel = getattr(reference, "channel_id", None) or message.channel.id
    reference_type = getattr(reference, "type", discord.MessageReferenceType.default)
    if (type(target) is int and target > 0 and reference_channel == message.channel.id
            and reference_type == discord.MessageReferenceType.default):
        entry["reply_to_message_id"] = target
    return entry


def jump_url(guild_id: int, channel_id: int, message_id: int) -> str:
    return f"https://discord.com/channels/{guild_id}/{channel_id}/{message_id}"
