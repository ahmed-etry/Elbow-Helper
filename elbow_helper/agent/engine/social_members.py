"""Resolve an optional named third party before composing social text about them."""

import json

from elbow_helper.configuration.guild import TEST_ACCOUNT_IDS

from ..research.member_identity import identity_query, matches_discord_identity
from ..research.member_provenance import request_reply_author_id


def asker_questions(context):
    """What the asker wrote: this request and their earlier questions in this conversation."""
    questions = [context.state.request_text]
    for turn in context.state.authorized_history or ():
        if turn.record is not None:
            author, question = turn.record.member_id, turn.record.question
        else:
            data = json.loads(turn.text)
            author, question = data.get("member_id"), data.get("question")
        if str(author) == str(context.member.id) and question:
            questions.append(question)
    return questions


def _request_members(context, questions, author_id):
    identifiers = set(getattr(context.source_message, "raw_mentions", ()))
    for question in questions:
        for token in question.split("<@")[1:]:
            value, end, _ = token.partition(">")
            value = value.removeprefix("!")
            if end and value.isascii() and value.isdecimal() and len(value) <= 20:
                identifiers.add(int(value))
    if author_id is not None:
        identifiers.add(author_id)
    mentioned = {member.id: member for member in getattr(context.source_message, "mentions", ())}
    return [member for identifier in identifiers
            if (member := context.guild.get_member(identifier) or mentioned.get(identifier)) is not None
            and member.id not in TEST_ACCOUNT_IDS and not getattr(member, "bot", False)]


def social_member_identity(context, choice):
    """Match a request mention, reply author, or member already resolved in this request."""
    query = choice.get("member_query", "").strip()
    asker = context.guild.get_member(context.member.id) or context.member
    if choice.get("self_target"):
        return asker
    if not query:
        return None
    ids, label = identity_query(query)
    author_id = request_reply_author_id(context)
    request_members = _request_members(context, asker_questions(context), author_id)
    matches = [
        member for member in request_members
        if (ids == {member.id} and (not label.strip() or matches_discord_identity(member, query)))
        or (not ids and member.display_name.casefold() == query.casefold())
    ]
    if not matches:
        matches = [member for member in request_members if member.id == author_id
                   and matches_discord_identity(member, query)]
    if not matches:
        query_name = query.casefold()
        for identifier, resolved_name in context.state.resolved_members.items():
            member = context.guild.get_member(identifier)
            if member is None or identifier in TEST_ACCOUNT_IDS or getattr(member, "bot", False):
                continue
            if (ids == {identifier} and (not label.strip() or matches_discord_identity(member, query))
                    or not ids and query_name in (resolved_name.casefold(), member.display_name.casefold(),
                                                  member.name.casefold())):
                matches.append(member)
    if not matches and matches_discord_identity(asker, query):
        return asker
    return matches[0] if len(matches) == 1 else None
