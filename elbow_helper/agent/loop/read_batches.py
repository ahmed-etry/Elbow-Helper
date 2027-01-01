"""Group independent lookups and merge their evidence in request order."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import json

from elbow_helper.agent.engine.models import AgentCapabilityEffect
from elbow_helper.agent.engine.tool_call import tool_state_snapshot
from elbow_helper.agent.reports.base import retain_report

MAX_PARALLEL_READS = 4


def call_groups(registry, calls, web_tool_name, is_action):
    """Only independent reads from the same model response may overlap."""
    pending = []
    for call in calls:
        try:
            arguments = json.loads(call.arguments)
        except (TypeError, ValueError):
            arguments = None
        tool = registry.get(call.name)
        if call.name == web_tool_name or (tool is not None and tool.effect is AgentCapabilityEffect.READ and not is_action(tool)
                and isinstance(arguments, dict) and arguments.get("delivery", "text") == "text"
                and tool.contract is not None
                and not arguments.keys() & tool.contract.retained_fields
                and not any(key.endswith(("cursor", "cohort_ref", "report_id")) for key in arguments)):
            # A name search marks ambiguous candidates before a later ID lookup
            # can treat one of those members as an unambiguous action target.
            if call.name in {"read_member_accounts", "read_member_cohort", "read_recruitment_pipeline",
                              "read_accessible_support_tickets"} and any(
                prior.name == "read_member_accounts" and ("name" in args or "account_names" in args)
                for prior, args in pending
            ):
                yield pending
                pending = []
            pending.append((call, arguments))
            if len(pending) == MAX_PARALLEL_READS:
                yield pending
                pending = []
            continue
        if pending:
            yield pending
            pending = []
        yield [(call, arguments)]
    if pending:
        yield pending


def read_context(context):
    # A handler can roll back its entire state on timeout. Keep that rollback local.
    state = replace(context.state, **tool_state_snapshot(context))
    state.scope_audit = deepcopy(state.scope_audit)
    return replace(context, state=state, disclosure_thread_members={})


def merge_reads(state, reads):
    """Keep evidence in call order, applying the conversation's report budget once."""
    previous = state.reports.copy()
    audit = state.scope_audit
    baseline = deepcopy(audit)
    for read in reads:
        state.source_channels.update(read.source_channels)
        for key in read.media_sources:
            if key not in state.media_sources:
                state.media_sources.append(key)
        state.source_access.update(read.source_access)
        state.required_access.update(read.required_access)
        state.help_requester_access.update(read.help_requester_access)
        state.knowledge_sources.update(read.knowledge_sources)
        # An untouched copy must not restore a decision another lookup just cleared.
        checked = read.scope_audit
        for key in baseline.excluded.keys() - checked.excluded.keys():
            audit.excluded.pop(key, None)
        audit.excluded.update(checked.excluded.items() - baseline.excluded.items())
        audit.private_candidates.difference_update(baseline.private_candidates - checked.private_candidates)
        audit.private_candidates.update(checked.private_candidates - baseline.private_candidates)
        state.feedback_lookup_problem |= read.feedback_lookup_problem
        state.history_cursors.update(read.history_cursors)
        state.resolved_members.update(read.resolved_members)
        state.candidate_member_ids.update(read.candidate_member_ids)
        state.lookup_results.append(read.lookup_results[-1])
        for key, report in read.reports.items():
            if previous.get(key) is not report:
                retain_report(state.reports, report)
                state.report_sources[key] = read.report_sources[key]
                state.report_access_requirements[key] = read.report_access_requirements[key]
    for mapping in (state.report_sources, state.report_access_requirements):
        for key in mapping.keys() - state.reports.keys():
            del mapping[key]
