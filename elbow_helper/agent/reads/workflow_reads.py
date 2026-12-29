"""Scoped recruitment, hibernation and promotion workflow reads."""
from dataclasses import asdict
import asyncio
from datetime import datetime, timezone

import discord

from elbow_helper.features.recruitment.helpers import is_application_ticket
from elbow_helper.features.examination.queries import CASE_TYPES
from elbow_helper.agent.reads.snapshots import family_tool, IDS
from elbow_helper.agent.reads.identity_reads import member_fields
from elbow_helper.agent.reads.projections import PERFORMANCE, performance_projection
from elbow_helper.agent.reads.workflow_events import workflow_events, event_order, group_pipeline
from elbow_helper.agent.safety.access import (
    ACCESS_RECRUITMENT, ACCESS_PROMOTION, accessible_message_channel, can_access_message_channel,
    hidden_matches, has_lookup_access, message_channel_unavailable, require_evidence_access,
)
from elbow_helper.agent.features.hibernation.reads import read_active_hibernation
from elbow_helper.agent.features.examination.promotion_route import read_promotion_review
from elbow_helper.agent.features.member_lifecycle.reads import read_member_lifecycle
from elbow_helper.agent.reads.ranked import read_ranked
from elbow_helper.agent.research.history import read_discord_channel_history


async def stored_ranked(context, starts, before):
    """Each account's stored ranked battles and log coverage from its earliest hibernation start."""
    after = datetime.fromtimestamp(min(starts.values()), timezone.utc)
    if after >= before:
        return {}
    result = await read_ranked(context, {'account_tags': sorted(starts), 'after': after.isoformat(),
                                       'before': before.isoformat()},
                               selection_maximum=10_000, starts=starts)
    return {row['player_tag']: row for row in result.get('rows', [])}


async def complete_snapshot(context, reader, arguments, field, output_field=None):
    before = set(context.state.reports)
    result = await reader(context, arguments)
    if 'error' in result:
        return result
    report = context.state.reports.get(result.get('report_id'))
    rows = [asdict(row) for row in getattr(report.snapshot, field)] if report else result.get(output_field or field, [])
    if report is None and result.get('next_offset') is not None:
        return {'error': 'The complete workflow report could not be retained.', 'cause': 'capacity'}
    if report and report.report_id not in before:
        context.state.reports.pop(report.report_id)
        context.state.report_sources.pop(report.report_id, None)
        context.state.report_access_requirements.pop(report.report_id, None)
    summary = {key: value for key, value in result.items() if key not in {
        'report_id','kind','rows','members','records','trials','cases','tickets','next_offset','offset'}}
    return {**summary, 'rows': rows}


