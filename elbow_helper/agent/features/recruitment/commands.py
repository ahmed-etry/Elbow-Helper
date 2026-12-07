"""Recruitment command adapters."""

from __future__ import annotations

import asyncio

from collections.abc import Mapping
from typing import Any

import discord

from elbow_helper.agent.discord_actions.management import guard
from elbow_helper.agent.discord_actions.safety import check_member, check_bot_post_access, check_role, resolve_channel, resolve_member
from elbow_helper.configuration.channels import TICKETS_LOG

from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_RECSTATEMENT_LABEL, ACTION_RECSTATEMENT_LINE, ACTION_CHECKUP_LABEL, ACTION_CHECKUP_LINE, ACTION_DECLINE_LABEL, ACTION_DECLINE_LINE, ACTION_TICKET_RENAME, ACTION_DECLINE_RENAME_SKIP, ACTION_FINALIZE_LABEL, ACTION_FINALIZE_LINE, ACTION_FINALIZE_CLOSE_LINE, ACTION_ROLE_ADD_LINE, ACTION_ROLE_REMOVE_LINE, ACTION_ACCEPT_ACCOUNT, ACTION_ACCEPT_ACCOUNT_OLD, ACTION_ACCEPT_ACHIEVEMENT, ACTION_ACCEPT_LABEL, ACTION_ACCEPT_LINE, ACTION_ACCEPT_NICKNAME, ACTION_ACCEPT_WARNING, ACTION_ACCEPT_NO_LINK, ACTION_ACCEPT_ROLE_MISSING
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange
from elbow_helper.features.recruitment.commands import MAX_NICKNAME_LENGTH


async def run_opinion(context: Any, values: Mapping[str, Any]) -> ActionOutcome:
    ticket = str(values.get("ticket") or "").strip()
    if not ticket:
        return ActionOutcome.needs_input(("ticket",))
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None:
        return ActionOutcome.unavailable()
    channel = workflow.resolve_opinion_ticket(context.guild, context.member, ticket)
    if channel is None:
        return ActionOutcome.needs_input(("ticket",))
    parts = await workflow.build_ticket_second_opinion(channel)
    if not parts:
        return ActionOutcome("empty", "private")
    return ActionOutcome("complete", "private", private_parts=tuple(parts))


async def _recstatement(context: Any, values: Mapping[str, Any]):
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None:
        raise ActionRefused('Recruitment messages are unavailable.')
    member = context.guild.get_member(values["applicant"])
    if member is None:
        try:
            member = await context.guild.fetch_member(values["applicant"])
        except discord.DiscordException:
            raise ActionRefused('That applicant is unavailable.') from None
    channel_id = values.get("channel") or context.source_message.channel.id
    channel = await resolve_channel(context, channel_id)
    if not isinstance(channel, discord.TextChannel):
        raise ActionRefused("Recruitment messages can only go in a server text channel.")
    check_bot_post_access(channel, context.guild.me)
    prepared = workflow.prepare_recstatement(
        values["message"], member, channel, values.get("additional_notes"),
    )
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])
    return workflow, prepared


async def prepare_recstatement(context: Any,
                               values: Mapping[str, Any]) -> ChangePreview:
    workflow, prepared = await _recstatement(context, values)

    async def recheck() -> str | None:
        current, live = await _recstatement(context, values)
        if current is not workflow:
            return "The recruitment feature is no longer available."
        if live["channel"].id != prepared["channel"].id:
            return "The recruitment statement would go to a different channel."
        if live["message"] != prepared["message"]:
            return "The recruitment statement text changed after the card was shown."
        return None

    return ChangePreview((
        ACTION_RECSTATEMENT_LINE.format(channel=prepared["channel"].mention),
    ), recheck, summary=ACTION_RECSTATEMENT_LABEL,
       details=tuple(prepared["message"].split("\n")), message_body=slice(None))


