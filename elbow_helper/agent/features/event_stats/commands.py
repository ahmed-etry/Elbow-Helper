"""Event tracker command adapters."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.agent.safety.access import ACCESS_LEAD, has_access_requirements
from elbow_helper.features.event_stats.commands import open_event_panel

from elbow_helper.agent.actions.contracts import ActionRefused, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_UNAVAILABLE
from elbow_helper.agent.conversation.wording import ACTION_EVENT_UPDATE_LABEL, ACTION_EVENT_UPDATE_LINE
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter


async def run_event_panel(context: Any, values: Mapping[str, Any]) -> ActionOutcome:
    del values
    if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
        return ActionOutcome.unavailable()
    workflow = context.bot.get_cog("EventStatsCog")
    if workflow is None:
        return ActionOutcome.unavailable()

    async def open_panel(interaction):
        if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
            await interaction.response.send_message(ACTION_UNAVAILABLE, ephemeral=True)
            return
        await open_event_panel(interaction, workflow, context.guild)

    return ActionOutcome("complete", "private", private_panel=open_panel)


def event_adapters() -> tuple[CommandAdapter, ...]:
    return (
        CommandAdapter("/event panel", "private", run_event_panel),
        CommandAdapter("/event update", "confirm", run_event_update,
                       prepare=prepare_event_update),
    )


async def prepare_event_update(context: Any, values: Mapping[str, Any]) -> ChangePreview:
    del values
    if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
        raise ActionRefused("Event stats are unavailable")
    workflow = context.bot.get_cog("EventStatsCog")
    if workflow is None:
        raise ActionRefused("Event stats are unavailable")
    snapshot = workflow.queries.snapshot(context.guild)
    targets = tuple((row.event_key, row.name) for row in snapshot.rows)

    async def recheck() -> str | None:
        if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
            return "The requester no longer has leadership access to refresh event counts."
        current = workflow.queries.snapshot(context.guild)
        if {(row.event_key, row.name) for row in current.rows} != set(targets):
            return "The event trackers shown on the refresh card changed."
        return None

    names = ", ".join(name for _, name in targets)
    line = f"🔄 Update counts for {names}" if names else "🔄 " + ACTION_EVENT_UPDATE_LINE.rstrip(".")
    return ChangePreview((), recheck, summary=ACTION_EVENT_UPDATE_LABEL, details=(line,),
                         detail_access=frozenset({ACCESS_LEAD}))


async def run_event_update(context: Any, values: Mapping[str, Any]) -> ActionOutcome:
    del values
    if not has_access_requirements(context.guild, context.member.id, {ACCESS_LEAD}):
        return ActionOutcome.unavailable()
    workflow = context.bot.get_cog("EventStatsCog")
    if workflow is None:
        return ActionOutcome.unavailable()
    await workflow.force_refresh(context.guild)
    return ActionOutcome("complete")