async def recruitment(context, arguments):
    if arguments.get('stage') == 'requester_tickets':
        return await requester_tickets(context, arguments)
    if not has_lookup_access(context, {ACCESS_RECRUITMENT}):
        return {'error': 'This needs recruitment access.', 'cause': 'access_denied',
                'required_access': [ACCESS_RECRUITMENT]}
    context.state.required_access.add(ACCESS_RECRUITMENT)
    stage = arguments.get('stage', 'pipeline')
    if stage in ('acceptance_history', 'ticket_log'):
        from elbow_helper.agent.reads.recruitment_history import recruitment_history
        return await recruitment_history(context, arguments)
    ticket = arguments.get('ticket_channel_id')
    left_out = []
    if stage == 'pipeline':
        gathered, missing, private = [], [], {}
        for part in ('tickets', 'active_trials', 'trial_followups', 'ticket_reminders', 'lifecycle'):
            selected = {key: value for key, value in arguments.items()
                        if key not in ('include_accounts', 'performance', 'after', 'before')}
            source = await recruitment(context, {**selected, 'stage': part})
            if 'error' in source:
                missing.append({'stage': part, 'cause': source.get('cause', 'source_unavailable')})
            else:
                if source.get('available_privately'):
                    private = {'available_privately': True}
                gathered.extend(dict(event, evidence_kind=part) for row in source['rows']
                                for event in row.get('events', workflow_events(row)))
        result = {'rows': gathered, 'missing_sources': missing, **private,
            'coverage_note': 'Accessible current workflow evidence joined by ticket and member IDs; historical decisions require their own evidence.'}
    elif stage == 'active_trials':
        result = await active_trial_rows(context, ticket)
    elif stage == 'lifecycle':
        result = await complete_snapshot(context, read_member_lifecycle, {}, 'rows', 'members')
    elif stage in ('trial_followups','ticket_reminders'):
        result, left_out = await ticket_records(context, stage)
        if 'error' not in result:
            for row in result['rows']:
                row['workflow_status'] = ('trial_ended_followup_recorded' if row.get('trial_ended_at') is not None
                    else 'trial_end_pending') if stage == 'trial_followups' else 'applicant_response_reminder'
                row.update(acceptance_decision=None, finalized=None)
                if stage=='trial_followups':
                    row['followup_delivery_status'] = 'unverified; check ticket evidence'
    elif stage == 'ticket_evidence':
        if not ticket:
            return {'error': 'Which recruitment ticket should I read?', 'cause': 'invalid_arguments',
                    'missing_fields': ['ticket_channel_id']}
        channel = await accessible_message_channel(context, ticket)
        if channel is None:
            return message_channel_unavailable(context, ticket)
        if not is_application_ticket(context.bot, channel):
            return {'error': 'That channel is not a recruitment application.', 'cause': 'invalid_arguments'}
        result = await read_discord_channel_history(context, {'channel_id':ticket,
            **{key: arguments[key] for key in ('after', 'before') if arguments.get(key)},
            **({'cursor':arguments['source_cursor']} if arguments.get('source_cursor') else {}), 'limit':100},
            complete_content=True)
        if 'error' not in result:
            messages = result.pop('messages', [])
            result = {**result, 'rows':[dict(row,ticket_channel_id=ticket) for row in messages],
                      **await ticket_applicant(context, channel),
                      'source_next_cursor':result.get('coverage',{}).get('next_cursor'),
                      'coverage_note':'Ticket statements need interpretation; no decision is inferred from a reminder.'}
    else:
        rows = []
        for channel in sorted(getattr(context.guild, 'channels', ()), key=lambda channel:channel.id):
            if (is_application_ticket(context.bot, channel)
                    and (not ticket or channel.id == ticket)):
                if await accessible_message_channel(context,channel.id) is None:
                    left_out.append({'ticket_channel_id':channel.id})
                    continue
                rows.append({'ticket_channel_id':channel.id,'name':channel.name,
                             **(await ticket_applicant(context, channel) if ticket else {}),
                             'acceptance_decision':None,'finalized':None})
                context.state.source_channels.add(channel.id)
        result = {'rows':rows, 'coverage_note':'Accessible recruitment tickets; opening a ticket is not acceptance.'}
    if 'error' in result:
        return result
    if stage not in ('pipeline', 'ticket_evidence') and (arguments.get('after') or arguments.get('before')):
        result['rows'] = [dict(row, events=workflow_events(row)) for row in result['rows']]
    if stage != 'ticket_evidence' and (arguments.get('after') or arguments.get('before')):
        try:
            after = datetime.fromisoformat(arguments['after']) if arguments.get('after') else None
            before = datetime.fromisoformat(arguments['before']) if arguments.get('before') else context.source_message.created_at
            if after is None or after.utcoffset() is None or before.utcoffset() is None or after >= before:
                raise ValueError('Invalid workflow period')
        except (ValueError, TypeError):
            return {'error': 'Choose a timezone-aware start before the workflow window ends.', 'cause': 'invalid_arguments'}
        left_out = [row for row in left_out if any(event['event_ts'] is None
            or after.timestamp() <= event['event_ts'] < before.timestamp() for event in workflow_events(row))]
        selected_rows = []
        for row in result['rows']:
            events = row.get('events', [row])
            in_period = sorted([event for event in events if event['event_ts'] is not None
                and after.timestamp() <= event['event_ts'] < before.timestamp()], key=event_order)
            undated = [event for event in events if event['event_ts'] is None]
            if in_period or undated:
                if stage == 'pipeline':
                    selected_rows.extend(in_period + undated)
                else:
                    selected_rows.append(dict(row, period_status='matched' if in_period else 'unknown_date',
                        events=sorted(in_period + undated, key=event_order),
                        period_evidence=in_period, undated_evidence=undated))
        result.update(rows=selected_rows, resolved_period={'after': after.isoformat(), 'before': before.isoformat()},
            period_selection_complete=not any(row.get('undated_evidence') or (
                stage == 'pipeline' and row['event_ts'] is None) for row in selected_rows),
            period_meaning='Recorded workflow events, not a reconstruction of all historical applicants or decisions.')
    if stage == 'pipeline':
        result['rows'] = group_pipeline(result['rows'], dated='resolved_period' in result)
    if (stage == 'ticket_evidence' and arguments.get('member_ids') and result.get('applicant_member_id')
            and result['applicant_member_id'] not in arguments['member_ids']):
        return {'rows': [], 'stage': stage, 'member_selection_complete': True}
    result['rows'] = [row for row in result['rows'] if (
        not ticket or row.get('ticket_channel_id') == ticket) and (
        not arguments.get('member_ids') or row.get('applicant_member_id',row.get('member_id')) is None
        or row.get('applicant_member_id', row.get('member_id')) in arguments['member_ids'])]
    result.update(hidden_matches(context, (row['ticket_channel_id'] for row in left_out if (
        not ticket or row['ticket_channel_id'] == ticket) and (
        not arguments.get('member_ids') or row.get('applicant_member_id') in arguments['member_ids']))))
    subjects = [result] if stage == 'ticket_evidence' else result['rows']
    result['unresolved_member_selection_rows'] = sum(
        row.get('applicant_member_id',row.get('member_id')) is None for row in subjects) if arguments.get('member_ids') else 0
    result['member_selection_complete'] = not result['unresolved_member_selection_rows']
    if arguments.get('include_accounts'):
        from elbow_helper.agent.reads.identity_reads import member_accounts
        ids = sorted({row.get('member_id') or row.get('applicant_member_id') for row in subjects
                      if row.get('member_id') or row.get('applicant_member_id')})
        accounts = await member_accounts(context,{'member_ids':ids}) if ids else {'rows':[]}
        result['members'] = accounts.get('members', [])
        for row in subjects:
            identifier = row.get('member_id') or row.get('applicant_member_id')
            row['accounts'] = [account for account in accounts.get('rows',[]) if identifier and account.get('member_id')==identifier]
        result['account_coverage'] = accounts.get('error') or accounts.get('coverage') or 'No resolved applicant IDs.'
    performance = arguments.get('performance')
    if performance:
        result['performance_coverage'] = await performance_projection(context, subjects, performance)
    return {**result, 'stage':stage,
            'history_complete':False,
            'workflow_meaning':'A follow-up only tells you the trial ended. Check separately whether the applicant stayed, left or was finalized.'}


