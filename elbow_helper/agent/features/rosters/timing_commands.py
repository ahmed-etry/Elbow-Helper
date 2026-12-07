"""Rosters timing commands."""

from __future__ import annotations
from collections.abc import Mapping
from typing import Any
import discord
from elbow_helper.agent.discord_actions.safety import check_member, check_role
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_ROSTER_NO_ROLE, ACTION_VALUE_YES, ACTION_VALUE_NO, ACTION_FIELD_CHANGE, ACTION_ROSTER_TIMING_CLEAR, ACTION_ROSTER_TIMING_SET, ACTION_ROSTER_TIMING_RESET, ACTION_ROSTER_TIMING_KEEP, ACTION_ROSTER_TIMING_LABEL, ACTION_ROSTER_SCHEDULE_DISABLE, ACTION_ROSTER_SCHEDULE_RULE, ACTION_ROSTER_SCHEDULE_WINDOW, ACTION_ROSTER_SCHEDULE_RESET, ACTION_ROSTER_SCHEDULE_KEEP, ACTION_ROSTER_SCHEDULE_LABEL, ACTION_ROSTER_SCHEDULE_FIELDS, ACTION_VALUE_CURRENT, ACTION_VALUE_NEXT
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange


async def _opening_role_lines(workflow, roster, member_ids, *, reset):
    if roster.role_id is None:
        return ()
    verb = "lose" if reset else "get"
    return tuple([
        f"<@{member_id}> will {verb} <@&{roster.role_id}>."
        for member_id in member_ids
        if await workflow.roster_signup_role_changes(roster, member_id, should_have=not reset)
    ])


async def prepare_roster_timing(context: Any,
                                values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    try:
        roster_id = int(values["roster"])
    except (TypeError, ValueError):
        raise ActionRefused('That roster is unavailable.') from None
    roster = await workflow.get_roster(roster_id)
    if roster is None or roster.guild_id != context.guild.id:
        raise ActionRefused('That roster is unavailable.')
    options = {
        "opens_on": values.get("opens_on"),
        "closes_on": values.get("closes_on"),
        "timezone": values.get("timezone"),
        "reset_on_open": bool(values.get("reset_on_open", True)),
    }
    plan = workflow.plan_roster_timing(roster, **options)
    if plan["issue"]:
        raise ActionRefused(plan["issue"])
    state = await workflow.roster_edit_state(roster)
    opens_now = (not plan["clear"]
                 and plan["window"].opens_at <= plan["now"] < plan["window"].closes_at)

    async def role_lines(member_ids):
        if not opens_now:
            return ()
        return await _opening_role_lines(workflow, roster, member_ids,
                                         reset=options["reset_on_open"])

    def check_targets(member_ids) -> None:
        if plan["clear"] or not roster.role_id:
            return
        check_role(context.guild.get_role(roster.role_id),
                   context.guild, context.guild.me, {}, requester=context.member)
        if not opens_now:
            return
        for member_id in member_ids:
            member = context.guild.get_member(member_id)
            if member is not None:
                check_member(member, context.guild.me,
                    requester=context.member, guild=context.guild)

    check_targets(state["member_ids"])
    if plan["clear"]:
        lines = [ACTION_ROSTER_TIMING_CLEAR.format(name=roster.name)]
    else:
        window = plan["window"]
        lines = [ACTION_ROSTER_TIMING_SET.format(
            name=roster.name,
            opens=discord.utils.format_dt(window.opens_at),
            closes=discord.utils.format_dt(window.closes_at),
        )]
        lines.append(ACTION_ROSTER_TIMING_RESET if options["reset_on_open"]
                     else ACTION_ROSTER_TIMING_KEEP)
    affected_roles = await role_lines(state["member_ids"])
    lines.extend(affected_roles)

    run_roster = roster

    async def recheck() -> str | None:
        nonlocal run_roster
        current = await workflow.get_roster(roster_id)
        if current is None or current.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if current.name != roster.name:
            return "The roster was renamed after the card was shown."
        if (current.one_off_open_ts, current.one_off_close_ts) != (roster.one_off_open_ts, roster.one_off_close_ts):
            return "The roster's stored one-off timing changed."
        if not plan["clear"] and current.reset_on_open != roster.reset_on_open:
            return "The roster's setting for clearing signups on open changed."
        live_plan = workflow.plan_roster_timing(current, **options)
        if live_plan["issue"]:
            return "The roster no longer allows that one-off signup window."
        if live_plan["clear"] != plan["clear"]:
            return "The one-off timing would now be changed in a different way."
        if not plan["clear"] and live_plan["window"] != plan["window"]:
            return "The one-off signup window would differ from the card."
        if not plan["clear"] and (
            live_plan["window"].opens_at <= live_plan["now"] < live_plan["window"].closes_at
        ) != opens_now:
            return "The one-off signup window opened or closed after the card was shown."
        if not plan["clear"] and current.role_id != roster.role_id:
            return "The roster's signup role changed after the card was shown."
        live = await workflow.roster_edit_state(current)
        check_targets(live["member_ids"])
        if await role_lines(live["member_ids"]) != affected_roles:
            return "The members whose roles would change when the window opens changed."
        run_roster = current
        return None

    async def run() -> ActionOutcome:
        live_plan = workflow.plan_roster_timing(run_roster, **options)
        if live_plan["issue"] or (not plan["clear"] and (
            live_plan["window"].opens_at <= live_plan["now"] < live_plan["window"].closes_at
        ) != opens_now):
            raise ValueError("Roster timing changed before execution")
        updated = await workflow.apply_roster_timing(run_roster, live_plan)
        actual = await workflow.get_roster(roster_id)
        if actual is None:
            raise OSError("Roster timing could not be verified")
        if plan["clear"]:
            if actual.one_off_open_ts is not None or actual.one_off_close_ts is not None:
                raise OSError("Roster timing could not be verified")
            text = f"Cleared one-off times for **{updated.name}**."
        else:
            window = plan["window"]
            if (actual.one_off_open_ts != int(window.opens_at.timestamp())
                    or actual.one_off_close_ts != int(window.closes_at.timestamp())):
                raise OSError("Roster timing could not be verified")
            text = (f"Scheduled **{updated.name}** from {discord.utils.format_dt(window.opens_at)} "
                    f"to {discord.utils.format_dt(window.closes_at)}.")
        return ActionOutcome("complete", "private", text=text,
                              after={"roster_id": roster_id,
                                     "one_off_open_ts": actual.one_off_open_ts,
                                     "one_off_close_ts": actual.one_off_close_ts})

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_TIMING_LABEL,
                      before={"roster_id": roster.id,
                              "one_off_open_ts": roster.one_off_open_ts,
                              "one_off_close_ts": roster.one_off_close_ts}),
        run,
    )


