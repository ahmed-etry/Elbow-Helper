"""The conversation before this request, replayed to the model as its own earlier turns."""
from __future__ import annotations

from dataclasses import replace
import json
import re

import discord

from elbow_helper.agent.conversation.own_output import action_outcome
from elbow_helper.agent.conversation.reply_context import prepare_reply_context, reply_excerpt, turn_identity
from elbow_helper.agent.conversation.text import message_text
from elbow_helper.agent.conversation.transcripts import ALLOWANCE_REFUSED, allowance_refusals, request_metadata
from elbow_helper.agent.discord_actions.gif_library import describe_sent_gifs, own_message_text
from elbow_helper.agent.engine.social_reply import SOCIAL_REPLY_NAME
from elbow_helper.agent.files.images import earlier_images, message_with_images
from elbow_helper.agent.safety.access import accessible_message_channel, has_lookup_access, require_evidence_access


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _member_label(display_name, member_id):
    identifier = f"(member_id={member_id})" if member_id is not None else ""
    return " ".join(filter(None, (display_name, identifier)))


def question_with_asker(question, display_name, member_id):
    label = _member_label(display_name, member_id)
    return f"{label}: {question}" if label else question


def _retained_reply(anchor, history_labels):
    """Point back into authorized history without replaying the whole turn again."""
    turn = anchor.get("conversation")
    if not turn:
        return ""
    author = _member_label(turn["requester_name"], turn["requester_id"])
    target = f"The asker replied to {history_labels[anchor['message_id']]} {author}".rstrip()
    # Only quote the selected Discord message. Another part may carry the text.
    text = anchor.get("content")
    if not text:
        return target
    quote = _json(reply_excerpt(text))
    return f"{target}: {quote}"


async def resolve_reference(message):
    """The message this one replies to, only from the same channel."""
    reference = message.reference
    if reference is None or reference.message_id is None:
        return None
    if reference.channel_id is not None and reference.channel_id != message.channel.id:
        return None
    if isinstance(reference.resolved, discord.Message):
        resolved = reference.resolved
        if (getattr(getattr(resolved, "guild", None), "id", None) == message.guild.id
                and getattr(getattr(resolved, "channel", None), "id", None) == message.channel.id):
            return resolved
        return None
    try:
        return await message.channel.fetch_message(reference.message_id)
    except (discord.Forbidden, discord.NotFound, discord.HTTPException):
        return None


_REACTION_NOTE = re.compile(r"\[Reactions you added to the asker's message: ([^\]]*)\]\Z")


def _legacy_reactions(answer):
    """Saved before reactions had their own field: the emojis a reply's closing note named, and the reply without it."""
    lines = answer.split("\n")
    found = _REACTION_NOTE.match(lines[-1].strip())
    if found is None:
        return answer, ()
    return "\n".join(lines[:-1]), tuple(found.group(1).split())


def _ended_with_reply(output):
    """True when this result is a banter call's final line: the call is the whole reply, so no text follows it."""
    try:
        result = json.loads(output)
    except (TypeError, ValueError):
        return False
    return isinstance(result, dict) and ("sent" in result or "asked" in result)


def _reply_branch(turns, parents, anchor, member_id):
    """Keep the selected exchange and this member's earlier exchanges, including their ancestors."""
    if not parents or anchor is None:
        return turns, ()
    needed = {anchor}
    separate = set()
    found = False
    # Discord replies always point backwards. Each turn can have several delivered messages.
    for turn in reversed(turns):
        record = turn.record
        if record is None:
            continue
        request = record.request_message_id
        if anchor == request or anchor in record.reply_ids:
            found = True
        if request not in parents:
            continue
        if record.member_id == member_id or request in needed or needed.intersection(record.reply_ids):
            needed.add(parents[request])
        else:
            separate.add(request)
    if not found or not separate:
        return turns, ()
    branch, comments = [], []
    for turn in turns:
        if turn.record and turn.record.request_message_id in separate:
            comments.append(turn)
        elif turn.record or json.loads(turn.text).get("proposal_request_id") not in separate:
            # A Confirm card's outcome travels with the request that proposed it.
            branch.append(turn)
    return branch, comments


def _quoted_message(identifier, name, member_id, text):
    label = f"message {identifier} from {_member_label(name, member_id)}"
    return f"{label}: {_json(reply_excerpt(text))}" if text else label


