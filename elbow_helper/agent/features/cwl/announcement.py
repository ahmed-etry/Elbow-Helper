"""CWL roster announcements through the CWL feature."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from elbow_helper.agent.discord_actions.safety import check_bot_post_access
from elbow_helper.features.cwl.announcements import PENDING_ROSTER_HUB_LINK

from elbow_helper.agent.actions.contracts import ActionRefused, ActionClass, ChangePreview
from elbow_helper.agent.conversation.wording import ACTION_CWL_ANNOUNCEMENT_CHANNEL, ACTION_CWL_ANNOUNCEMENT_CYCLE, ACTION_CWL_ANNOUNCEMENT_HUB, ACTION_CWL_ANNOUNCEMENT_LABEL, ACTION_CWL_ANNOUNCEMENT_LINK, ACTION_CWL_ANNOUNCEMENT_PREVIEW_ONLY
from elbow_helper.agent.actions.outcomes import ActionOutcome
from elbow_helper.agent.commands.registry import CommandAdapter, PreparedCommandChange


def _options(values: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "mode": values["deadline_mode"], "deadline": values["deadline"],
        "timezone_name": values["timezone"],
        "delayed_deadline": values.get("delayed_deadline"),
        "intro": values.get("intro"),
    }


async def prepare_roster_announcement(
    context: Any, values: Mapping[str, Any],
) -> PreparedCommandChange | ActionOutcome:
    workflow = context.bot.get_cog("CwlManagement")
    if workflow is None:
        raise ActionRefused('CWL roster announcements are unavailable.')
    preview_only = bool(values.get("preview", False))
    prepared = workflow.prepare_roster_announcement(
        **_options(values), require_hub=preview_only,
    )
    if prepared["issue"]:
        raise ActionRefused(prepared["issue"])
    if preview_only:
        return ActionOutcome(
            "complete", "private",
            text=prepared["content_preview"] + "\n" + ACTION_CWL_ANNOUNCEMENT_PREVIEW_ONLY,
        )
    channel = await workflow.resolve_roster_announcement_channel()
    if channel is None or channel.guild.id != context.guild.id:
        raise ActionRefused('CWL roster announcements are unavailable.')
    check_bot_post_access(channel, context.guild.me)
    cycles = await workflow.roster_announcement_cycles(context.guild.id)
    if cycles is None:
        raise ActionRefused("CWL rosters aren't available, so the announcement wasn't posted.")
    try:
        names = await workflow.roster_announcement_roster_names(cycles)
    except ValueError as error:
        raise ActionRefused(str(error)) from error
    prior_release = workflow.roster_announcement_release_state()
    content = prepared["content_preview"].replace(
        f"]({PENDING_ROSTER_HUB_LINK})",
        f"] ({ACTION_CWL_ANNOUNCEMENT_LINK})",
    )
    lines = [ACTION_CWL_ANNOUNCEMENT_CHANNEL.format(channel=channel.mention)]
    if prepared["hub_url"] is None:
        lines.append(ACTION_CWL_ANNOUNCEMENT_HUB)
    lines.extend(ACTION_CWL_ANNOUNCEMENT_CYCLE.format(
        name=name,
    ) for name in names)
    details = tuple(content.split("\n"))

    async def recheck() -> str | None:
        live_channel = await workflow.resolve_roster_announcement_channel()
        if live_channel is None:
            return "The roster announcement channel is no longer available."
        if live_channel.id != channel.id:
            return "The roster announcement would go to a different channel."
        check_bot_post_access(live_channel, context.guild.me)
        live = workflow.prepare_roster_announcement(
            **_options(values), require_hub=False,
        )
        if live["issue"]:
            return "The roster announcement options or deadline are no longer valid."
        if live["content_preview"] != prepared["content_preview"]:
            return "The roster announcement text changed after the card was shown."
        if live["hub_url"] != prepared["hub_url"]:
            return "The roster hub link in the announcement changed."
        live_cycles = await workflow.roster_announcement_cycles(context.guild.id)
        if live_cycles is None:
            return "The CWL rosters are no longer available."
        if live_cycles != cycles:
            return "The signup cycles the announcement would release changed."
        if await workflow.roster_announcement_roster_names(cycles) != names:
            return "The names of the rosters in the announcement changed."
        if workflow.roster_announcement_release_state() != prior_release:
            return "The roster announcement release changed after the card was shown."
        return None

    async def run() -> ActionOutcome:
        result = await workflow.post_roster_announcement(prepared, channel)
        messages = result["messages"]
        if result["issue"]:
            if not messages:
                raise ActionRefused(result["issue"])
            # The post is live even though its placement release could not be saved.
            posted = {"status": "partial", "channel_id": channel.id,
                      "message_ids": [message.id for message in messages]}
            return ActionOutcome(
                "complete", "private", text=result["issue"], result=posted,
                after={**posted, "released_cycles": workflow.roster_announcement_release_state()},
            )
        if not messages or not workflow.roster_announcement_released(cycles):
            raise OSError("CWL roster announcement could not be verified")
        return ActionOutcome(
            "complete", "private", text=(
                f"CWL roster announcement posted in {channel.mention}."
                if result["message"] == "The roster announcement is live." else result["message"]),
            result={"channel_id": channel.id,
                    "message_ids": [message.id for message in messages]},
            after={"channel_id": channel.id,
                   "message_ids": [message.id for message in messages],
                   "released_cycles": cycles},
        )

    return PreparedCommandChange(
        ChangePreview(tuple(lines), recheck,
                      summary=ACTION_CWL_ANNOUNCEMENT_LABEL, details=details,
                      message_body=slice(None),
                      before={"released_cycles": prior_release}),
        run,
    )


async def run_roster_announcement(context: Any,
                                  values: Mapping[str, Any]) -> ActionOutcome:
    prepared = await prepare_roster_announcement(context, values)
    return await prepared.run() if isinstance(prepared, PreparedCommandChange) else prepared


def cwl_announcement_adapters() -> tuple[CommandAdapter, ...]:
    return (CommandAdapter(
        "/roster announcement", "confirm", run_roster_announcement,
        prepare=prepare_roster_announcement,
        action_class=ActionClass.CHANGE,
        tool_description="Carry out /roster announcement for an authorized requester to share CWL roster and transfer deadlines with the clan family.",
    ),)