async def ticket_applicant(context, channel, owners=None):
    """Resolve a readable ticket from its registration or its original bot opener."""
    if owners is None:
        owners = await registered_applicants(context, (channel.id,))
    if owners.get(channel.id):
        return {'applicant_member_id': owners[channel.id], 'ownership_basis': 'registered_applicant_id'}
    try:
        first = [msg async for msg in channel.history(limit=1, oldest_first=True)]
    except (discord.HTTPException, OSError):
        first = []
    if first and getattr(first[0].author, 'bot', False) and len(getattr(first[0], 'mentions', ())) == 1:
        return {'applicant_member_id': first[0].mentions[0].id, 'ownership_basis': 'bot_opener_member_mention',
                'source': first[0].jump_url}
    return {'applicant_member_id': None, 'ownership_basis': 'unknown'}


async def registered_applicants(context, channel_ids):
    owners = {}
    workflow = context.bot.get_cog('SupportActions')
    if workflow is not None:
        for channel_id in channel_ids:
            info = workflow.support_ticket_registration(channel_id)
            if info and info.get('source') == 'recruitment' and type(info.get('owner')) is int:
                owners[channel_id] = info['owner']
    if context.recruitment_queries is not None and channel_ids:
        try:
            snapshot = await asyncio.to_thread(context.recruitment_queries.active_trial_snapshot,
                                               ticket_channel_ids=channel_ids)
            for row in snapshot.trials:
                owners.setdefault(row.ticket_channel_id, row.applicant_member_id)
        except (ValueError, OSError):
            pass  # The opener can still establish ownership independently.
    return owners


