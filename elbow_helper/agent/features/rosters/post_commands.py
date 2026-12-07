"""Rosters post commands."""

from __future__ import annotations
from collections.abc import Mapping
from typing import Any
import discord
from elbow_helper.agent.discord_actions.safety import check_bot_post_access, resolve_channel
from elbow_helper.features.help.discovery import ParameterInfo
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.engine.models import AgentAttachment
from elbow_helper.agent.conversation.wording import ACTION_ROSTER_POST_ACCOUNTS, ACTION_ROSTER_POST_CHANNEL_OPTION, ACTION_ROSTER_POST_CLOSED, ACTION_ROSTER_POST_CONTROLS, ACTION_ROSTER_POST_HIDDEN, ACTION_ROSTER_POST_LABEL, ACTION_ROSTER_POST_LINE, ACTION_ROSTER_POST_OPEN, ACTION_ROSTER_POST_RESET, ACTION_ROSTER_POST_PAGE, ACTION_ROSTER_POST_IMAGE, ACTION_PREVIEW_BLANK, ACTION_ROSTER_EXPORT_ACCOUNT, ACTION_ROSTER_EXPORT_GOOGLE, ACTION_ROSTER_EXPORT_LABEL, ACTION_ROSTER_EXPORT_LINE
from elbow_helper.agent.actions.outcomes import ActionOutcome, embed_text
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange


async def prepare_roster_post(context: Any,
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
    channel = await resolve_channel(
        context, values.get("channel") or context.source_message.channel.id,
    )
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        raise ActionRefused('That roster is unavailable.')
    check_bot_post_access(channel, context.guild.me)
    state = await workflow.roster_edit_state(roster)
    render = await workflow.preview_roster_post(roster)
    effect = render["effect"]
    board_fields = ("clan_code", "role_id", "max_members", "min_townhall", "buttons_hidden",
                    "schedule_enabled", "schedule_utc_offset", "open_day", "open_time",
                    "close_day", "close_time", "one_off_open_ts", "one_off_close_ts")
    layout_state = await workflow.roster_layout_state(roster_id)
    layout = layout_state[1:] if layout_state is not None else None
    run_render = render
    run_roster = roster

    shown_count = 0 if effect["clears_signups"] else state["account_count"]
    lines = [
        ACTION_ROSTER_POST_LINE.format(name=roster.name, channel=channel.mention),
        ACTION_ROSTER_POST_OPEN if effect["opens"] else ACTION_ROSTER_POST_CLOSED,
        ACTION_ROSTER_POST_ACCOUNTS.format(count=shown_count),
        ACTION_ROSTER_POST_HIDDEN if roster.buttons_hidden else ACTION_ROSTER_POST_CONTROLS,
    ]
    if effect["clears_signups"]:
        lines.append(ACTION_ROSTER_POST_RESET)
    details = []
    for page_number, embeds in enumerate(render["pages"], start=1):
        details.append(ACTION_ROSTER_POST_PAGE.format(number=page_number))
        for embed in embeds:
            details.extend(line or ACTION_PREVIEW_BLANK
                         for line in embed_text(embed).splitlines())
            for visual in (embed.image, embed.thumbnail):
                if visual.url:
                    details.append(ACTION_ROSTER_POST_IMAGE.format(url=visual.url))

    async def recheck() -> str | None:
        nonlocal run_render, run_roster
        current = await workflow.get_roster(roster_id)
        if current is None or current.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if current.name != roster.name:
            return "The roster was renamed after the card was shown."
        check_bot_post_access(channel, context.guild.me)
        if any(getattr(current, field) != getattr(roster, field) for field in board_fields):
            return "The roster settings displayed on the board changed."
        live_layout = await workflow.roster_layout_state(roster_id)
        if live_layout is None:
            return "That roster no longer exists."
        if live_layout[1:] != layout:
            return "The roster board's column layout changed."
        live_render = await workflow.preview_roster_post(current)
        if live_render["effect"] != effect:
            return "Posting the roster would open, close, or reset signups differently."
        if not effect["clears_signups"]:
            live_state = await workflow.roster_edit_state(current)
            if live_state["accounts"] != state["accounts"]:
                return "The signed-up accounts on the roster board changed."
        run_render = live_render
        run_roster = current
        return None

    async def run() -> ActionOutcome:
        if workflow.roster_post_effect(run_roster) != effect:
            raise ValueError("Roster post changed before execution")
        result = await workflow.post_roster(
            roster_id, channel.send, rendered=run_render["rendered"],
        )
        if result is None:
            raise ActionRefused('That roster is unavailable.')
        opened, message = result
        if not await workflow.roster_post_registered(roster_id, message.id):
            raise OSError("Roster post could not be verified")
        return ActionOutcome(
            "complete", "public", text=f"Posted **{roster.name}** in {channel.mention}.",
            result={"roster_id": roster_id, "channel_id": channel.id,
                    "message_id": message.id},
            after={"roster_id": roster_id, "status": opened.status,
                   "message_id": message.id},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_POST_LABEL,
                      details=tuple(details),
                      before={"roster_id": roster.id, "status": roster.status}),
        run,
    )