async def run_recstatement(context: Any,
                           values: Mapping[str, Any]) -> ActionOutcome:
    workflow, prepared = await _recstatement(context, values)
    await workflow.post_recstatement(prepared)
    return ActionOutcome("complete", "private", text=f"Recruitment message posted in {prepared['channel'].mention}.",
                          result={"channel_id": prepared["channel"].id})


async def prepare_checkup(context: Any,
                          values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None:
        raise ActionRefused('Recruitment messages are unavailable.')
    member = await resolve_member(context.guild, values["applicant"])
    check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    channel = await resolve_channel(
        context, values.get("channel") or context.source_message.channel.id,
    )
    check_bot_post_access(channel, context.guild.me)
    prepared = workflow.prepare_checkup(
        member, values["account_linked"], channel,
        values.get("additional_notes"),
    )
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])

    async def recheck() -> str | None:
        current_member = await resolve_member(context.guild, member.id, fresh=True)
        check_member(current_member, context.guild.me, requester=context.member, guild=context.guild)
        check_bot_post_access(channel, context.guild.me)
        current = workflow.prepare_checkup(
            current_member, values["account_linked"], channel,
            values.get("additional_notes"),
        )
        if current["issue"] is not None:
            return "The applicant no longer qualifies for that recruitment checkup."
        if current["message"] != prepared["message"]:
            return "The recruitment checkup message changed after the card was shown."
        return None

    async def run() -> ActionOutcome:
        confirmation = await workflow.post_checkup(prepared, actor_id=context.member.id, via="agent")
        details = confirmation.partition("\n")[2]
        return ActionOutcome(
            "complete", "private", text="\n".join(filter(None, (
                f"Recruitment checkup posted in {channel.mention}.", details))),
            result={"channel_id": channel.id},
        )

    return PreparedCommandChange(ChangePreview((
        ACTION_CHECKUP_LINE.format(channel=channel.mention),
    ), recheck, summary=ACTION_CHECKUP_LABEL,
       details=tuple(str(prepared["message"]).split("\n")), message_body=slice(None)), run)


async def run_checkup(context: Any,
                      values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_checkup(context, values)).run()


async def prepare_decline(context: Any,
                          values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None:
        raise ActionRefused('Recruitment messages are unavailable.')
    member = await resolve_member(context.guild, values["applicant"])
    check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    channel = await resolve_channel(
        context, values.get("channel") or context.source_message.channel.id,
    )
    check_bot_post_access(channel, context.guild.me)
    prepared = await workflow.prepare_decline(
        member, channel, values.get("additional_notes"),
    )
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])
    candidate = prepared["rename_candidate"]
    lines = [ACTION_DECLINE_LINE.format(member=member.mention,
                                        channel=channel.mention)]
    if candidate and candidate != prepared["old_name"]:
        lines.append((ACTION_TICKET_RENAME if len(candidate) <= 100
                      else ACTION_DECLINE_RENAME_SKIP).format(
            old=prepared["old_name"], new=candidate,
        ))
    details = tuple(prepared["message"].split("\n"))

    async def recheck() -> str | None:
        live_member = await resolve_member(context.guild, member.id, fresh=True)
        check_member(live_member, context.guild.me, requester=context.member, guild=context.guild)
        check_bot_post_access(channel, context.guild.me)
        live = await workflow.prepare_decline(
            live_member, channel, values.get("additional_notes"),
        )
        if live["issue"] is not None:
            return "The applicant can no longer be declined in that ticket."
        if live["message"] != prepared["message"]:
            return "The recruitment decline message changed after the card was shown."
        if live["rename_candidate"] != candidate:
            return "The ticket would be renamed differently after the decline."
        return None

    async def run() -> ActionOutcome:
        message = await workflow.post_decline(prepared, actor_id=context.member.id, via="agent")
        text = f"Declined {member.mention} and posted the decision in {channel.mention}."
        warning = message.partition("\n")[2]
        return ActionOutcome("complete", "private", text="\n".join(filter(None, (text, warning))),
                              result={"channel_id": channel.id},
                              after={"channel_id": channel.id,
                                     "channel_name": await context.bot.channel_renames.name(channel)})

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck, summary=ACTION_DECLINE_LABEL, details=details,
                      message_body=slice(None)), run,
    )