async def requester_tickets(context, arguments):
    """Find only the requester's own readable tickets by authoritative identity.

    A channel name, a read grant or a participant mention in member prose is
    never ownership evidence. The original bot opener is a structured source.
    """
    if arguments.get('member_ids') not in (None, [context.member.id]):
        return {'error': "This lookup only covers the asker's own applications.", 'cause': 'invalid_arguments'}
    unsupported = [key for key in ('performance', 'after', 'before', 'source_cursor') if arguments.get(key)]
    if unsupported:
        return {'error': 'Requester tickets do not support performance, dates or source_cursor.',
                'cause': 'invalid_arguments', 'invalid_fields': unsupported}
    candidates, private_available = [], False
    for channel in sorted(context.guild.text_channels, key=lambda item: item.id):
        if (not is_application_ticket(context.bot, channel)
                or arguments.get('ticket_channel_id') not in (None, channel.id)):
            continue
        permissions = channel.permissions_for(context.member)
        bot_permissions = channel.permissions_for(context.guild.me)
        if not (permissions.view_channel and permissions.read_message_history
                and bot_permissions.view_channel and bot_permissions.read_message_history):
            continue
        if await accessible_message_channel(context, channel.id) is not None:
            candidates.append(channel)
        elif str(channel.id) in context.state.scope_audit.private_candidates:
            private_available = True
    owners = await registered_applicants(context, tuple(channel.id for channel in candidates))
    rows, missing = [], []
    for channel in candidates:
        applicant = await ticket_applicant(context, channel, owners)
        owner = applicant['applicant_member_id']
        if owner is None:
            missing.append({'ticket_channel_id': channel.id, 'cause': 'ownership_unknown'})
            continue
        if owner != context.member.id:
            continue
        context.state.source_channels.add(channel.id)
        rows.append({'ticket_channel_id': channel.id, 'name': channel.name,
                     'source': f'https://discord.com/channels/{context.guild.id}/{channel.id}', **applicant,
                     'acceptance_decision': None, 'finalized': None})
    members = []
    if arguments.get('include_accounts') and rows:
        from elbow_helper.agent.reads.identity_reads import member_accounts
        accounts = await member_accounts(context, {'member_ids': [context.member.id]})
        members = accounts.get('members', [])
        for row in rows:
            row['accounts'] = accounts.get('rows', [])
    # Unmatched tickets remain unknown; no other applicant's data is returned.
    return {'rows': rows, 'members': members, 'stage': 'requester_tickets', 'requester_id': context.member.id,
            'ownership_complete': not missing, 'unresolved_ticket_count': len(missing),
            'available_privately': private_available,
            'coverage': 'Current readable recruitment tickets owned by the requester; deleted and archived tickets are not reconstructed.'}


async def ticket_records(context, stage):
    """Trial-end or reply reminders from live state: those this asker can open here, then the ones left out."""
    await require_evidence_access(context)
    if context.recruitment_queries is None:
        return {'error': 'Recruitment trial status is not available.', 'cause': 'missing_setup'}, []
    read = (context.recruitment_queries.trial_followups if stage == 'trial_followups'
            else context.recruitment_queries.ticket_reminders)
    try:
        records = read()
    except ValueError:
        return {'error': 'Recruitment workflow records are unavailable right now.'}, []
    recorded = {row.ticket_channel_id for row in records}
    visible = set()
    for channel in (*context.guild.channels, *context.guild.threads):
        if await can_access_message_channel(context, channel, relevant=channel.id in recorded):
            visible.add(channel.id)
    left_out = [asdict(row) for row in records if row.ticket_channel_id not in visible]
    rows = [asdict(row) for row in records if row.ticket_channel_id in visible]
    context.state.source_channels.update(row['ticket_channel_id'] for row in rows)
    await require_evidence_access(context)
    return {'rows': rows}, left_out


