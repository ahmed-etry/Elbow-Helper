"""Hibernation commands through the member-state feature."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


from elbow_helper.agent.discord_actions.safety import check_member, check_role, resolve_member

from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_HIBERNATE_FALLBACK, ACTION_HIBERNATE_LABEL, ACTION_HIBERNATE_LINE, ACTION_HIBERNATE_MISSING_ROLE, ACTION_HIBERNATE_NOTICE, ACTION_ROLE_ADD_LINE, ACTION_ROLE_REMOVE_LINE, ACTION_HIBERNATE_SAVE_ROLE, ACTION_HIBERNATE_SAVE_RANK, ACTION_PREVIEW_BLANK, ACTION_REACTIVATE_LINE, ACTION_REACTIVATE_ACHIEVEMENT, ACTION_TICKET_CONTROLS, ACTION_REACTIVATE_FALLBACK, ACTION_REACTIVATE_LABEL
from elbow_helper.agent.actions.outcomes import ActionOutcome, embed_text
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange


async def prepare_hibernate(context: Any,
                            values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Hibernate")
    if workflow is None:
        raise ActionRefused('Hibernation is unavailable.')
    member = await resolve_member(context.guild, values["user"])
    check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    plan = workflow.prepare_hibernation(context.guild, member)
    if plan["issue"]:
        raise ActionRefused(plan["issue"])
    if plan["missing_role_ids"]:
        raise ActionRefused(ACTION_HIBERNATE_MISSING_ROLE.format(
            roles=", ".join(f"<@&{role_id}>" for role_id in plan["missing_role_ids"]),
        ))

    def check_roles(current_plan) -> None:
        for role in (*current_plan["to_remove"], *current_plan["to_add"]):
            check_role(role, context.guild, context.guild.me, {}, requester=context.member)

    check_roles(plan)
    notice = workflow.hibernation_notice_preview(member)
    lines = [ACTION_HIBERNATE_LINE.format(member=member.mention,
                                          date=f"<t:{plan['unix_ts']}:F>"),
             ACTION_HIBERNATE_NOTICE.format(member=member.mention)]
    lines.extend(ACTION_HIBERNATE_SAVE_ROLE.format(role=f"<@&{role_id}>")
                 for role_id in plan["stored_role_ids"])
    lines.extend(ACTION_HIBERNATE_SAVE_RANK.format(role=f"<@&{role_id}>")
                 for role_id in plan["snapshot_role_ids"])
    lines.extend(ACTION_ROLE_REMOVE_LINE.format(
        role=role.mention, member=member.mention,
    ) for role in plan["to_remove"])
    lines.extend(ACTION_ROLE_ADD_LINE.format(
        role=role.mention, member=member.mention,
    ) for role in plan["to_add"])
    lines.append(ACTION_HIBERNATE_FALLBACK.format(
        channel=f"<#{plan['fallback_channel_id']}>",
    ))
    details = tuple(notice.split("\n"))
    signature = (
        tuple(plan["stored_role_ids"]), tuple(plan["snapshot_role_ids"]),
        tuple(role.id for role in plan["to_remove"]),
        tuple(role.id for role in plan["to_add"]), notice,
    )

    async def recheck() -> str | None:
        current_member = await resolve_member(context.guild, member.id, fresh=True)
        check_member(current_member, context.guild.me, requester=context.member, guild=context.guild)
        current = workflow.prepare_hibernation(context.guild, current_member)
        if current["issue"]:
            return "The member is no longer eligible for hibernation."
        if current["missing_role_ids"]:
            return "A role needed to hibernate the member is no longer available."
        check_roles(current)
        if signature[:4] != (
            tuple(current["stored_role_ids"]), tuple(current["snapshot_role_ids"]),
            tuple(role.id for role in current["to_remove"]),
            tuple(role.id for role in current["to_add"]),
        ):
            return "The roles that would be saved, removed, or added changed."
        if workflow.hibernation_notice_preview(current_member) != signature[4]:
            return "The hibernation notice that would be sent changed."
        return None

    async def run() -> ActionOutcome:
        plan["via"] = "agent"
        await workflow.hibernate_member(context.guild, context.member, plan)
        state = workflow.hibernation_member_state(member.id)
        if (state is None or state.get("roles") != list(plan["stored_role_ids"])
                or "hibernation_progress" in state):
            raise OSError("Hibernation state could not be verified")
        return ActionOutcome(
            "complete", "private", text=f"Moved {member.mention} into hibernation.",
            result={"member_id": member.id},
            after={"member_id": member.id, "state": state},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck, summary=ACTION_HIBERNATE_LABEL, details=details,
                      message_body=slice(None),
                      before={"member_id": member.id,
                              "role_ids": tuple(role.id for role in member.roles)}),
        run,
    )


async def run_hibernate(context: Any,
                        values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_hibernate(context, values)).run()


async def prepare_reactivate(context: Any,
                             values: Mapping[str, Any]) -> PreparedCommandChange:
    workflow = context.bot.get_cog("Hibernate")
    if workflow is None:
        raise ActionRefused('Hibernation is unavailable.')
    target_id = values.get("user") or context.member.id
    target = await resolve_member(context.guild, target_id)
    check_member(target, context.guild.me, requester=context.member, guild=context.guild)
    force = target.id != context.member.id
    plan = workflow.prepare_reactivation(
        guild=context.guild, actor=context.member,
        target=target, force_reactivate=force,
    )
    if plan["issue"]:
        raise ActionRefused(plan["issue"])
    if plan["missing_role_ids"]:
        raise ActionRefused(ACTION_HIBERNATE_MISSING_ROLE.format(
            roles=", ".join(f"<@&{role_id}>" for role_id in plan["missing_role_ids"]),
        ))

    def check_roles(current_plan) -> None:
        for role in (*current_plan["to_remove"], *current_plan["to_add"]):
            check_role(role, context.guild, context.guild.me, {}, requester=context.member)

    check_roles(plan)
    ticket = plan["ticket"]
    category = ticket["category"]
    recipients = ", ".join((target.mention, *(f"<@&{role_id}>" for role_id in ticket["visible_role_ids"])))
    place = f" in {category.mention}" if category else ""
    lines = [ACTION_REACTIVATE_LINE.format(member=target.mention),
             f"Open **{ticket['name']}**{place} for {recipients}."]
    lines.extend(ACTION_ROLE_REMOVE_LINE.format(
        role=role.mention, member=target.mention,
    ) for role in plan["to_remove"])
    lines.extend(ACTION_ROLE_ADD_LINE.format(
        role=role.mention, member=target.mention,
    ) for role in plan["to_add"])
    lines.append(ACTION_REACTIVATE_ACHIEVEMENT.format(member=target.mention))
    details = ticket["welcome"].split("\n")
    message_body = slice(0, len(details))
    details.extend(line or ACTION_PREVIEW_BLANK
                   for line in embed_text(ticket["embed"]).splitlines())
    lines.append(ACTION_TICKET_CONTROLS)
    if plan["fallback_thread_id"]:
        lines.append(ACTION_REACTIVATE_FALLBACK.format(
            thread=f"<#{plan['fallback_thread_id']}>",
        ))

    def signature(item):
        ticket = item["ticket"]
        return (
            item["info"], tuple(role.id for role in item["to_remove"]),
            tuple(role.id for role in item["to_add"]),
            item["fallback_thread_id"], ticket["name"],
            ticket["category"].id if ticket["category"] else None,
            ticket["visible_role_ids"], ticket["bot_member_id"],
            ticket["welcome"], ticket["embed"].to_dict(),
        )

    initial = signature(plan)

    async def recheck() -> str | None:
        live_target = await resolve_member(context.guild, target.id, fresh=True)
        check_member(live_target, context.guild.me, requester=context.member, guild=context.guild)
        current = workflow.prepare_reactivation(
            guild=context.guild, actor=context.member,
            target=live_target, force_reactivate=force,
        )
        if current["issue"]:
            return "The member can no longer be reactivated with the selected option."
        if current["missing_role_ids"]:
            return "A role needed to reactivate the member is no longer available."
        check_roles(current)
        live = signature(current)
        if live[0] != initial[0]:
            return "The member's saved hibernation details changed."
        if live[1:3] != initial[1:3]:
            return "The roles that would be added or removed changed."
        if live[3] != initial[3]:
            return "The fallback thread for the reactivation changed."
        if live[4] != initial[4]:
            return "The reactivation ticket would have a different name."
        if live[5:8] != initial[5:8]:
            return "The reactivation ticket's destination or access changed."
        if live[8:] != initial[8:]:
            return "The message that would be posted in the reactivation ticket changed."
        return None

    async def run() -> ActionOutcome:
        plan["via"] = "agent"
        result = await workflow.reactivate_member(plan)
        if workflow.hibernation_member_state(target.id) is not None:
            raise OSError("Reactivation state could not be verified")
        channel = result["ticket"]
        if channel.id != result["ticket_channel_id"]:
            raise OSError("Reactivation ticket could not be verified")
        return ActionOutcome(
            "complete", "private", text=f"Reactivated {target.mention}.\n{result['message']}",
            result={"member_id": target.id,
                    "ticket_channel_id": result["ticket_channel_id"]},
            after={"member_id": target.id,
                   "ticket_channel_id": result["ticket_channel_id"]},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_REACTIVATE_LABEL, details=tuple(details),
                      message_body=message_body,
                      before={"member_id": target.id, "state": plan["info"],
                              "role_ids": tuple(role.id for role in target.roles)}),
        run,
    )


async def run_reactivate(context: Any,
                         values: Mapping[str, Any]) -> ActionOutcome:
    return await (await prepare_reactivate(context, values)).run()


def hibernation_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter(
            "/hibernate", "confirm", run_hibernate,
            prepare=prepare_hibernate, action_class=ActionClass.CHANGE,
            entity_options=(("user", "discord_member"),), capability_name="hibernate_member",
            tool_description="Carry out /hibernate for an authorized requester to save a member's roles and move them into hibernation."),
        CommandAdapter(
            "/reactivate", "confirm", run_reactivate,
            prepare=prepare_reactivate, action_class=ActionClass.CHANGE,
            entity_options=(("user", "discord_member"),), capability_name="reactivate_member",
            tool_description=(
                "Restore roles and open a reactivation ticket for the requester as /reactivate or Reactivate Me does."
            )),
    )