def _reply_links(context, turns, parents, known):
    """Keep the original Discord author even when the parent was never a bot conversation turn."""
    channel_id = context.source_message.channel.id
    labels = {}
    for turn in turns:
        if channel_id not in turn.source_channels:
            continue
        reply = json.loads(turn.text).get("reply_to")
        if not reply or reply["channel_id"] != channel_id:
            continue
        request, _ = turn_identity(turn)
        parent = reply["message_id"]
        if request is None or parents.get(request, parent) != parent:
            continue
        parents[request] = parent
        if parent in known:
            continue
        author = reply["author"]
        labels[parent] = _quoted_message(parent, author["display_name"], author["member_id"], reply.get("quote"))

    # Older turns kept just the parent ID. Match it to a visible message, never to a nearby speaker.
    missing = set(parents.values()) - known - labels.keys()
    for row in context.state.local_messages:
        if row["message_id"] in missing:
            labels[row["message_id"]] = _quoted_message(
                row["message_id"], row["author"], row["author_id"], row.get("content"))
    return labels


def _other_comments(state, comments, parents, labels, refused):
    """Keep other members' words as quotes, without continuing the bot's exchanges with them."""
    rows = []
    for turn in comments:
        record = turn.record
        request = record.request_message_id
        state.source_channels.update(turn.source_channels)
        state.required_access.update(turn.required_access)
        target = labels.get(parents[request])
        rows.append({"from": json.loads(turn.text).get("asker"), "member_id": record.member_id,
                     "request_message_id": request, **({"replying_to": target} if target else {}),
                     "message": record.question, **(ALLOWANCE_REFUSED if request in refused else {})})
        labels[request] = f"message {request}"
        for reply_id in record.reply_ids:
            labels[reply_id] = f"your reply to message {request}"
    return ("Separate replies by other members, quoted for context only. "
            "Use read_conversation_history for the full exchanges.\n" + _json(rows))