async def active_trial_rows(context, ticket=None):
    """Department-authorized status records survive deleted tickets and departures.

    This reads the recruitment store, not private ticket messages. Ticket content
    continues to require channel access in the ticket_evidence stage.
    """
    if not has_lookup_access(context, {ACCESS_RECRUITMENT}):
        return {'error': 'This needs recruitment access.', 'cause': 'access_denied',
                'required_access': [ACCESS_RECRUITMENT]}
    context.state.required_access.add(ACCESS_RECRUITMENT)
    if context.recruitment_queries is None:
        return {'error': 'Recruitment trial status is not available.', 'cause': 'missing_setup'}
    registrations = context.recruitment_queries.active_trial_registrations()
    snapshot = context.recruitment_queries.active_trial_snapshot(ticket_channel_ids=tuple(
        row.ticket_channel_id for row in registrations if ticket is None or row.ticket_channel_id == ticket))
    return {**{key: value for key, value in asdict(snapshot).items() if key != 'trials'},
            'rows': [asdict(row) for row in snapshot.trials],
            'coverage': 'All registered trial status records; ticket content is separately authorized.'}


# Without a war start, this end-time gap proves battle day began after hibernation started.
UNKNOWN_WAR_START_CERTAINTY_SECONDS = 48 * 3600


def ranked_gap_summary(gaps):
    """How many ranked log gaps since the start, the hours they cover and the longest; None when unknown."""
    if gaps is None:
        return {'ranked_log_gaps_since_start': None, 'ranked_log_gap_hours_since_start': None,
                'longest_ranked_log_gap_since_start': None}
    spans = sorted(((datetime.fromisoformat(gap['after']), datetime.fromisoformat(gap['before']), gap)
                    for gap in gaps), key=lambda span: span[:2])
    covered, reached = 0.0, None
    for after, before, _ in spans:
        # Gaps of different causes can overlap; their time counts once.
        start = after if reached is None else max(after, reached)
        if before > start:
            covered += (before - start).total_seconds()
        reached = before if reached is None else max(reached, before)
    longest = max(spans, key=lambda span: span[1] - span[0], default=None)
    return {'ranked_log_gaps_since_start': len(gaps),
            'ranked_log_gap_hours_since_start': round(covered / 3600, 1),
            'longest_ranked_log_gap_since_start': longest[2] if longest else None}


