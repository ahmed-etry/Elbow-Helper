"""Confirmed roster signup and removal actions."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.domain.player_tags import normalize_player_tag
from elbow_helper.infrastructure.ai import AgentToolDefinition

from elbow_helper.agent.engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import ACCESS_LEAD_PLUS, require_evidence_access
from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview, PreparedAction
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.engine.models import AgentCapabilityEffect, AgentRequestContext, RegisteredAgentTool
from elbow_helper.agent.conversation.wording import ACTION_ROSTER_ACCOUNT_LABEL, ACTION_ROSTER_BULK_LABEL, ACTION_ROSTER_REMOVE_LABEL, ACTION_UNAVAILABLE
from elbow_helper.agent.discord_actions.safety import check_member, check_role, present_members, resolve_member
from .management import (
    can_manage_roster, check_roster_posts,
    require_roster_management_access,
)


def roster_account_management_tools() -> tuple[RegisteredAgentTool, ...]:
    schema = {"type": "object", "properties": {
        "roster_id": {"type": "integer", "minimum": 1},
        "member_id": {"type": "integer", "minimum": 1},
        "accounts": {"type": "array", "items": {"type": "string"},
                     "minItems": 1, "uniqueItems": True},
    }, "required": ["roster_id", "accounts"], "additionalProperties": False}
    return (
        RegisteredAgentTool(AgentToolDefinition(
            name="signup_roster_accounts",
            description=(
                "Perform the Sign Up button's action on an open roster post, including CWL signup, "
                "for the requester's selected linked Clash accounts or another member's "
                "when the roster's rules allow it."
            ),
            parameters=schema,
        ), prepare_roster_signup, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
            contract=CapabilityContract(entity_fields=(
                    ("roster_id", "roster"),
                    ("member_id", "discord_member"),
                    ("accounts", "clash_account_set"),
                ), source_scope="request_context"),
        ),
        RegisteredAgentTool(AgentToolDefinition(
            name="remove_roster_accounts",
            description=(
                "Perform the Opt-out button's action on an open roster post, including CWL signup, "
                "for the requester's selected linked Clash accounts or another member's "
                "when the roster's rules allow it."
            ),
            parameters=schema,
        ), prepare_roster_removal, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
            contract=CapabilityContract(entity_fields=(
                    ("roster_id", "roster"),
                    ("member_id", "discord_member"),
                    ("accounts", "clash_account_set"),
                ), source_scope="request_context"),
        ),
        RegisteredAgentTool(AgentToolDefinition(
            name="bulk_add_roster_accounts",
            description="Add linked Clash accounts to an open roster by player tag.",
            parameters={"type": "object", "properties": {
                "roster_id": {"type": "integer", "minimum": 1},
                "player_tags": {"type": "array", "items": {"type": "string"},
                                "minItems": 1, "uniqueItems": True},
            }, "required": ["roster_id", "player_tags"], "additionalProperties": False},
        ), prepare_bulk_roster_add, AgentCapabilityEffect.COMMAND, ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("roster_id", "roster"), ("player_tags", "clash_account_set")),
                source_scope="request_context",
            ),
        ),
        RegisteredAgentTool(AgentToolDefinition(
            name="remove_roster_signup_rows",
            description="Remove any selected current signup rows from a roster.",
            parameters={"type": "object", "properties": {
                "roster_id": {"type": "integer", "minimum": 1},
                "accounts": {"type": "array", "items": {"type": "string"},
                             "minItems": 1, "uniqueItems": True},
            }, "required": ["roster_id", "accounts"], "additionalProperties": False},
        ), prepare_roster_row_removal, AgentCapabilityEffect.COMMAND,
            ActionClass.CHANGE,
            contract=CapabilityContract(
                entity_fields=(("roster_id", "roster"), ("accounts", "clash_account_set")),
                source_scope="request_context",
            ),
        ),
    )


async def prepare_roster_row_removal(context: AgentRequestContext,
                                     values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    require_roster_management_access(context)
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    state = await workflow.roster_signed_rows(values["roster_id"])
    if state is None or state["roster"].guild_id != context.guild.id:
        raise ActionRefused('That roster is unavailable.')
    roster = state["roster"]
    selected = []
    for value in values["accounts"]:
        tag = normalize_player_tag(value)
        matches = [row for row in state["members"]
                   if row.player_tag == tag
                   or row.player_name.casefold() == value.strip().casefold()]
        if len(matches) != 1:
            return {"status": "needs_input",
                    "issue": ("More than one signed-up account has that name. Use a player tag."
                              if matches else "That account isn't signed up for this roster.")}
        if matches[0].player_tag not in {row.player_tag for row in selected}:
            selected.append(matches[0])
    role = context.guild.get_role(roster.role_id) if roster.role_id else None
    if role is not None:
        check_role(role, context.guild, context.guild.me, {}, requester=context.member)
    owner_ids = tuple(dict.fromkeys(row.discord_user_id for row in selected))
    owners = await present_members(context.guild, owner_ids)
    for owner in owners.values():
        check_member(owner, context.guild.me, requester=context.member, guild=context.guild)
    await check_roster_posts(context, state["posts"])
    selected_tags = {row.player_tag for row in selected}

    async def role_losses(rows, present):
        remaining = {row.discord_user_id for row in rows if row.player_tag not in selected_tags}
        return {member_id for member_id in present if role is not None
                and member_id not in remaining
                and await workflow.roster_signup_role_changes(roster, member_id, should_have=False)}

    losing_role = await role_losses(state["members"], owners)
    lines = [
        f"➖ Remove **{row.player_name}** `{row.player_tag}`, "
        f"signed up by <@{row.discord_user_id}>, from **{roster.name}**"
        for row in selected
    ]
    if role is not None:
        lines.extend(f"<@{member_id}> will lose {role.mention}."
                     for member_id in owners if member_id in losing_role)

    async def recheck() -> str | None:
        if not can_manage_roster(context):
            return "The requester can no longer manage rosters."
        current = await workflow.roster_signed_rows(values["roster_id"])
        if current is None:
            return "That roster no longer exists."
        item = current["roster"]
        if item is None or item.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if item.name != roster.name:
            return "The roster was renamed after the card was shown."
        if item.role_id != roster.role_id:
            return "The roster's signup role changed after the card was shown."
        signed = {(row.player_tag, row.discord_user_id) for row in current["members"]}
        if any((row.player_tag, row.discord_user_id) not in signed for row in selected):
            return "A selected signup is gone or belongs to a different member."
        if role is not None:
            check_role(context.guild.get_role(item.role_id), context.guild, context.guild.me, {},
                       requester=context.member)
        present = await present_members(context.guild, owner_ids)
        for owner in present.values():
            check_member(owner, context.guild.me, requester=context.member, guild=context.guild)
        if await role_losses(current["members"], present) != losing_role:
            return "The members who would lose the signup role changed."
        await check_roster_posts(context, current["posts"])
        return None

    async def run() -> ActionOutcome:
        result = await workflow.remove_roster_signup_rows(
            values["roster_id"], [row.player_tag for row in selected])
        if not result.changed:
            raise ActionRefused(result.message)
        accounts = ", ".join(f"**{row.player_name}** `{row.player_tag}`"
                             for row in selected if row.player_tag in result.affected_tags)
        text = f"Removed {accounts} from **{roster.name}**."
        return ActionOutcome("complete", "private", text="\n".join((text, *result.notices)))

    context.state.proposed_changes.append(PreparedAction(
        "remove_roster_signup_rows", {"roster_id": roster.id,
                                      "accounts": [row.player_tag for row in selected]},
        ChangePreview(tuple(lines), recheck, summary=ACTION_ROSTER_REMOVE_LABEL),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


async def prepare_bulk_roster_add(context: AgentRequestContext,
                                  values: Mapping[str, Any]) -> Mapping[str, Any]:
    await require_evidence_access(context)
    if not can_manage_roster(context):
        return {"error": ACTION_UNAVAILABLE, "required_access": [ACCESS_LEAD_PLUS],
                "cause": "access_denied"}
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    raw_tags = " ".join(values["player_tags"])
    try:
        state = await workflow.bulk_add_roster_preview(values["roster_id"], raw_tags)
    except ValueError as exc:
        return {"status": "needs_input", "issue": str(exc)}
    roster = state["roster"]
    if roster.guild_id != context.guild.id:
        raise ActionRefused('That roster is unavailable.')
    if all(row[3] for row in state["accounts"]):
        return {"status": "no_change"}
    role = context.guild.get_role(roster.role_id) if roster.role_id else None
    if role is not None:
        check_role(role, context.guild, context.guild.me, {}, requester=context.member)
    members = await present_members(context.guild, dict.fromkeys(
        member_id for _, _, member_id, _ in state["accounts"]))
    for member in members.values():
        check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    await check_roster_posts(context, state["posts"])
    lines = [f"📝 Sign up **{name}** `{tag}`, linked to <@{member_id}>, for **{roster.name}**"
             for tag, name, member_id, signed in state["accounts"] if not signed]
    details = tuple(f"**{name}** `{tag}`, linked to <@{member_id}>, is already signed up."
                    for tag, name, member_id, signed in state["accounts"] if signed)
    gaining_role = set()
    if role is not None:
        gaining_role = {member_id for member_id in state["adding_members"]
                        if await workflow.roster_signup_role_changes(
                            roster, member_id, should_have=True)}
        lines.extend(f"<@{member_id}> will get {role.mention}."
                     for member_id in state["adding_members"] if member_id in gaining_role)

    async def recheck() -> str | None:
        if not can_manage_roster(context):
            return "The requester can no longer manage rosters."
        item = await workflow.get_roster(roster.id)
        if item is None or item.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if item.name != roster.name:
            return "The roster was renamed after the card was shown."
        if item.role_id != roster.role_id:
            return "The roster's signup role changed after the card was shown."
        if item.status != "open" or item.active_cycle_id is None:
            return "The roster is no longer open for signups."
        try:
            current = await workflow.bulk_add_roster_preview(roster.id, raw_tags)
        except ValueError:
            latest = await workflow.get_roster(roster.id)
            if latest is None:
                return "That roster no longer exists."
            if latest.status != "open" or latest.active_cycle_id is None:
                return "The roster is no longer open for signups."
            return "A selected account is no longer linked to a server member."
        if [(tag, owner) for tag, _, owner, _ in current["accounts"]] != [
                (tag, owner) for tag, _, owner, _ in state["accounts"]]:
            return "A selected account is now linked to a different member."
        if [signed for _, _, _, signed in current["accounts"]] != [
                signed for _, _, _, signed in state["accounts"]]:
            return "Whether a selected account is already signed up changed."
        if current["adding_tags"] != state["adding_tags"]:
            return "The available roster space changed which accounts would be added."
        if role is not None:
            check_role(context.guild.get_role(item.role_id), context.guild, context.guild.me, {},
                       requester=context.member)
        for member in members.values():
            check_member(member, context.guild.me, requester=context.member, guild=context.guild)
        if role is not None:
            for member_id in current["adding_members"]:
                gains_role = await workflow.roster_signup_role_changes(item, member_id, should_have=True)
                if gains_role != (member_id in gaining_role):
                    return "The members who would gain the signup role changed."
        await check_roster_posts(context, current["posts"])
        return None

    async def run() -> ActionOutcome:
        result = await workflow.bulk_add_roster_tags(values["roster_id"], raw_tags)
        if not result.changed:
            raise ActionRefused(result.message)
        accounts = ", ".join(f"**{name}** `{tag}`" for tag, name, _, _ in state["accounts"]
                             if tag in result.affected_tags)
        text = f"Signed up {accounts} for **{roster.name}**."
        return ActionOutcome("complete", "private", text="\n".join((text, *result.notices)))

    context.state.proposed_changes.append(PreparedAction(
        "bulk_add_roster_accounts", {"roster_id": roster.id},
        ChangePreview((), recheck, summary=ACTION_ROSTER_BULK_LABEL, details=(*lines, *details)),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}


async def prepare_roster_signup(context: AgentRequestContext,
                                values: Mapping[str, Any]) -> Mapping[str, Any]:
    return await _prepare(context, values, mode="signup")


async def prepare_roster_removal(context: AgentRequestContext,
                                 values: Mapping[str, Any]) -> Mapping[str, Any]:
    return await _prepare(context, values, mode="remove")


async def _prepare(context: AgentRequestContext, values: Mapping[str, Any],
                   *, mode: str) -> Mapping[str, Any]:
    await require_evidence_access(context)
    workflow = context.bot.get_cog("Rosters")
    if workflow is None:
        raise ActionRefused('That roster is unavailable.')
    roster_id = values["roster_id"]
    member_id = values.get("member_id") or context.member.id
    for_other_member = member_id != context.member.id
    if for_other_member:
        require_roster_management_access(context)
    member = await resolve_member(context.guild, member_id)
    check_member(member, context.guild.me, requester=context.member, guild=context.guild)
    state = await workflow.prepare_roster_account_selection(
        roster_id, member_id, mode=mode,
        for_other_member=for_other_member)
    roster, picker = state
    if roster is None or roster.guild_id != context.guild.id:
        return {"status": "needs_input", "issue": 'That roster is unavailable.'}
    if roster.buttons_hidden and not can_manage_roster(context):
        return {"status": "needs_input", "issue": "This roster's post has no Signup or Opt-out button."}
    if not picker.accounts:
        return {"status": "needs_input", "issue": picker.message if picker else 'That roster is unavailable.'}
    selected, issue = workflow.resolve_roster_account_choices(
        picker.accounts, list(values["accounts"]))
    if issue:
        return {"status": "needs_input", "issue": issue,
                "available_accounts": [{"name": account.player_name, "tag": account.player_tag}
                                       for account in picker.accounts]}
    role = context.guild.get_role(roster.role_id) if roster.role_id else None
    if role is not None:
        check_role(role, context.guild, context.guild.me, {}, requester=context.member)
    selected_accounts = [account for account in picker.accounts
                         if account.player_tag in selected]
    preview_state = await workflow.roster_edit_state(roster)
    await check_roster_posts(context, preview_state["posts"])
    signing_up = mode == "signup"
    signup_slots = min(len(selected), roster.max_members - preview_state["account_count"])
    accounts = {account.player_tag: f"**{account.player_name}** `{account.player_tag}`"
                for account in selected_accounts}
    if signing_up:
        owner = f"{member.mention}'s " if for_other_member else ""
        lines = [f"📝 Sign up {owner}{account} for **{roster.name}**"
                 for account in accounts.values()]
    else:
        lines = [f"➖ Remove {member.mention}'s {account} from **{roster.name}**"
                 for account in accounts.values()]

    async def role_changes(picker) -> bool:
        return (role is not None
                and (signing_up or all(account.player_tag in selected for account in picker.accounts))
                and await workflow.roster_signup_role_changes(
                    roster, member_id, should_have=signing_up))

    changes_role = await role_changes(picker)
    if changes_role:
        verb = "get" if signing_up else "lose"
        who = f"{member.mention} will" if for_other_member else "You'll"
        lines.append(f"{who} {verb} {role.mention}")
    snapshots = {account.player_tag: account for account in picker.accounts}

    async def recheck() -> str | None:
        nonlocal snapshots
        if for_other_member and not can_manage_roster(context):
            return "The requester can no longer manage another member's roster signups."
        live_member = await resolve_member(context.guild, member_id, fresh=True)
        check_member(live_member, context.guild.me, requester=context.member, guild=context.guild)
        item, current = await workflow.prepare_roster_account_selection(
            roster_id, member_id, mode=mode, for_other_member=for_other_member)
        if item is None or item.guild_id != context.guild.id:
            return "That roster is no longer available in this server."
        if item.name != roster.name:
            return "The roster was renamed after the card was shown."
        if item.role_id != roster.role_id:
            return "The roster's signup role changed after the card was shown."
        if item.buttons_hidden and not can_manage_roster(context):
            return "The roster's signup controls are no longer available to the requester."
        if item.status != "open" or item.active_cycle_id is None:
            return "The roster is no longer open for signup changes."
        fresh_accounts = {account.player_tag: account for account in current.accounts}
        if any(tag not in fresh_accounts for tag in selected):
            return "A selected account is no longer eligible for that signup change."
        if role is not None:
            check_role(context.guild.get_role(item.role_id), context.guild, context.guild.me, {},
                       requester=context.member)
        if await role_changes(current) != changes_role:
            return "Whether the member would gain or lose the signup role changed."
        live = await workflow.roster_edit_state(item)
        if signing_up and min(len(selected), item.max_members - live["account_count"]) != signup_slots:
            return "The available roster space changed how many selected accounts would be added."
        await check_roster_posts(context, live["posts"])
        snapshots = fresh_accounts
        return None

    async def run() -> ActionOutcome:
        result = await workflow.change_roster_accounts(
            roster_id, member_id=member_id, player_tags=selected,
            mode=mode, account_snapshots=snapshots,
            bypass_min_townhall=for_other_member,
        )
        if not result.changed:
            raise ActionRefused(result.message)
        text = [
            (f"{accounts[tag]} is signed up for **{roster.name}**." if signing_up
             else f"Removed {accounts[tag]} from **{roster.name}**.")
            for tag in result.affected_tags
        ]
        return ActionOutcome("complete", "private", text="\n".join((*text, *result.notices)),
                              after={"accounts": list(result.affected_tags)})

    context.state.proposed_changes.append(PreparedAction(
        "signup_roster_accounts" if mode == "signup" else "remove_roster_accounts",
        {"roster_id": roster_id, "member_id": member_id, "accounts": selected},
        ChangePreview(tuple(lines), recheck, summary=ACTION_ROSTER_ACCOUNT_LABEL),
        run, action_class=ActionClass.CHANGE,
    ))
    return {"status": "confirmation_required"}
