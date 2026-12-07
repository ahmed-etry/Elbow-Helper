"""Rosters setup commands."""

from __future__ import annotations
from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from elbow_helper.agent.discord_actions.safety import check_member, check_role
from elbow_helper.features.rosters.config import DEFAULT_MAX_MEMBERS
from elbow_helper.features.rosters import settings as roster_settings
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_ROSTER_CREATE_CLAN, ACTION_ROSTER_CREATE_LABEL, ACTION_ROSTER_CREATE_LINE, ACTION_ROSTER_CREATE_LIMIT, ACTION_SIGNUP_ROLE, ACTION_ROSTER_CLONE_CONTROLS, ACTION_ROSTER_CLONE_LABEL, ACTION_ROSTER_CLONE_LINE, ACTION_ROSTER_CLONE_MINIMUM, ACTION_ROSTER_CLONE_RESET, ACTION_ROSTER_CLONE_SCHEDULE, ACTION_ROSTER_CLONE_START, ACTION_ROSTER_NO_ROLE, ACTION_VALUE_YES, ACTION_VALUE_NO, ACTION_VALUE_HIDDEN, ACTION_VALUE_VISIBLE, ACTION_VALUE_OFF, ACTION_ROSTER_DELETE_LABEL, ACTION_ROSTER_DELETE_LINE, ACTION_MEMBER_LINE, ACTION_ROSTER_DELETE_POST, ACTION_ROSTER_DELETE_ROLE, ACTION_ROSTER_CYCLE_ONE, ACTION_ROSTER_CYCLE_MANY, ACTION_ROSTER_SIGNUP_ONE, ACTION_ROSTER_SIGNUP_MANY, ACTION_FIELD_CHANGE, ACTION_ROSTER_EDIT_FIELDS, ACTION_ROSTER_EDIT_LABEL, ACTION_ROSTER_EDIT_LINE
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange


def _setup_values(**values: Any) -> dict[str, Any]:
    try:
        return roster_settings.validate_roster_setup(**values)
    except ValueError as error:
        raise ActionRefused(str(error)) from error


async def _source_roster(workflow, guild_id, identifier):
    try:
        return await roster_settings.require_guild_roster(workflow, guild_id, identifier)
    except ValueError as error:
        raise ActionRefused(str(error)) from error


async def _available_name(workflow, guild_id, name) -> None:
    try:
        await roster_settings.require_roster_name_available(workflow, guild_id, name)
    except ValueError as error:
        raise ActionRefused(str(error)) from error


async def prepare_roster_create(context: Any,
                                values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    setup = _setup_values(name=values["name"],
                          max_members=values.get("max_members", DEFAULT_MAX_MEMBERS))
    name, max_members = setup["name"], setup["max_members"]
    role_id = values.get("signup_role")
    role = context.guild.get_role(role_id) if role_id else None
    if role_id:
        check_role(role, context.guild, context.guild.me, {}, requester=context.member)
    await _available_name(workflow, context.guild.id, name)
    clan_code = values["clan"]
    lines = [
        ACTION_ROSTER_CREATE_LINE.format(name=name, clan=clan_code),
        f"Up to {max_members} {'account' if max_members == 1 else 'accounts'}"
        + (f" with {role.mention} as the signup role." if role else "."),
    ]

    async def recheck() -> str | None:
        if role_id:
            check_role(context.guild.get_role(role_id), context.guild, context.guild.me, {},
                       requester=context.member)
        if not await workflow.roster_name_available(context.guild.id, name):
            return "A roster already uses that name."
        return None

    async def run() -> ActionOutcome:
        roster = await workflow.create_roster(
            guild_id=context.guild.id, name=name, clan_code=clan_code,
            role_id=role_id, max_members=max_members,
        )
        if await workflow.get_roster(roster.id) is None:
            raise OSError("Roster creation could not be verified")
        return ActionOutcome(
            "complete", "private", text=f"Created **{roster.name}** for {clan_code}.",
            result={"roster_id": roster.id}, after={"roster_id": roster.id},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_CREATE_LABEL),
        run,
    )