async def run_roster_post(context: Any,
                          values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_roster_post(context, values)).run()


async def prepare_roster_export(context: Any,
                                values: Mapping[str, Any]) -> PreparedCommandChange | ActionOutcome:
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
    plan = await workflow.roster_export_plan(roster)
    if not plan["accounts"]:
        return ActionOutcome(
            "complete", "private", text=f"No accounts are signed up to **{roster.name}**.",
        )
    lines = [
        ACTION_ROSTER_EXPORT_LINE.format(name=roster.name),
        ACTION_ROSTER_EXPORT_GOOGLE.format(name=plan["workbook_name"]),
    ]
    lines.extend(ACTION_ROSTER_EXPORT_ACCOUNT.format(
        tag=tag, member=f"<@{member_id}>",
    ) for tag, member_id in plan["accounts"])

    run_roster = roster

    async def recheck() -> str | None:
        nonlocal run_roster
        current = await workflow.get_roster(roster_id)
        if current is None or current.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if current.name != roster.name:
            return "The roster was renamed after the card was shown."
        fresh = await workflow.roster_export_plan(current)
        if fresh["accounts"] != plan["accounts"]:
            return "The accounts listed on the roster export card changed."
        run_roster = current
        return None

    async def run() -> ActionOutcome:
        report, warning = await workflow.export_roster(
            run_roster, timestamp=plan["timestamp"],
        )
        if report is None:
            return ActionOutcome("complete", "private", text=warning or "")
        link, data = await workflow.deliver_roster_export(report)
        text = f"Exported signups for **{roster.name}**."
        if not link and report.google_warning:
            text += "\n" + report.google_warning
        attachments = ((AgentAttachment(report.workbook_name, data or b"", google_link=link),)
                       if link or data is not None else ())
        return ActionOutcome(
            "complete", "private", text=text,
            attachments=attachments,
            result={"roster_id": roster_id, "workbook_name": report.workbook_name,
                    "google_link": link},
            after={"roster_id": roster_id, "workbook_name": report.workbook_name,
                   "google_link": link},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_ROSTER_EXPORT_LABEL,
                      before={"roster_id": roster.id,
                              "accounts": plan["accounts"]}),
        run,
    )


async def run_roster_export(context: Any,
                            values: Mapping[str, Any]) -> ActionOutcome:
    prepared = await prepare_roster_export(context, values)
    return await prepared.run() if isinstance(prepared, PreparedCommandChange) else prepared


def post_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/roster post", "confirm", run_roster_post,
                       prepare=prepare_roster_post,
                       action_class=ActionClass.CHANGE,
                       options=(ParameterInfo(
                           "channel", ACTION_ROSTER_POST_CHANNEL_OPTION,
                           False, "channel",
                       ),),
                       entity_options=(("roster", "roster"),
                                       ("channel", "discord_channel"))),
        CommandAdapter("/roster export", "private", run_roster_export,
                       entity_options=(("roster", "roster"),)),
    )
