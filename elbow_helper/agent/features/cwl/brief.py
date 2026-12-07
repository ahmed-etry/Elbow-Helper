"""CWL brief command adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.agent.discord_actions.safety import check_bot_post_access

from elbow_helper.agent.actions.contracts import ActionRefused, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_CWL_BRIEF_LABEL, ACTION_CWL_BRIEF_LINE
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter


async def _brief(context: Any, values: Mapping[str, Any]):
    workflow = context.bot.get_cog("CwlManagement")
    if workflow is None:
        raise ActionRefused("CWL briefs are unavailable")
    try:
        brief = await workflow.prepare_cwl_brief(
            clan=values["clan"], mode=values["mode"],
            helper_cwl=values["helper_cwl"], rotations=values["rotations"],
            lead_cwl=values.get("lead_cwl"), intro=values.get("intro"),
        )
    except ValueError as error:
        raise ActionRefused(str(error)) from error
    check_bot_post_access(brief.channel, context.guild.me)
    return workflow, brief


async def prepare_cwl_brief(context: Any, values: Mapping[str, Any]) -> ChangePreview:
    workflow, brief = await _brief(context, values)

    async def recheck() -> str | None:
        current, prepared = await _brief(context, values)
        if current is not workflow:
            return "The CWL management feature is no longer available."
        if prepared.channel.id != brief.channel.id:
            return "The CWL brief would go to a different channel."
        if prepared.content != brief.content:
            return "The text that would be posted in the CWL brief changed."
        return None

    return ChangePreview((
        ACTION_CWL_BRIEF_LINE.format(channel=brief.channel.mention),
    ), recheck, summary=ACTION_CWL_BRIEF_LABEL,
       details=tuple(brief.content.split("\n")), message_body=slice(None))


async def run_cwl_brief(context: Any, values: Mapping[str, Any]) -> ActionOutcome:
    workflow, brief = await _brief(context, values)
    await workflow.post_cwl_brief(brief)
    return ActionOutcome("complete", text=f"CWL brief posted in {brief.channel.mention}.",
                         result={"channel_id": brief.channel.id})


def cwl_brief_adapters() -> tuple[CommandAdapter, ...]:
    return (CommandAdapter("/cwl brief", "confirm", run_cwl_brief,
                           prepare=prepare_cwl_brief,
                           tool_description="Carry out /cwl brief for an authorized requester to post a clan's opening CWL briefing."),)