async def run_roster_create(context: Any,
                            values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_create(context, values)).run()


async def prepare_roster_clone(context: Any,
                               values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    source = await _source_roster(workflow, context.guild.id, values["roster"])
    source_id = source.id
    setup = _setup_values(name=values["name"], max_members=values.get("max_members"),
                          min_townhall=values.get("min_townhall"))
    name = setup["name"]
    await _available_name(workflow, context.guild.id, name)
    role_id = values.get("signup_role")
    max_members = setup.get("max_members")
    min_townhall = setup.get("min_townhall")
    options = {
        "name": name, "clan_code": values.get("clan"),
        "role_id": role_id,
        "max_members": max_members,
        "min_townhall": min_townhall,
    }
    settings = workflow.roster_clone_settings(source, **options)
    effective_role_id = settings["role_id"]
    role = context.guild.get_role(effective_role_id) if effective_role_id else None
    if effective_role_id:
        check_role(role, context.guild, context.guild.me, {}, requester=context.member)
    try:
        roster_settings.validate_roster_clone_settings(settings)
    except ValueError as error:
        raise ActionRefused(str(error)) from error
    schedule = (
        f"{settings['open_day']} {settings['open_time']} to "
        f"{settings['close_day']} {settings['close_time']} "
        f"({settings['schedule_utc_offset']})"
        if settings["schedule_enabled"] else ACTION_VALUE_OFF
    )
    lines = (
        ACTION_ROSTER_CLONE_LINE.format(name=name, source=source.name),
        ACTION_ROSTER_CREATE_CLAN.format(clan=settings["clan_code"]),
        ACTION_ROSTER_CREATE_LIMIT.format(count=settings["max_members"]),
        ACTION_SIGNUP_ROLE.format(role=role.mention if role else ACTION_ROSTER_NO_ROLE),
        ACTION_ROSTER_CLONE_MINIMUM.format(
            minimum=settings["min_townhall"] or ACTION_ROSTER_NO_ROLE,
        ),
        ACTION_ROSTER_CLONE_SCHEDULE.format(schedule=schedule),
        ACTION_ROSTER_CLONE_RESET.format(
            value=ACTION_VALUE_YES if settings["reset_on_open"] else ACTION_VALUE_NO,
        ),
        ACTION_ROSTER_CLONE_CONTROLS.format(
            value=ACTION_VALUE_HIDDEN if settings["buttons_hidden"] else ACTION_VALUE_VISIBLE,
        ),
        ACTION_ROSTER_CLONE_START,
    )

    async def recheck() -> str | None:
        current = await workflow.get_roster(source_id)
        if current is None or current.guild_id != context.guild.id:
            return "The source roster is no longer available in this server."
        if workflow.roster_clone_settings(current, **options) != settings:
            return "The source roster settings that would be copied changed."
        if not await workflow.roster_name_available(context.guild.id, name):
            return "A roster already uses that name."
        if effective_role_id:
            check_role(context.guild.get_role(effective_role_id), context.guild, context.guild.me, {},
                       requester=context.member)
        return None

    async def run() -> ActionOutcome:
        clone = await workflow.clone_roster(source, **options)
        if await workflow.get_roster(clone.id) is None:
            raise OSError("Roster clone could not be verified")
        return ActionOutcome(
            "complete", "private",
            text=f"Created **{clone.name}** using settings from **{source.name}**.",
            result={"roster_id": clone.id}, after={"roster_id": clone.id},
        )

    return PreparedCommandChange(
        ChangePreview(lines[:1], recheck,
                      summary=ACTION_ROSTER_CLONE_LABEL, details=lines[1:]), run,
    )


async def run_roster_clone(context: Any,
                           values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_clone(context, values)).run()


async def prepare_roster_delete(context: Any,
                                values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    roster = await _source_roster(workflow, context.guild.id, values["roster"])
    roster_id = roster.id
    state = await workflow.roster_deletion_state(roster)

    def check_targets(member_ids) -> None:
        role = context.guild.get_role(roster.role_id) if roster.role_id else None
        if role is not None:
            check_role(role, context.guild, context.guild.me, {}, requester=context.member)
        for member_id in member_ids:
            member = context.guild.get_member(member_id)
            if member is not None:
                check_member(member, context.guild.me,
                    requester=context.member, guild=context.guild)

    check_targets(state["member_ids"])
    cycle_count = len(state["history"])
    signup_count = sum(len(members) for _, members in state["history"])
    lines = [ACTION_ROSTER_DELETE_LINE.format(
        name=roster.name, cycle_count=cycle_count,
        cycle_word=ACTION_ROSTER_CYCLE_ONE if cycle_count == 1 else ACTION_ROSTER_CYCLE_MANY,
        signup_count=signup_count,
        signup_word=ACTION_ROSTER_SIGNUP_ONE if signup_count == 1 else ACTION_ROSTER_SIGNUP_MANY,
    )]
    async def role_losses(target, member_ids):
        if target.role_id is None:
            return ()
        return tuple([member_id for member_id in member_ids
                      if await workflow.roster_signup_role_changes(
                          target, member_id, should_have=False)])

    losing_role = await role_losses(roster, state["member_ids"])
    if losing_role:
        lines.append(ACTION_ROSTER_DELETE_ROLE.format(role=f"<@&{roster.role_id}>"))
        lines.extend(ACTION_MEMBER_LINE.format(member=f"<@{member_id}>")
                     for member_id in losing_role)
    lines.extend(ACTION_ROSTER_DELETE_POST.format(
        channel=f"<#{channel_id}>", ) for channel_id, message_id in state["posts"])

    run_roster = roster

    async def recheck() -> str | None:
        nonlocal run_roster
        current = await workflow.get_roster(roster_id)
        if current is None or current.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if current.name != roster.name:
            return "The roster was renamed after the card was shown."
        if current.role_id != roster.role_id:
            return "The roster's signup role changed after the card was shown."
        live = await workflow.roster_deletion_state(current)
        if live["history"] != state["history"]:
            return "The signup history that would be deleted changed."
        if tuple(channel_id for channel_id, _ in live["posts"]) != tuple(channel_id for channel_id, _ in state["posts"]):
            return "The roster posts that would be removed changed."
        check_targets(live["member_ids"])
        if await role_losses(current, live["member_ids"]) != losing_role:
            return "The members who would lose the signup role changed."
        run_roster = current
        return None

    async def run() -> ActionOutcome:
        await workflow.delete_roster(run_roster)
        if await workflow.get_roster(roster_id) is not None:
            raise OSError("Roster deletion could not be verified")
        return ActionOutcome(
            "complete", "private", text=f"Deleted **{roster.name}** and its signup history.",
            after={"roster_id": roster.id, "deleted": True},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_DELETE_LABEL,
                      before={"roster_id": roster.id}),
        run,
    )


async def run_roster_delete(context: Any,
                            values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_delete(context, values)).run()


async def prepare_roster_edit(context: Any,
                              values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    roster = await _source_roster(workflow, context.guild.id, values["roster"])
    roster_id = roster.id
    max_members = values.get("max_members")
    min_townhall = values.get("min_townhall")
    changes, issue = workflow.roster_edit_changes(
        name=values.get("name"), clan_code=values.get("clan"),
        role_id=values.get("signup_role"),
        max_members=max_members, min_townhall=min_townhall,
        remove_signup_role=bool(values.get("remove_signup_role", False)),
    )
    if issue:
        raise ActionRefused(issue)
    if ("name" in changes
            and changes["name"].casefold() != roster.name.casefold()):
        await _available_name(workflow, context.guild.id, changes["name"])
    state = await workflow.roster_edit_state(roster)
    if ("max_members" in changes
            and changes["max_members"] < state["account_count"]):
        raise ActionRefused(workflow.roster_capacity_issue(state["account_count"]))

    changes_role = "role_id" in changes and changes["role_id"] != roster.role_id

    def check_targets(member_ids) -> None:
        if not changes_role:
            return
        for role_id in (roster.role_id, changes["role_id"]):
            if role_id is not None:
                check_role(context.guild.get_role(role_id),
                           context.guild, context.guild.me, {}, requester=context.member)
        for member_id in member_ids:
            member = context.guild.get_member(member_id)
            if member is not None:
                check_member(member, context.guild.me,
                    requester=context.member, guild=context.guild)

    check_targets(state["member_ids"])

    def display(key: str, value: object) -> str:
        if key == "role_id":
            return f"<@&{value}>" if value is not None else ACTION_ROSTER_NO_ROLE
        return str(value) if value is not None else ACTION_ROSTER_NO_ROLE

    lines = [ACTION_ROSTER_EDIT_LINE.format(name=roster.name)]
    details = tuple(ACTION_FIELD_CHANGE.format(
        field=ACTION_ROSTER_EDIT_FIELDS[key],
        old=display(key, getattr(roster, key)), new=display(key, new),
    ) for key, new in changes.items())
    async def role_changes(member_ids):
        if not changes_role:
            return ()
        updated = replace(roster, role_id=changes["role_id"])
        changes_to_show = []
        for item, should_have in ((roster, False), (updated, True)):
            if item.role_id is None:
                continue
            for member_id in member_ids:
                if await workflow.roster_signup_role_changes(item, member_id, should_have=should_have):
                    verb = "get" if should_have else "lose"
                    changes_to_show.append(f"<@{member_id}> will {verb} <@&{item.role_id}>.")
        return tuple(changes_to_show)

    affected_roles = await role_changes(state["member_ids"])
    lines.extend(affected_roles)

    run_roster = roster

    async def recheck() -> str | None:
        nonlocal run_roster
        current = await workflow.get_roster(roster_id)
        if current is None or current.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if current.name != roster.name:
            return "The roster was renamed after the card was shown."
        if any(getattr(current, key) != getattr(roster, key) for key in changes):
            return "The roster settings on the card changed after it was shown."
        if ("name" in changes
                and changes["name"].casefold() != current.name.casefold()
                and not await workflow.roster_name_available(context.guild.id, changes["name"])):
            return "A roster already uses the new name."
        live = await workflow.roster_edit_state(current)
        if "max_members" in changes and live["account_count"] > changes["max_members"]:
            return "More accounts are now signed up than the new roster limit allows."
        check_targets(live["member_ids"])
        if await role_changes(live["member_ids"]) != affected_roles:
            return "The members who would gain or lose a signup role changed."
        run_roster = current
        return None

    async def run() -> ActionOutcome:
        updated = await workflow.update_roster_settings(run_roster, changes)
        actual = await workflow.get_roster(roster_id)
        if actual is None or any(getattr(actual, key) != value
                                 for key, value in changes.items()):
            raise OSError("Roster update could not be verified")
        return ActionOutcome(
            "complete", "private", text=f"Updated **{updated.name}**.",
            after={"roster_id": roster_id, "changes": changes},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_EDIT_LABEL, details=details,
                      before={"roster_id": roster.id,
                              "values": {key: getattr(roster, key) for key in changes}}),
        run,
    )


async def run_roster_edit(context: Any,
                          values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_edit(context, values)).run()


def roster_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/roster create", "confirm", run_roster_create,
                       prepare=prepare_roster_create,
                       action_class=ActionClass.CHANGE,
                       entity_options=(("signup_role", "discord_role"),)),
        CommandAdapter("/roster clone", "confirm", run_roster_clone,
                       prepare=prepare_roster_clone,
                       action_class=ActionClass.CHANGE,
                       entity_options=(("roster", "roster"),
                                       ("signup_role", "discord_role"))),
        CommandAdapter("/roster delete", "confirm", run_roster_delete,
                       prepare=prepare_roster_delete,
                       action_class=ActionClass.IRREVERSIBLE,
                       entity_options=(("roster", "roster"),)),
        CommandAdapter("/roster edit", "confirm", run_roster_edit,
                       prepare=prepare_roster_edit,
                       action_class=ActionClass.CHANGE,
                       entity_options=(("roster", "roster"),
                                       ("signup_role", "discord_role"))),
    )