async def run_decline(context: Any,
                      values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_decline(context, values)).run()


async def prepare_finalize(context: Any,
                           values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None:
        raise ActionRefused('Recruitment messages are unavailable.')
    member = await resolve_member(context.guild, values["applicant"])
    check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    channel = await resolve_channel(
        context, values.get("channel") or context.source_message.channel.id,
    )
    prepared = await workflow.prepare_finalize(member, channel, context.guild)
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])
    if prepared["closes_ticket"]:
        guard(context, channel=channel,
              bot_permissions=("view_channel", "read_message_history", "manage_channels"))

    def check_roles() -> None:
        for role in (*prepared["remove_roles"], *prepared["add_roles"]):
            check_role(role, context.guild, context.guild.me, {}, requester=context.member)

    check_roles()
    lines = [ACTION_FINALIZE_LINE.format(member=member.mention,
                                         channel=channel.mention)]
    if prepared["old_name"] != prepared["new_name"]:
        lines.append(ACTION_TICKET_RENAME.format(
            old=prepared["old_name"], new=prepared["new_name"],
        ))
    lines.extend(ACTION_ROLE_REMOVE_LINE.format(
        role=role.mention, member=member.mention,
    ) for role in prepared["remove_roles"])
    lines.extend(ACTION_ROLE_ADD_LINE.format(
        role=role.mention, member=member.mention,
    ) for role in prepared["add_roles"])
    if prepared["closes_ticket"]:
        lines.append(ACTION_FINALIZE_CLOSE_LINE.format(log=f"<#{TICKETS_LOG}>", channel=channel.mention))
    signature = (
        prepared["old_name"], prepared["new_name"], prepared["closes_ticket"],
        tuple(role.id for role in prepared["remove_roles"]),
        tuple(role.id for role in prepared["add_roles"]),
    )

    async def recheck() -> str | None:
        live_member = await resolve_member(context.guild, member.id, fresh=True)
        check_member(live_member, context.guild.me, requester=context.member, guild=context.guild)
        check_roles()
        live = await workflow.prepare_finalize(live_member, channel, context.guild)
        if live["issue"]:
            return "The applicant's recruitment can no longer be finalized."
        if (live["old_name"], live["new_name"], live["closes_ticket"]) != signature[:3]:
            return "The ticket rename or closure for this finalization changed."
        if (tuple(role.id for role in live["remove_roles"]),
            tuple(role.id for role in live["add_roles"])) != signature[3:]:
            return "The roles that would be added or removed changed."
        return None

    async def run() -> ActionOutcome:
        confirmation = await workflow.post_finalize(prepared, actor_id=context.member.id, via="agent")
        text = f"Finalized {member.mention}'s trial in {channel.mention}."
        warnings = confirmation.partition("\n")[2]
        return ActionOutcome(
            "complete", "private", text="\n".join(filter(None, (text, warnings))),
            result={"channel_id": channel.id, "member_id": member.id},
            after={"channel_id": channel.id, "member_id": member.id,
                   "channel_name": await context.bot.channel_renames.name(channel),
                   "role_ids": tuple(role.id for role in member.roles)},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck, summary=ACTION_FINALIZE_LABEL), run,
    )


async def run_finalize(context: Any,
                       values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_finalize(context, values)).run()


