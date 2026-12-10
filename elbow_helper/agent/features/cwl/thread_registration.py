"""Register a CWL thread through its feature operation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.agent.discord_actions.safety import check_bot_post_access

from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_CWL_REGISTER_LABEL, ACTION_CWL_REGISTER_LINE, ACTION_CWL_REGISTER_CLOSED, ACTION_CWL_REGISTER_WELCOME
from elbow_helper.agent.actions.outcomes import ActionOutcome, embed_text
from elbow_helper.agent.commands.registry import CommandAdapter


async def _registration(context: Any, values: Mapping[str, Any]):
    workflow = context.bot.get_cog("CwlManagement")
    if workflow is None:
        raise ActionRefused('CWL registration is unavailable.')
    prepared = await workflow.prepare_cwl_thread_registration(
        values["clan"], values["thread_id"],
    )
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])
    thread = prepared["thread"]
    if thread.guild.id != context.guild.id:
        raise ActionRefused('That thread is unavailable here.')
    if getattr(thread, "archived", False) or getattr(thread, "locked", False):
        raise ActionRefused(ACTION_CWL_REGISTER_CLOSED)
    check_bot_post_access(thread, context.guild.me)
    return workflow, prepared


async def prepare_cwl_register(context: Any,
                               values: Mapping[str, Any]) -> ChangePreview | ActionOutcome:
    workflow, prepared = await _registration(context, values)
    if prepared["status"] == "already":
        return ActionOutcome("complete", "private", text=prepared["message"])
    thread = prepared["thread"]
    lines = [ACTION_CWL_REGISTER_LINE.format(
        thread=thread.mention, clan=prepared["clan"],
    )]
    old_ids = set(prepared["prior_threads"])
    if (prepared["clan_thread_id"] and
            prepared["clan_thread_id"] != thread.id):
        old_ids.add(str(prepared["clan_thread_id"]))
    if old_ids:
        old_threads = ", ".join(f"<#{thread_id}>" for thread_id in sorted(old_ids))
        lines.append(f"Replaces {old_threads}.")
    welcome = workflow.cwl_registration_welcome_embed(prepared["clan"])
    lines.append(ACTION_CWL_REGISTER_WELCOME.format(thread=thread.mention))
    details = tuple(embed_text(welcome).splitlines())

    async def recheck() -> str | None:
        current, live = await _registration(context, values)
        if current is not workflow:
            return "The CWL management feature is no longer available."
        if live["status"] == "already":
            return "That thread is already registered for CWL updates."
        if (set(live["prior_threads"]) | ({str(live["clan_thread_id"])}
                if live["clan_thread_id"] and live["clan_thread_id"] != thread.id else set())) != old_ids:
            return "The CWL threads that would be replaced changed."
        return None

    return ChangePreview(tuple(lines), recheck,
                         summary=ACTION_CWL_REGISTER_LABEL, details=details,
                         before={"clan": prepared["clan"],
                                 "prior_threads": prepared["prior_data"],
                                 "clan_thread_id": prepared["clan_thread_id"]})


async def run_cwl_register(context: Any,
                           values: Mapping[str, Any]) -> ActionOutcome:
    workflow, prepared = await _registration(context, values)
    await workflow.apply_cwl_thread_registration(prepared)
    after = await workflow.prepare_cwl_thread_registration(
        values["clan"], values["thread_id"],
    )
    if after["issue"] or after["status"] != "already":
        raise OSError("CWL thread registration could not be verified")
    return ActionOutcome("complete", "private",
                         text=f"{prepared['clan']}'s CWL updates are set up in {prepared['thread'].mention}.",
                          after={"thread_id": prepared["thread"].id,
                                 "clan": prepared["clan"]})


def cwl_register_adapters() -> tuple[CommandAdapter, ...]:
    return (CommandAdapter("/cwl register", "confirm", run_cwl_register,
                           prepare=prepare_cwl_register,
                           action_class=ActionClass.CHANGE),)