async def prior_messages(context, referenced):
    await require_evidence_access(context)
    state = context.state
    authorized = state.authorized_history or ()
    parents, refused = await request_metadata(context, (turn_identity(turn)[0] for turn in authorized))
    known = set()
    for turn in context.history:
        request_id, reply_ids = turn_identity(turn)
        known.update((request_id, *reply_ids))
    history_labels = _reply_links(context, authorized, parents, known)
    reference = getattr(context.source_message, "reference", None)
    anchor = getattr(reference, "message_id", None)
    if getattr(reference, "channel_id", None) not in (None, context.source_message.channel.id):
        anchor = None
    branch, comments = _reply_branch(authorized, parents, anchor, context.member.id)
    pictures = await earlier_images(context, branch)
    # What came of each request's Confirm card, to go with the call that proposed it.
    outcomes = {}
    resolved_outcomes = set()
    for turn in branch:
        data = json.loads(turn.text) if turn.record is None else {}
        if (outcome := action_outcome(data)) is not None and type(data.get("proposal_request_id")) is int:
            outcomes.setdefault(data["proposal_request_id"], []).append(outcome)
    prior = []
    state.replayed_history.clear()
    own_turns = []
    other_speakers = False
    for index, turn in enumerate(branch):
        record = turn.record
        data = json.loads(turn.text)
        request_id, reply_ids = turn_identity(turn)
        # Match the exact message even if the same member got the same answer twice.
        label = f"[{index + 1}]"
        # A reply can point back past another member's exchange. Link only visible messages.
        target = history_labels.get(parents.get(request_id))
        state.replayed_history.append((turn, target))
        if request_id is not None:
            history_labels[request_id] = label
        for part, reply_id in enumerate(reply_ids, 1):
            position = f"part {part} of " if len(reply_ids) > 1 else ""
            history_labels[reply_id] = f"{position}your answer to {label}"
        if record is None and (outcome := action_outcome(data)) is not None:
            if request_id is None and type(data.get("proposal_request_id")) is int:
                request_id = data["proposal_request_id"]
            if request_id not in resolved_outcomes:
                # No retained proposal to attach it to (older records): the card's result as context, not as a reply.
                prior.append({"role": "user", "content": "Confirm card result: " + _json(outcome)})
        question = record.question if record else data.get("question")
        answer = record.delivered_answer if record else data.get("answer")
        images = pictures.get(index, ())
        if question or images:
            member_id = record.member_id if record else data.get("member_id")
            if member_id == context.member.id:
                own_turns.append(label)
            elif member_id is not None:
                other_speakers = True
            asker_line = question_with_asker(message_with_images(question or "", images), data.get("asker"), member_id)
            link = f" (replying to {target})" if target else ""
            message = {"role": "user", "content": f"{label}{link} {asker_line}"}
            if request_id in refused:
                message["content"] = _json(ALLOWANCE_REFUSED) + "\n" + message["content"]
            if images:
                message["images"] = images
            prior.append(message)
        replayed = False
        reply_was_call = False
        proposal = None
        for number, encoded in enumerate(record.lookup_results if record else data.get("lookup_results", ())):
            lookup = json.loads(encoded) if isinstance(encoded, str) else encoded
            requirements = frozenset(lookup["required_access"])
            sources = frozenset(lookup["source_channels"])
            if not has_lookup_access(context, requirements):
                continue
            if any([await accessible_message_channel(context, channel) is None for channel in sources]):
                continue
            state.required_access.update(requirements)
            state.source_channels.update(sources)
            state.knowledge_sources.update(lookup.get("knowledge_sources", ()))
            await require_evidence_access(context)
            call_id = f"prior_{request_id}_{number}"
            prior.extend((
                {"type": "function_call", "call_id": call_id, "name": lookup["capability"],
                 "arguments": _json(lookup["arguments"])},
                {"type": "function_call_output", "call_id": call_id, "output": lookup["output"]},
            ))
            if lookup.get("kind") == "action":
                replayed = True
                reply_was_call = reply_was_call or (
                    lookup["capability"] == SOCIAL_REPLY_NAME and _ended_with_reply(lookup["output"]))
                if lookup.get("confirm"):
                    proposal = prior[-1]
        if proposal is not None and request_id in outcomes:
            # The card ran or closed after the model's turn ended; its result tells how the proposal ended.
            later = outcomes[request_id]
            result = json.loads(proposal["output"])
            proposal["output"] = _json({**result, "after_confirm": later[0] if len(later) == 1 else later})
            resolved_outcomes.add(request_id)
        if answer and not replayed:
            # Saved before calls were kept: the reactions its closing note named are what react_to_request ran.
            reactions = record.reactions if record else data.get("reactions", ())
            if not reactions:
                answer, reactions = _legacy_reactions(answer)
            if reactions:
                call_id = f"prior_{request_id}_reactions"
                prior.extend((
                    {"type": "function_call", "call_id": call_id, "name": "react_to_request",
                     "arguments": _json({"emoji": list(reactions)})},
                    {"type": "function_call_output", "call_id": call_id, "output": _json({"reacted": True})},
                ))
        if answer and not reply_was_call:
            prior.append({"role": "assistant", "content": describe_sent_gifs(answer)})
        state.source_channels.update(turn.source_channels)
        state.required_access.update(turn.required_access)

    if referenced is not None and referenced.id in known and referenced.id not in history_labels:
        context = replace(context, attachment_sources=tuple(
            message for message in context.attachment_sources if message.id != referenced.id))
    await prepare_reply_context(context)

    channel_id = context.source_message.channel.id
    linked = []
    if referenced is not None and await accessible_message_channel(context, channel_id) is not None:
        seen = known | {context.source_message.id}
        item = referenced
        while item is not None and item.id not in seen:
            seen.add(item.id)
            if item.channel.id != channel_id:
                break
            own = item.author.id == context.guild.me.id
            content = own_message_text(item) if own else message_text(item)
            row = {"message_id": item.id, "author_id": item.author.id,
                   "author": item.author.display_name, "content": content, "source": item.jump_url,
                   "timestamp": item.created_at.isoformat()}
            # Context in a user entry, never the model's own voice, so it can't copy this format into a reply.
            label = f"You ({row['author']})" if own else _member_label(row["author"], row["author_id"])
            item = await resolve_reference(item)
            if item is not None and item.id in history_labels:
                label += f" (replying to {history_labels[item.id]})"
            linked.append((row, label))
    refused = await allowance_refusals(context, (row["message_id"] for row, _ in linked))
    state.local_messages = []
    reply_to = _retained_reply(state.reply_context, history_labels)
    for row, label in reversed(linked):
        status = ""
        if row["message_id"] in refused:
            row.update(ALLOWANCE_REFUSED)
            status = " " + _json(ALLOWANCE_REFUSED)
        state.local_messages.append(row)
        if row["message_id"] == state.reply_context.get("message_id"):
            reply_to = f"The asker replied to this message from {label}{status}: {_json(row['content'])}"
            continue
        prior.append({"role": "user", "content": (
            f"Earlier message in this reply chain, from {label}{status}: {row['content']}"
        )})
    if other_speakers or comments:
        speaker = f"Earlier messages from the current speaker in this history: {', '.join(own_turns) or 'none'}."
        reply_to = "\n".join(filter(None, (speaker, reply_to)))
    if comments:
        prior.append({"role": "user", "content": _other_comments(state, comments, parents, history_labels, refused)})
    return context, prior, reply_to


def last_result_id(prior):
    last = 0
    for message in prior:
        if message.get("type") != "function_call_output":
            continue
        try:
            page = json.loads(message["output"]).get("result_page")
            last = max(last, int(page.get("lookup", page.get("result_id"))))
        except (TypeError, ValueError, KeyError, AttributeError):
            continue
    return last