async def run_roster_timing(context: Any,
                            values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_timing(context, values)).run()


async def prepare_roster_schedule(context: Any,
                                  values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    try:
        roster_id = int(values["roster"])
    except (TypeError, ValueError):
        raise ActionRefused('That roster is unavailable.') from None
    roster = await workflow.get_roster(roster_id)
    if roster is None or roster.guild_id != context.guild.id:
        raise ActionRefused('That roster is unavailable.')
    options = {
        "open_day": values.get("open_day"),
        "open_time": values.get("open_time"),
        "close_day": values.get("close_day"),
        "close_time": values.get("close_time"),
        "timezone": values.get("timezone"),
        "enabled": bool(values.get("enabled", True)),
        "reset_on_open": values.get("reset_on_open"),
    }
    plan = workflow.plan_roster_schedule(roster, **options)
    if plan["issue"]:
        raise ActionRefused(plan["issue"])
    effect = workflow.roster_schedule_preview(roster, plan)
    state = await workflow.roster_edit_state(roster)

    def check_targets(member_ids) -> None:
        if not plan["enabled"] or not roster.role_id:
            return
        check_role(context.guild.get_role(roster.role_id),
                   context.guild, context.guild.me, {}, requester=context.member)
        if not effect["starts_cycle"]:
            return
        for member_id in member_ids:
            member = context.guild.get_member(member_id)
            if member is not None:
                check_member(member, context.guild.me,
                    requester=context.member, guild=context.guild)

    async def role_lines(member_ids):
        if not plan["enabled"] or not effect["starts_cycle"]:
            return ()
        return await _opening_role_lines(workflow, roster, member_ids,
                                         reset=plan["reset_on_open"])

    check_targets(state["member_ids"])
    lines = [] if plan["enabled"] else [ACTION_ROSTER_SCHEDULE_DISABLE.format(name=roster.name)]
    details = []
    for key, new in plan["changes"].items():
        old = getattr(roster, key)
        if key in ("schedule_enabled", "reset_on_open"):
            old = ACTION_VALUE_YES if old else ACTION_VALUE_NO
            new = ACTION_VALUE_YES if new else ACTION_VALUE_NO
        details.append(ACTION_FIELD_CHANGE.format(
            field=ACTION_ROSTER_SCHEDULE_FIELDS[key],
            old=old if old is not None else ACTION_ROSTER_NO_ROLE,
            new=new if new is not None else ACTION_ROSTER_NO_ROLE,
        ))
    if plan["enabled"]:
        effective = plan["effective"]
        lines.append(ACTION_ROSTER_SCHEDULE_RULE.format(
            name=roster.name, open_day=effective["open_day"], open_time=effective["open_time"],
            close_day=effective["close_day"], close_time=effective["close_time"],
            timezone=effective["timezone_name"],
        ))
        lines.append(ACTION_ROSTER_SCHEDULE_RESET if plan["reset_on_open"]
                     else ACTION_ROSTER_SCHEDULE_KEEP)
        if effect["window"] is not None:
            lines.append(ACTION_ROSTER_SCHEDULE_WINDOW.format(
                kind=ACTION_VALUE_CURRENT if effect["opens_now"] else ACTION_VALUE_NEXT,
                opens=discord.utils.format_dt(effect["window"].opens_at),
                closes=discord.utils.format_dt(effect["window"].closes_at),
            ))
    affected_roles = await role_lines(state["member_ids"])
    lines.extend(affected_roles)

    run_roster = roster

    async def recheck() -> str | None:
        nonlocal run_roster
        current = await workflow.get_roster(roster_id)
        if current is None or current.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if current.name != roster.name:
            return "The roster was renamed after the card was shown."
        if any(getattr(current, field) != getattr(roster, field) for field in plan["changes"]):
            return "The automatic schedule settings on the card changed."
        live_plan = workflow.plan_roster_schedule(current, **options)
        if live_plan["issue"]:
            return "The automatic roster schedule no longer passes validation."
        if live_plan != plan:
            return "The automatic schedule would use different settings."
        live_effect = workflow.roster_schedule_preview(current, live_plan)
        if any(live_effect[key] != effect[key] for key in ("opens_now", "window")):
            return "The automatic schedule would use a different signup window."
        if live_effect["starts_cycle"] and not effect["starts_cycle"] and plan["reset_on_open"]:
            return "Saving this schedule would now start a cycle and clear signups."
        if plan["enabled"] and current.role_id != roster.role_id:
            return "The roster's signup role changed after the card was shown."
        live = await workflow.roster_edit_state(current)
        check_targets(live["member_ids"])
        live_roles = await role_lines(live["member_ids"]) if live_effect["starts_cycle"] else ()
        if live_roles != affected_roles:
            return "The members whose roles would change when the schedule opens changed."
        run_roster = current
        return None

    async def run() -> ActionOutcome:
        latest_effect = workflow.roster_schedule_preview(run_roster, plan)
        if any(latest_effect[key] != effect[key] for key in ("opens_now", "window")):
            raise ValueError("Roster schedule changed before execution")
        updated, _ = await workflow.apply_roster_schedule(run_roster, plan)
        actual = await workflow.get_roster(roster_id)
        if actual is None or actual.schedule_enabled != plan["enabled"]:
            raise OSError("Roster schedule could not be verified")
        for key, value in plan["changes"].items():
            matches = (bool(getattr(actual, key)) == bool(value)
                       if key in ("schedule_enabled", "reset_on_open")
                       else getattr(actual, key) == value)
            if not matches:
                raise OSError("Roster schedule could not be verified")
        return ActionOutcome(
            "complete", "private",
            text=(f"Saved the monthly schedule for **{updated.name}**." if plan["enabled"]
                  else f"Turned off monthly scheduling for **{updated.name}**."),
            after={"roster_id": updated.id,
                   "schedule_enabled": updated.schedule_enabled},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_SCHEDULE_LABEL, details=tuple(details),
                      before={"roster_id": roster.id,
                              "schedule_enabled": roster.schedule_enabled}),
        run,
    )


async def run_roster_schedule(context: Any,
                              values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_schedule(context, values)).run()


def timing_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/roster timing", "confirm", run_roster_timing,
                       prepare=prepare_roster_timing,
                       action_class=ActionClass.CHANGE,
                       tool_description="Carry out /roster timing for an authorized requester to set one opening and closing window.",
                       entity_options=(("roster", "roster"),)),
        CommandAdapter("/roster schedule", "confirm", run_roster_schedule,
                       prepare=prepare_roster_schedule,
                       action_class=ActionClass.CHANGE,
                       tool_description="Carry out /roster schedule for an authorized requester to set monthly opening and closing times.",
                       entity_options=(("roster", "roster"),)),
    )
