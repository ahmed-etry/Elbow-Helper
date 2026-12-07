"""Link and unlink Clash accounts through the account feature."""

from __future__ import annotations

import asyncio

from collections.abc import Mapping
from typing import Any

from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.conversation.wording import ACTION_ACCOUNT_ADD_LABEL, ACTION_ACCOUNT_ADD_LINE, ACTION_ACCOUNT_ADD_UNDO_LABEL, ACTION_ACCOUNT_LOCATION_CLEAR, ACTION_ACCOUNT_NAME_LINE, ACTION_ACCOUNT_NO_LINK, ACTION_ACCOUNT_REMOVE_LABEL, ACTION_ACCOUNT_REMOVE_LINE, ACTION_UNDO_CHANGED
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter
from elbow_helper.agent.discord_actions.safety import find_member, resolve_member


def _workflow(context: Any):
    workflow = context.bot.get_cog("AccountLinks")
    if workflow is None:
        raise ActionRefused("Account links are unavailable")
    return workflow


def link_owner_change_reason(previous: Mapping[str, Any] | None,
                             current: Mapping[str, Any] | None) -> str | None:
    old_owner = int(previous["discord_user_id"]) if previous is not None else None
    new_owner = int(current["discord_user_id"]) if current is not None else None
    if old_owner == new_owner:
        return None
    if new_owner is None:
        return "The account was unlinked after the card was shown."
    if old_owner is None:
        return "The account was linked after the card was shown."
    return "The account was reassigned after the card was shown."


def _add_lines(prepared: Mapping[str, Any], member: Any) -> tuple[str, ...]:
    lines = []
    for row in prepared["rows"]:
        tag = row["player_tag"]
        old = prepared["before"].get(tag)
        lines.append(ACTION_ACCOUNT_ADD_LINE.format(
            name=row["player_name_last_seen"], tag=tag, member=member.mention,
        ))
        if old and int(old["discord_user_id"]) != member.id:
            lines.append(f"Moves from <@{int(old['discord_user_id'])}>.")
        if old and old.get("player_name_last_seen") != row["player_name_last_seen"]:
            lines.append(ACTION_ACCOUNT_NAME_LINE.format(
                old=old.get("player_name_last_seen") or tag,
                new=row["player_name_last_seen"],
            ))
        if old and any(old.get(key) for key in (
                "last_seen_clan_tag", "last_seen_clan_code", "last_seen_role")):
            lines.append(ACTION_ACCOUNT_LOCATION_CLEAR.format(tag=tag))
    if prepared["invalid_tags"]:
        lines.append('Invalid player tags: {tags}'.format(
            tags=", ".join(prepared["invalid_tags"]),
        ))
    return tuple(lines)


async def prepare_account_add(context: Any,
                              values: Mapping[str, Any]) -> ChangePreview:
    workflow = _workflow(context)
    member = await find_member(context.guild, values["member"])
    if member is None:
        raise ActionRefused('That member is unavailable.')
    prepared = await workflow.account_add_operation(member, values["tags"], commit=False)
    if prepared["error"]:
        raise ActionRefused(prepared["error"])

    async def recheck() -> str | None:
        await resolve_member(context.guild, member.id, fresh=True)
        current = await workflow.account_add_operation(member, values["tags"], commit=False)
        if current["error"]:
            return "The account tags are no longer recognized."
        before, live = prepared["before"], current["before"]
        if before.keys() - live.keys():
            return "A Clash account shown on the card was no longer found."
        if live.keys() - before.keys():
            return "A Clash account missing from the card can now be linked."
        for tag, old in before.items():
            reason = link_owner_change_reason(old, live[tag])
            if reason is not None:
                return reason
        return None

    return ChangePreview(
        _add_lines(prepared, member), recheck,
        summary=ACTION_ACCOUNT_ADD_LABEL, count=len(prepared["rows"]),
        before={"links": prepared["before"]},
    )


async def run_account_add(context: Any,
                          values: Mapping[str, Any]) -> ActionOutcome:
    workflow = _workflow(context)
    member = await find_member(context.guild, values["member"])
    if member is None:
        return ActionOutcome.unavailable()
    result = await workflow.account_add_operation(member, values["tags"])
    if result["error"]:
        return ActionOutcome.unavailable()
    tags = [row["player_tag"] for row in result["rows"]]
    after = (await asyncio.to_thread(workflow.get_links_by_tags, tags))
    if any(
        after.get(row["player_tag"]) is None
        or int(after[row["player_tag"]]["discord_user_id"]) != member.id
        or after[row["player_tag"]]["player_name_last_seen"] != row["player_name_last_seen"]
        for row in result["rows"]
    ):
        raise OSError("Account links could not be verified")
    accounts = ", ".join(f"**{row['player_name_last_seen']}** `{row['player_tag']}`"
                         for row in result["rows"])
    lines = [f"Linked {accounts} to {member.mention}."] if accounts else []
    if result["invalid_tags"]:
        lines.append(f"Invalid player tags: {', '.join(result['invalid_tags'])}")
    return ActionOutcome("complete", "private", text="\n".join(lines),
                          after={"links": after})