async def prepare_accept(context: Any,
                         values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Recruitment")
    if workflow is None:
        raise ActionRefused('Recruitment messages are unavailable.')
    member = await resolve_member(context.guild, values["applicant"])
    check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    channel = await resolve_channel(
        context, values.get("channel") or context.source_message.channel.id,
    )
    check_bot_post_access(channel, context.guild.me)
    options = {
        "clans": values["clans"], "nickname": values["nickname"],
        "player_tags": values["player_tags"],
        "days": int(values.get("days", 7)),
        "channel": channel,
        "additional_notes": values.get("additional_notes"),
    }
    prepared = await workflow.prepare_accept(user=member, **options)
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])
    effects = (await asyncio.to_thread(workflow.accept_effects, prepared))
    if effects["missing_roles"]:
        raise ActionRefused(ACTION_ACCEPT_ROLE_MISSING.format(
            roles=", ".join(f"<@&{role_id}>" for role_id in effects["missing_roles"]),
        ))

    def check_roles() -> None:
        for role in (*effects["remove_roles"], *effects["add_roles"]):
            check_role(role, context.guild, context.guild.me, {}, requester=context.member)

    check_roles()
    lines = [ACTION_ACCEPT_LINE.format(
        member=member.mention, channel=channel.mention,
        clans=", ".join(prepared["valid_clans"]), days=prepared["days"],
    )]
    lines.extend(ACTION_ACCEPT_WARNING.format(message=warning)
                 for warning in prepared["warnings"])
    lines.append(ACTION_ACCEPT_NICKNAME.format(
        old=effects["nickname_before"] or member.display_name,
        new=effects["nickname_after"],
    ))
    lines.extend(ACTION_ROLE_REMOVE_LINE.format(
        role=role.mention, member=member.mention,
    ) for role in effects["remove_roles"])
    lines.extend(ACTION_ROLE_ADD_LINE.format(
        role=role.mention, member=member.mention,
    ) for role in effects["add_roles"])
    for row in prepared["player_rows"]:
        prior = effects["links_before"].get(row["player_tag"])
        old = (ACTION_ACCEPT_ACCOUNT_OLD.format(member=f"<@{prior['discord_user_id']}>")
               if prior else ACTION_ACCEPT_NO_LINK)
        lines.append(ACTION_ACCEPT_ACCOUNT.format(
            tag=row["player_tag"], old=old, member=member.mention,
        ))
    lines.append(ACTION_ACCEPT_ACHIEVEMENT.format(member=member.mention))
    details = tuple(prepared["welcome"].split("\n"))

    def signature(item, effect):
        return (
            item["valid_clans"], item["player_tags"], item["welcome"],
            tuple(role.id for role in effect["remove_roles"]),
            tuple(role.id for role in effect["add_roles"]),
            {tag: link["discord_user_id"] for tag, link in effect["links_before"].items() if link},
            effect["nickname_before"] or item["user"].display_name,
        )

    initial = signature(prepared, effects)
    prepared_member = member
    player_rows = prepared["player_rows"]

    async def recheck() -> str | None:
        nonlocal prepared_member, player_rows
        live_member = await resolve_member(context.guild, member.id, fresh=True)
        check_member(live_member, context.guild.me, requester=context.member, guild=context.guild)
        check_bot_post_access(channel, context.guild.me)
        live = await workflow.prepare_accept(user=live_member, **options)
        if live["issue"]:
            return "The recruitment acceptance can no longer be prepared for those clans and accounts."
        live_effects = await asyncio.to_thread(workflow.accept_effects, live)
        if live_effects["missing_roles"]:
            return "A role needed to start the trial is no longer available."
        for role in (*live_effects["remove_roles"], *live_effects["add_roles"]):
            check_role(role, context.guild, context.guild.me, {}, requester=context.member)
        clans, tags, welcome, remove_roles, add_roles, owners, old_nickname = signature(live, live_effects)
        if clans != initial[0]:
            return "The clans included in the trial changed."
        if tags != initial[1]:
            return "The Clash accounts that would be linked changed."
        if welcome != initial[2]:
            return "The recruitment welcome message changed after the card was shown."
        if (remove_roles, add_roles) != initial[3:5]:
            return "The roles that would be added or removed changed."
        if owners != initial[5]:
            return "The owners of the Clash accounts that would be linked changed."
        if old_nickname != initial[6]:
            return "The nickname that would be replaced changed."
        prepared_member = live_member
        player_rows = live["player_rows"]
        return None

    async def run() -> ActionOutcome:
        result = await workflow.perform_accept(
            user=prepared_member, valid_clans=list(prepared["valid_clans"]),
            nickname=prepared["nickname"], days=prepared["days"],
            target_channel=channel,
            additional_notes=prepared["additional_notes"],
            player_tags=list(prepared["player_tags"]),
            player_rows=list(player_rows),
            actor_id=context.member.id, via="agent",
        )
        if result["issue"]:
            raise ActionRefused(result["issue"])
        text = (result["message"] or "" if result["failures"] else
                f"Accepted {member.mention} for {', '.join(prepared['valid_clans'])} "
                f"and started a {prepared['days']}-day trial.")
        return ActionOutcome(
            "complete", "private",
            text="\n".join(filter(None, (text, result.get("rename_notice")))),
            result={"member_id": member.id, "channel_id": channel.id,
                    "failures": list(result["failures"])},
            after={"member_id": member.id, "channel_id": channel.id,
                   "failures": list(result["failures"])},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck, summary=ACTION_ACCEPT_LABEL, details=details,
                      message_body=slice(None), before={
                          "member_id": member.id,
                          "nickname": effects["nickname_before"],
                          "role_ids": tuple(role.id for role in member.roles),
                          "links": effects["links_before"],
                      }),
        run,
    )