async def hibernation(context, arguments):
    result = await complete_snapshot(context, read_active_hibernation, {'limit':500}, 'records')
    if 'error' in result:
        return result
    rows = [dict(row, **member_fields(context.guild.get_member(row['member_id']),row['member_id']))
            for row in result['rows'] if not arguments.get('member_ids') or row['member_id'] in arguments['member_ids']]
    if arguments.get('include_activity'):
        identifiers = [row['member_id'] for row in rows]
        links = await asyncio.to_thread(context.account_links.get_links_for_members, identifiers) if context.account_links else {}
        starts = {link['player_tag']:row['started_ts'] for row in rows if row['started_ts'] is not None
                  for link in links.get(row['member_id'], [])}
        logs = {}
        kinds = arguments.get('activity_kinds', ['ranked', 'regular_war', 'cwl'])
        war_rows = None
        if starts and set(kinds).intersection(('regular_war', 'cwl')):
            from elbow_helper.agent.reads.wars import selected_wars
            period = {'after': datetime.fromtimestamp(min(starts.values()), timezone.utc).isoformat(),
                      'before': context.source_message.created_at.isoformat()}
            wars = await selected_wars(context, period, 'both')
            if 'error' not in wars:
                war_rows = wars['rows']
        if starts and 'ranked' in kinds:
            logs = await stored_ranked(context, starts, context.source_message.created_at)
        for row in rows:
            accounts = []
            for link in links.get(row['member_id'], []):
                tag = link['player_tag']
                item = logs.get(tag)
                status = item['watch_status'] if item else 'unavailable'
                since = (item['activity_since'] if item and row['started_ts'] is not None else {
                    'observed_ranked_attacks_since_start': None,
                    'latest_observed_ranked_attack_at': None,
                    'ranked_log_gaps_since_start': None})
                accounts.append({'player_tag':tag,'profile_status':status, **since,
                                 **ranked_gap_summary(since['ranked_log_gaps_since_start'])})
                account = accounts[-1]
                for kind, war_type in [('regular_war', 'REG'), ('cwl', 'CWL')]:
                    if kind not in kinds:
                        continue
                    evidence = [war for war in war_rows or [] if war.get('war_type') == war_type
                        and war['player_tag'] == tag and row['started_ts'] is not None
                        and war['end_ts'] > row['started_ts']]
                    within = [war for war in evidence if (
                        war['start_ts'] >= row['started_ts'] if war.get('start_ts') is not None
                        else war['end_ts'] >= row['started_ts'] + UNKNOWN_WAR_START_CERTAINTY_SECONDS)]
                    overlapping = [war for war in evidence if war not in within]
                    post_start_attacks = (
                        sum(war['attacks_used'] for war in within)
                        if war_rows is not None and row['started_ts'] is not None
                        and all(war['final_capture'] for war in within) else None)
                    account['observed_' + kind + '_attacks_in_post_start_wars'] = post_start_attacks
                    account['observed_' + kind + '_attacks_since_start'] = (
                        post_start_attacks if not overlapping else None)
                    account[kind + '_overlapping_war_participation'] = [
                        {'war_id': war['war_id'], 'war_start_ts': war.get('start_ts'),
                         'war_end_ts': war['end_ts'], 'observed_attacks': war['attacks_used'],
                         'attacks_since_start': None, 'final_capture': war['final_capture']}
                        for war in overlapping]
                    latest = max((war['end_ts'] for war in evidence if war['attacks_used']), default=None)
                    end_field = ('latest_observed_regular_war_end_at' if war_type == 'REG'
                                 else 'latest_observed_cwl_war_end_at')
                    account[end_field] = (
                        datetime.fromtimestamp(latest, timezone.utc).isoformat() if latest is not None else None)
            row.update(accounts=accounts, activity_coverage='Ranked activity uses recorded battle logs; a gap in log reading or an absence does not establish inactivity. Each gap: read_ranked_activity with detail.',
                       war_activity_coverage='Recorded wars have no individual attack timestamps. Counts use wars whose battle day started at or after hibernation, or with no start time that ended over 48 hours after it; other overlapping wars retain unknown attack timing. Latest war-end dates are not attack dates.',
                       ownership_basis='current account links; earlier owners unknown')
    sort_field = 'started_at' if arguments.get('sort') == 'longest_hibernating' else 'joined_at'
    rows.sort(key=lambda row:(row.get(sort_field) is None,row.get(sort_field) or '',row['member_id']))
    return {**result,'rows':rows,'coverage_note':'Active workflow records, not role holders. Missing start times and activity remain unknown.'}