async def prepare_account_add_undo(context: Any,
                                   log: Mapping[str, Any]) -> PreparedAction:
    workflow = _workflow(context)
    before = (log.get("before") or {}).get("links")
    expected = (log.get("after") or {}).get("links")
    if before is None or expected is None:
        raise ActionRefused("That account link change is unavailable")
    tags = tuple(before)
    current = (await asyncio.to_thread(workflow.get_links_by_tags, tags))
    def undo_reason(links: Mapping[str, Any]) -> str | None:
        for tag in tags:
            reason = link_owner_change_reason(expected.get(tag), links.get(tag))
            if reason is not None:
                return reason
        return None

    async def recheck() -> str | None:
        return undo_reason(await asyncio.to_thread(workflow.get_links_by_tags, tags))

    async def run() -> ActionOutcome:
        await workflow.restore_account_add(before)
        after = (await asyncio.to_thread(workflow.get_links_by_tags, tags))
        if after != before:
            raise OSError("Account link undo could not be verified")
        text = [
            (f"Restored the link for `{tag}` to <@{old['discord_user_id']}>." if old is not None
             else f"Unlinked `{tag}` from <@{expected[tag]['discord_user_id']}>.")
            for tag, old in before.items()
        ]
        return ActionOutcome("complete", "private", text="\n".join(text), after={"links": after})

    lines = []
    for tag, old in before.items():
        if old is None:
            lines.append(ACTION_ACCOUNT_REMOVE_LINE.format(
                tag=tag, member=f"<@{int(expected[tag]['discord_user_id'])}>",
            ))
        else:
            name = old.get("player_name_last_seen") or tag
            previous = int(old["discord_user_id"])
            current_owner = int(expected[tag]["discord_user_id"])
            if previous == current_owner:
                lines.append(ACTION_ACCOUNT_ADD_LINE.format(
                    name=name, tag=tag, member=f"<@{previous}>"))
            else:
                lines.append(f"🔗 Move **{name}** `{tag}` from <@{current_owner}> back to <@{previous}>")
    if undo_reason(current) is not None:
        lines.append(ACTION_UNDO_CHANGED)
    return PreparedAction(
        "undo_account_add", {"tags": tags},
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ACCOUNT_ADD_UNDO_LABEL,
                      count=len(tags), before={"links": current}),
        run,
    )


async def prepare_account_remove(context: Any,
                                 values: Mapping[str, Any]) -> ChangePreview | ActionOutcome:
    workflow = _workflow(context)
    prepared = await workflow.account_remove_operation(values["tags"], commit=False)
    if prepared["error"]:
        raise ActionRefused(prepared["error"])
    if not prepared["tags_to_remove"]:
        return ActionOutcome("complete", "private", text=prepared["message"])
    lines = [ACTION_ACCOUNT_REMOVE_LINE.format(
        tag=tag, member=f"<@{int(prepared['before'][tag]['discord_user_id'])}>",
    ) for tag in prepared["tags_to_remove"]]
    lines.extend(ACTION_ACCOUNT_NO_LINK.format(tag=tag)
                 for tag, owner in prepared["before"].items() if owner is None)
    if prepared["invalid_tags"]:
        lines.append('Invalid player tags: {tags}'.format(
            tags=", ".join(prepared["invalid_tags"]),
        ))

    async def recheck() -> str | None:
        current = await workflow.account_remove_operation(values["tags"], commit=False)
        if current["error"]:
            return "The account tags are no longer recognized."
        for tag, old in prepared["before"].items():
            reason = link_owner_change_reason(old, current["before"].get(tag))
            if reason is not None:
                return reason
        return None

    return ChangePreview(tuple(lines), recheck,
                         summary=ACTION_ACCOUNT_REMOVE_LABEL,
                         count=len(prepared["tags_to_remove"]),
                         before={"links": prepared["before"]})


async def run_account_remove(context: Any,
                             values: Mapping[str, Any]) -> ActionOutcome:
    workflow = _workflow(context)
    result = await workflow.account_remove_operation(values["tags"])
    if result["error"]:
        return ActionOutcome.unavailable()
    after = (await asyncio.to_thread(workflow.get_links_by_tags, result["tags_to_remove"]))
    if any(after.values()):
        raise OSError("Account unlink could not be verified")
    lines = [
        (f"Unlinked `{tag}` from <@{owner['discord_user_id']}>." if owner is not None
         else ACTION_ACCOUNT_NO_LINK.format(tag=tag))
        for tag, owner in result["before"].items()
    ]
    if result["invalid_tags"]:
        lines.append(f"Invalid player tags: {', '.join(result['invalid_tags'])}")
    return ActionOutcome("complete", "private", text="\n".join(lines), after={"links": after})


def account_link_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/account add", "confirm", run_account_add,
                       prepare=prepare_account_add,
                       tool_description="Carry out /account add for an authorized requester to link Clash accounts to a Discord member."),
        CommandAdapter("/account remove", "confirm", run_account_remove,
                       prepare=prepare_account_remove,
                       action_class=ActionClass.CHANGE,
                       tool_description="Carry out /account remove for an authorized requester to unlink Clash accounts."),
    )


UNDO_HANDLERS = {
    '/account add': prepare_account_add_undo,
    'undo_account_add': prepare_account_add_undo,
}
