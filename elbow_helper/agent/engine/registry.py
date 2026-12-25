"""Collect the enabled read, output and change capabilities."""

from __future__ import annotations
from dataclasses import replace

from .adapters import FEATURES
from ..reads.tools import TOOLS as FAMILY_TOOLS
from ..discord_actions import UNDO_HANDLERS as DISCORD_UNDO_HANDLERS
from ..actions.undo import merge_undo_handlers, UndoHandler

from ..files.attachment_tools import attachment_tools
from ..actions.log_tools import action_log_tools
from ..commands.help_tool import command_tools
from ..research.catalogue import discord_tools
from ..research.members import member_tools
from ..discord_actions.roles import discord_role_tools
from ..discord_actions.direct_messages import direct_message_tools
from ..discord_actions.reactions import reaction_tools
from ..discord_actions.reply_targets import reply_target_tools
from ..discord_actions.gifs import gif_tools
from ..discord_actions.message_tools import discord_message_tools
from ..discord_actions.threads import discord_thread_tools
from ..discord_actions.message_controls import discord_message_control_tools
from ..discord_actions.nicknames import discord_nickname_tools
from ..discord_actions.channel_permissions import channel_permission_tools
from ..discord_actions.message_cleanup import cleanup_tools
from ..discord_actions.channels import channel_tools
from ..discord_actions.role_settings import role_settings_tools
from ..discord_actions.timeouts import timeout_tools
from ..discord_actions.polls import poll_tools
from ..discord_actions.scheduled_events import scheduled_event_tools
from ..discord_actions.forum_posts import forum_tools
from ..discord_actions.audit_log import audit_tools
from ..discord_actions.message_moves import message_move_tools
from ..conversation.history_tool import history_tools
from ..knowledge.tools import knowledge_tools
from ..research.tools import research_tools
from ..reports.tools import replace_report_tools
from ..files.chart_tools import chart_tools
from ..files.spreadsheet_tools import spreadsheet_tools
from ..research.threads import thread_tools
from ..conversation.instruction_tools import working_state_tools
from ..scheduled.tools import standing_tools
from elbow_helper.agent.reads.sql.tools import dataset_tools
from elbow_helper.agent.reads.clash import clash_tools
from elbow_helper.agent.reads.membership import membership_tools
from elbow_helper.agent.engine.models import RegisteredAgentTool
from ..actions.contracts import ActionClass
from elbow_helper.agent.engine.models import AgentCapabilityEffect
from .capability_contract import validate_contract_catalogue
from ..plan.results import result_handler
from .result_hints import capability_returns


def _group_for(owner, tool):
    name = tool.definition.name
    if name == 'read_discord_role_change_preview':
        return 'changes'
    if owner == 'standing_rules':
        return 'schedules'
    if owner == 'files' or tool.effect is AgentCapabilityEffect.ARTIFACT:
        return 'attachments'
    if owner in ('events', 'achievements'):
        return owner
    if owner == 'clan_transfers':
        return 'transfers'
    if name in ('read_agent_action_log', 'undo_agent_action'):
        return 'action_history'
    if 'settings' in name or 'config' in name:
        return 'settings'
    if tool.action_class in (ActionClass.CHANGE, ActionClass.IRREVERSIBLE):
        return 'changes'
    if owner == 'discord_research':
        return 'research_jobs'
    return 'records'


def build_agent_tool_groups() -> dict[str, tuple[RegisteredAgentTool, ...]]:
    """Group the registered read capabilities."""

    return {
        "families": FAMILY_TOOLS,
        "datasets": (*dataset_tools(), *clash_tools(), *membership_tools()),
        "commands": command_tools(),
        "discord_research": (
            *discord_tools(), *member_tools(), *thread_tools(), *research_tools(),
        ),
        "discord_actions": (
            *discord_message_tools(), *discord_thread_tools(), *discord_message_control_tools(),
            *discord_nickname_tools(), *discord_role_tools(), *direct_message_tools(),
            *reaction_tools(), *reply_target_tools(), *gif_tools(),
            *channel_permission_tools(),
            *cleanup_tools(),
            *channel_tools(),
            *role_settings_tools(),
            *timeout_tools(),
            *poll_tools(),
            *scheduled_event_tools(),
            *forum_tools(),
            *audit_tools(),
            *message_move_tools(),
        ),
        "files": attachment_tools(),
        "knowledge_history": (*history_tools(), *knowledge_tools(), *action_log_tools()),
        "planning_output": (*working_state_tools(), *spreadsheet_tools(), *chart_tools()),
        "standing_rules": standing_tools(build_agent_tools),
        **{name: feature.TOOLS for name, feature in FEATURES.items()},
    }


def build_agent_tools() -> dict[str, RegisteredAgentTool]:
    """Build the complete catalogue without exposing arbitrary capabilities."""

    originals = tuple(
        replace(tool, specialist_group=_group_for(owner, tool))
        for owner, group in build_agent_tool_groups().items()
        for tool in group
    )
    original_registry = {tool.definition.name: tool for tool in originals}
    if len(original_registry) != len(originals):
        raise ValueError("Duplicate agent capability")
    validate_contract_catalogue(original_registry)
    tools = replace_report_tools(originals)
    registry = {tool.definition.name: tool for tool in tools}
    if len(registry) != len(tools):
        raise ValueError("Duplicate agent capability")
    validate_contract_catalogue(registry)
    return {name: replace(
        tool, handler=result_handler(tool.handler), returns=capability_returns(tool),
        default_visible=name in {family.definition.name for family in FAMILY_TOOLS} or name in {
            'read_bot_command_help', 'find_discord_roles', 'read_discord_role_change_preview',
            'add_discord_roles', 'remove_discord_roles', 'post_discord_message', 'save_standing_rule'},
        action_class=(ActionClass.OUTPUT if tool.effect is AgentCapabilityEffect.ARTIFACT
                      else tool.action_class),
    )
            for name, tool in registry.items()}


def build_undo_handlers() -> dict[str, UndoHandler]:
    return merge_undo_handlers(
        DISCORD_UNDO_HANDLERS,
        *(feature.UNDO_HANDLERS for feature in FEATURES.values()),
    )


__all__ = ["build_agent_tool_groups", "build_agent_tools", "build_undo_handlers"]