async def run_accept(context: Any,
                     values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_accept(context, values)).run()


def recruitment_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter(
            "/opinion", "private", run_opinion,
            entity_options=(("ticket", "discord_channel"),),
            capability_name="applicant_second_opinion",
        ),
        CommandAdapter(
            "/recstatements", "confirm", run_recstatement,
            prepare=prepare_recstatement, action_class=ActionClass.CHANGE,
            capability_name="send_applicant_statement",
        ),
        CommandAdapter(
            "/checkup", "confirm", run_checkup,
            prepare=prepare_checkup, action_class=ActionClass.CHANGE,
            entity_options=(("applicant", "discord_member"), ("channel", "discord_channel")),
            capability_name="start_applicant_checkup",
            tool_description="Carry out /checkup for an authorized requester to start the recruitment conversation and include any remaining setup steps.",
        ),
        CommandAdapter(
            "/decline", "confirm", run_decline,
            prepare=prepare_decline, action_class=ActionClass.IRREVERSIBLE,
            entity_options=(("applicant", "discord_member"), ("channel", "discord_channel")),
            capability_name="decline_applicant",
            tool_description="Carry out /decline for an authorized requester to decline an applicant and send the decision.",
        ),
        CommandAdapter(
            "/finalize", "confirm", run_finalize,
            prepare=prepare_finalize, action_class=ActionClass.IRREVERSIBLE,
            entity_options=(("applicant", "discord_member"), ("channel", "discord_channel")),
            capability_name="finalize_trial",
            tool_description="Carry out /finalize for an authorized requester to close out a recruit's trial and give them full member access. The recruit's ticket is saved as a transcript and deleted 24 hours later.",
        ),
        CommandAdapter(
            "/accept", "confirm", run_accept,
            prepare=prepare_accept, action_class=ActionClass.IRREVERSIBLE,
            entity_options=(("applicant", "discord_member"), ("channel", "discord_channel")),
            capability_name="accept_applicant",
            tool_description="Carry out /accept for an authorized requester to accept an applicant, link their accounts and start their trial.",
            option_max_lengths=(("nickname", MAX_NICKNAME_LENGTH),),
        ),
    )
