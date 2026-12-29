"""Shape lookup results for the model: whole rows, each war list once, names for machine words, row pages."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json
import re

from elbow_helper.agent.safety.access import READ_ACCESS_ROLE_SETS

from .names import access_labels, named

WAR_NUMBERS = "The n of each of the row's wars in war_aliases."
# query_bot_data's rows are the asker's own SQL output and stay as stored.
SQL_OUTPUT = ("rows", "columns")
# Lookups that read a stretch of one channel, and the list their messages are in.
CHAT_LISTS = {"read_discord_channel_history": "messages", "read_message_context": "messages",
              "read_conversation_evidence": "rows", "search_discord_messages": "matches"}
REPLY_QUOTE = 80
# In a quote, an emoji or a mentioned member reads as its name alone; the message itself keeps the IDs.
QUOTE_IDS = re.compile(r"<a?(:\w+:)\d+>| \(member_id=\d+\)")


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _size(value):
    return len(_json(value).encode("utf-8"))


def shape(context, arguments, result, *, name=None):
    """What the model is shown for one lookup result."""
    if not isinstance(result, dict):
        return result
    skip = SQL_OUTPUT if name == "query_bot_data" else ()
    labels = access_labels(context.guild, READ_ACCESS_ROLE_SETS)
    if "error" in result:
        return named(result, labels, skip=skip)
    if result.get('kind') == 'family':
        result = {key: value for key, value in result.items()
                  if key not in ('next_cursor', 'next_offset')}
    if name in CHAT_LISTS and not _picks_messages(result):
        result = _chat(result, CHAT_LISTS[name])
    elif result.get('family') == 'read_recruitment_pipeline' and result.get('stage') == 'ticket_evidence':
        result = _chat(result, 'rows')
        if result.get('channel_id') and 'message_link' in result:
            for message in result['rows']:
                if message.get('ticket_channel_id') == result['channel_id']:
                    del message['ticket_channel_id']
    return named(_war_lists_once(result), labels, skip=skip)


def _picks_messages(result):
    """Whether a search chose messages by word or person. By channel and dates alone it reads them all."""
    filters = result.get("filters")
    return bool(result.get("query")) or isinstance(filters, dict) and any(
        filters.get(field) for field in ("query", "author_id", "author_ids", "mentions"))


def _chat(result, key):
    """A stretch of one channel as a person reads it: oldest first, who spoke, and who they were answering.

    What every message repeats (its channel, link and author ID) is given once, beside the list.
    """
    rows = result.get(key)
    if not isinstance(rows, list) or not rows or not all(
            isinstance(row, dict) and {"message_id", "author_id", "author", "timestamp", "content"} <= row.keys()
            and str(row.get("source")).endswith(f"/{row['message_id']}") for row in rows):
        return result
    channels = {row["source"].rpartition("/")[0] for row in rows}
    if len(channels) != 1:
        return result
    owners = defaultdict(set)
    for row in rows:
        owners[row["author"]].add(row["author_id"])

    def speaker(row):
        return row["author"] if len(owners[row["author"]]) == 1 else f"{row['author']} ({row['author_id']})"

    by_id = {row["message_id"]: row for row in rows}
    messages = []
    for row in sorted(rows, key=lambda row: row["message_id"]):
        sent = datetime.fromisoformat(row["timestamp"]).astimezone(timezone.utc)
        message = {"message_id": row["message_id"], "time": f"{sent:%Y-%m-%d %H:%M}", "author": speaker(row)}
        target = by_id.get(row.get("reply_to_message_id"))
        if target is not None:
            quote = " ".join(QUOTE_IDS.sub(lambda found: found[1] or "", target["content"]).split())
            quote = quote[:REPLY_QUOTE] + "…" if len(quote) > REPLY_QUOTE else quote
            message["replying_to"] = f"{speaker(target)}: {quote}"
        elif row.get("reply_to_message_id"):
            message["reply_to_message_id"] = row["reply_to_message_id"]
        message["content"] = row["content"]
        message.update({field: value for field, value in row.items() if field not in (
            "message_id", "timestamp", "author", "author_id", "content", "reply_to_message_id",
            "source", "channel_id", "channel") and value not in (None, [], "")
            and (field, value) not in (("content_complete", True), ("is_requested_message", False),
                                       ("attachment_contents_read", False))})
        messages.append(message)
    shown = {**result, key: messages, "message_order": "oldest first, times in UTC",
             "message_link": f"{channels.pop()}/<message_id>",
             "author_ids": {speaker(row): row["author_id"] for row in rows}}
    coverage = result.get("coverage")
    if isinstance(coverage, dict):
        shown["coverage"] = {field: value for field, value in coverage.items()
                             if field not in ("order", "source_order")}
        # Reads go back from the newest message, so what is left is always before the first one shown.
        saved = result.get("total_rows", 0) - result.get("offset", 0) - len(rows)
        if saved > 0:
            shown["not_read_yet"] = (f"{saved} messages of this read, before the first one here. The same report_id "
                                     f"with offset {result.get('offset', 0) + len(rows)} shows them.")
        elif coverage.get("next_cursor"):
            start = coverage.get("requested_after") or (result.get("filters") or {}).get("after")
            shown["not_read_yet"] = (f"Messages {f'from {start} ' if start else ''}up to {messages[0]['time']} UTC, "
                                     "before the first one here. The next cursor reads them.")
    return shown


def _war_lists_once(result):
    """Keep the war list in war_aliases only, and give each row its wars as numbers into it."""
    wars = result.get("war_aliases")
    if not isinstance(wars, list) or not wars or not all(
            isinstance(war, dict) and isinstance(war.get("war_id"), str) for war in wars):
        return result
    numbers, listed = {}, []
    for number, war in enumerate(wars, 1):
        aliases = war.get("aliases")
        for identifier in (war["war_id"], *(aliases if isinstance(aliases, list) else ())):
            numbers.setdefault(identifier, number)
        listed.append({"n": number, **{key: value for key, value in war.items()
                                        if key != "sources" and not (key == "aliases" and value == [war["war_id"]])}})
    result = {**result, "war_aliases": listed}
    every = set(range(1, len(wars) + 1))
    top = result.get("war_ids")
    if isinstance(top, list) and all(war in numbers for war in top) and {numbers[war] for war in top} == every:
        del result["war_ids"]
    rows = result.get("rows")
    if isinstance(rows, list):
        numbered = [_numbered_row(row, numbers) for row in rows]
        if numbered != rows:
            result["rows"] = numbered
            meanings = result.get("meanings")
            result["meanings"] = {**(meanings if isinstance(meanings, dict) else {}), "war_numbers": WAR_NUMBERS}
    return result


def _numbered_row(row, numbers):
    wars = row.get("war_ids") if isinstance(row, dict) else None
    if not isinstance(wars, list) or "war_numbers" in row or not all(war in numbers for war in wars):
        return row
    return {("war_numbers" if key == "war_ids" else key):
            (sorted({numbers[war] for war in wars}) if key == "war_ids" else value)
            for key, value in row.items()}


def row_pages(result, page_bytes, *, result_id=''):
    """Page details once, then every list by whole items, including wire metadata."""
    if _size(result) <= page_bytes:
        return [(None, result)]
    lists = [key for key, value in result.items() if isinstance(value, list) and value]
    lists.sort(key=lambda key: (key != 'rows', -_size(result[key])))
    details = {key: value for key, value in result.items() if key not in lists}
    # Every page contains at least one field or list item. This upper bound
    # reserves enough digits for the final page count before grouping items.
    maximum = len(details) + sum(len(result[key]) for key in lists)

    def info(number, total, label):
        more = number < total
        return {'page': number, 'total_pages': total, 'next_page': number + 1 if more else None,
                'items': label, 'content': 'This page is included below' + ('; use next_page to continue.' if more else '.')}

    def size(content, label):
        return _size({'result_page': {'result_id': result_id,
                      **info(maximum - 1, maximum, label)}, **content})

    # Each list keeps its own order, but can fill gaps left by earlier lists.
    # In particular a whole oversized row must not strand the other lists on
    # separate pages or leave a details-only first page.
    groups = []

    def label(ranges):
        return '; '.join(f'{key} {first}-{last} of {total}'
                         for key, (first, last, total) in ranges.items()) or 'details'

    def page_at(index):
        if index == len(groups):
            groups.append({'content': {}, 'ranges': {}, 'bytes': 2})
        return groups[index]

    def fits(group, extra, ranges):
        return size({}, label(ranges)) + group['bytes'] - 2 + extra <= page_bytes

    index = 0
    for key, value in details.items():
        extra = _size(key) + 1 + _size(value)
        while True:
            group = page_at(index)
            added = extra + bool(group['content'])
            if not group['content'] or fits(group, added, group['ranges']):
                group['content'][key] = value
                group['bytes'] += added
                break
            index += 1
    for key in lists:
        index = 0
        items = result[key]
        for number, item in enumerate(items, 1):
            item_bytes = _size(item)
            while True:
                group = page_at(index)
                content, ranges = group['content'], group['ranges']
                selected = {**ranges, key: (ranges.get(key, (number,))[0], number, len(items))}
                extra = item_bytes + (1 if key in content else _size(key) + 3 + bool(content))
                if not content or fits(group, extra, selected):
                    content.setdefault(key, []).append(item)
                    group['ranges'] = selected
                    group['bytes'] += extra
                    break
                index += 1
    return [(info(number, len(groups), label(group['ranges'])), group['content'])
            for number, group in enumerate(groups, 1)]