async def promotion(context, arguments):
    if not has_lookup_access(context, {ACCESS_PROMOTION}):
        return {'error': 'This needs promotion access.', 'cause': 'access_denied',
                'required_access': [ACCESS_PROMOTION]}
    context.state.required_access.add(ACCESS_PROMOTION)
    if context.examination_queries is None:
        return {'error': 'Promotion cases are not available.', 'cause': 'missing_setup'}
    snapshot = context.examination_queries.case_snapshot(ticket_channel_ids=tuple(
        row.ticket_channel_id for row in context.examination_queries.case_registrations()
        if not arguments.get('ticket_channel_id') or row.ticket_channel_id == arguments['ticket_channel_id']))
    result = {**{key: value for key, value in asdict(snapshot).items() if key != 'cases'},
              'rows': [asdict(row) for row in snapshot.cases]}
    if 'error' in result:
        return result
    result['rows'] = sorted([row for row in result['rows'] if (
        not arguments.get('member_ids') or row['applicant_member_id'] in arguments['member_ids']) and (
        not arguments.get('case_type') or row['case_type']==arguments['case_type'])],
        key=lambda row:(row['workflow_status'],row['ticket_channel_id']))
    if arguments.get('include_review'):
        for row in result['rows']:
            review = (await read_promotion_review(context, {'ticket_channel_id': row['ticket_channel_id'], 'view': 'details'})
                      if callable(getattr(context.bot, 'get_cog', None)) else {'cause': 'missing_setup'})
            row['review'] = review if 'error' not in review and 'text' in review else None
            row['review_status'] = 'available' if row['review'] else 'unavailable'
    if arguments.get('performance'):
        result['performance_coverage'] = await performance_projection(context, result['rows'], arguments['performance'])
    return {**result,'workflow_meaning':'Intake, examiner routing and recorded response are distinct; routing does not establish a promotion decision.'}


TICKET = {'type':'integer','minimum':1}
# The stage refusals of recruitment and recruitment_history, checked before any read runs.
WINDOWED = [None, 'pipeline', 'tickets', 'active_trials', 'trial_followups', 'ticket_reminders', 'lifecycle']
WORKFLOW_PERIOD = 'Choose a timezone-aware start before the workflow window ends.'
RECRUITMENT_RULES = (
    {'when': {'stage': ['ticket_evidence']}, 'needs_all': ['ticket_channel_id'],
     'error': 'Which recruitment ticket should I read?'},
    {'when': {'stage': ['acceptance_history', 'ticket_log']}, 'needs_all': ['after'],
     'error': 'Choose a dated recruitment history window.'},
    {'when': {'stage': WINDOWED}, 'with': ['before'], 'needs': ['after'], 'error': WORKFLOW_PERIOD},
    {'when': {'stage': WINDOWED}, 'aware': ['after', 'before'], 'error': WORKFLOW_PERIOD})
TOOLS = (
 family_tool('read_recruitment_pipeline','Read recruitment tickets, active trials, follow-ups and lifecycle evidence.',
    {'stage':{'type':'string','enum':['pipeline','tickets','requester_tickets','active_trials','trial_followups','ticket_reminders','lifecycle','ticket_evidence','acceptance_history','ticket_log']},
     'ticket_channel_id':TICKET,'member_ids':IDS,'after':{'type':'string','format':'date-time'},
     'include_accounts':{'type':'boolean'},'performance':PERFORMANCE,
     'include_profile':{'type':'boolean','description':
         'With include_accounts: trial or member status, join date, home clans, clan role.'},
     'include_standing':{'type':'boolean','description':
         'With include_accounts: leagues, trophies, donations, career war stars.'},
     'before':{'type':'string','format':'date-time'},'source_cursor':{'type':'string','maxLength':200}}, recruitment,
     rules=RECRUITMENT_RULES,
     usage_note='requester_tickets: own readable tickets. Other stages require recruitment access. '
                'For a ticket_channel_id, tickets identifies the applicant, ticket_evidence also reads messages. '
                'include_accounts adds linked accounts. Use applicant_member_id or player_tag for further reads.',
     whole=True),
 family_tool('read_hibernation','Read active hibernation, Discord join dates and observed activity since its start.',
    {'member_ids':IDS,'include_activity':{'type':'boolean'},
     'activity_kinds': {'type': 'array', 'minItems': 1, 'uniqueItems': True,
                       'items': {'type': 'string', 'enum': ['ranked', 'regular_war', 'cwl']}},
     'sort': {'type': 'string', 'enum': ['oldest_server_join', 'longest_hibernating']}}, hibernation,
    whole=True),
 family_tool('read_promotion_cases','Read scoped promotion intake, examiner routing and recorded responses.',
    {'ticket_channel_id':TICKET,'member_ids':IDS,'case_type':{'type':'string','enum':sorted(CASE_TYPES)},
     'include_review': {'type': 'boolean'}, 'performance': PERFORMANCE}, promotion, whole=True),
)
