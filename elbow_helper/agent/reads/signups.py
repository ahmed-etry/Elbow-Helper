"""CWL signup and assigned-roster cohorts, chosen by league month."""
from datetime import datetime, timezone

from elbow_helper.configuration.clans import CLAN_CWL_ROLE_IDS
from elbow_helper.domain.cwl import league_month_from_signup
from elbow_helper.features.rosters.config import CWL_SIGNUP_ROSTER_ID
from elbow_helper.agent.safety.access import accessible_message_channel, hidden_matches, private_lookup_refusal

# Selectors that pick wars or dates; a roster cycle is one league month.
WAR_SELECTORS = ('after', 'before', 'war_ids', 'latest_completed', 'history_limit')
LEAGUE_MONTHS_ONLY = 'CWL signups and rosters are chosen by league month: use season or season_keys.'


def league_month(cycle):
    """Reopening a monthly roster changes opened_ts but keeps its original signup month."""
    if cycle.cycle_key.startswith('manual-'):
        return None
    if cycle.cycle_key.startswith('once:'):
        return league_month_from_signup(int(cycle.cycle_key.removeprefix('once:')))
    month = datetime.strptime(cycle.cycle_key, '%Y-%m').replace(tzinfo=timezone.utc)
    return league_month_from_signup(int(month.timestamp()))


def cycle_dates(roster, cycle):
    """The cycle's own key, open and close times, and whether it is the one taking signups now."""
    def utc(ts):
        return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts is not None else None
    return {'cycle_key': cycle.cycle_key if cycle else None,
            'opened_at': utc(cycle.opened_ts) if cycle else None,
            'closed_at': utc(cycle.closed_ts) if cycle else None,
            'taking_signups': bool(cycle and roster.status == 'open' and not roster.buttons_hidden
                                   and cycle.id == roster.active_cycle_id)}


async def league_cycles(context, roster_id):
    """The newest cycle opened for each league month, over every kept cycle of the roster."""
    chosen, before = {}, None
    while True:
        page = await context.roster_queries.cycles(context.guild.id, roster_id, before_id=before, limit=100)
        if page is None:
            return chosen
        for cycle in page.cycles:
            season = league_month(cycle)
            if season is None:
                continue
            if season not in chosen or (cycle.opened_ts, cycle.id) > (chosen[season].opened_ts, chosen[season].id):
                chosen[season] = cycle
        if page.next_before_id is None:
            return chosen
        before = page.next_before_id


async def cwl_rosters(context, arguments):
    unsupported = sorted(set(arguments).intersection(WAR_SELECTORS))
    if unsupported:
        return {'error': LEAGUE_MONTHS_ONLY, 'cause': 'invalid_arguments', 'unsupported_selectors': unsupported}
    seasons = list(dict.fromkeys([*arguments.get('season_keys', ()),
                                  *([arguments['season']] if arguments.get('season') else [])]))
    if context.roster_queries is None:
        return {'error': 'CWL rosters are not available.', 'cause': 'missing_setup'}
    pool = arguments['metric'] == 'signup_pool'
    candidates = await context.roster_queries.list_for_guild(context.guild.id)
    selected = [roster for roster in candidates if
        (roster.id == CWL_SIGNUP_ROSTER_ID if pool else roster.clan_code in CLAN_CWL_ROLE_IDS
         and roster.role_id == CLAN_CWL_ROLE_IDS[roster.clan_code])
        and (pool or not arguments.get('clan_codes') or roster.clan_code in arguments['clan_codes'])]
    rows, rosters, missing = [], [], []
    withheld = []
    for roster in selected:
        current = await context.roster_queries.snapshot(context.guild.id, roster.id)
        if current is None:
            missing.append({'roster_id': roster.id, 'cause': 'source_unavailable'})
            continue
        posts = []
        for post in current.posts:
            if await accessible_message_channel(context, post.channel_id) is not None:
                posts.append({'channel_id': post.channel_id, 'message_id': post.message_id})
                context.state.source_channels.add(post.channel_id)
        if not posts:
            withheld.extend(post.channel_id for post in current.posts)
            missing.append({'roster_id': roster.id, 'cause': 'source_unavailable'})
            continue
        snapshots = [current]
        if seasons:
            cycles, snapshots = await league_cycles(context, roster.id), []
            for season in seasons:
                cycle = cycles.get(season)
                if cycle is None:
                    missing.append({'roster_id': roster.id, 'season': season, 'cause': 'missing_history'})
                elif current.cycle is not None and current.cycle.id == cycle.id:
                    snapshots.append(current)
                else:
                    snapshots.append(await context.roster_queries.snapshot(
                        context.guild.id, roster.id, cycle_id=cycle.id))
        for snapshot in snapshots:
            cycle = snapshot.cycle
            cycle_id = cycle.id if cycle else None
            season = league_month(cycle) if cycle else None
            if cycle and season is None:
                missing.append({'roster_id': roster.id, 'cause': 'Manual roster. Its CWL month is unknown.'})
            rosters.append({'roster_id': roster.id, 'name': roster.name, 'clan_code': roster.clan_code,
                'cycle_id': cycle_id, 'season': season,
                **cycle_dates(roster, cycle),
                'accounts': len(snapshot.members), 'source_posts': posts})
            rows.extend({'roster_id': roster.id, 'cycle_id': cycle_id,
                'member_id': member.discord_user_id,
                'member_name': getattr(context.guild.get_member(member.discord_user_id), 'display_name', None),
                'player_tag': member.player_tag,
                'player_name': member.player_name, 'townHallLevel': member.townhall,
                'season': season, 'in_game_clan': member.clan_code,
                'clan_code': member.clan_code if pool else roster.clan_code,
                'signed_up_ts': member.signed_up_ts}
                for member in snapshot.members)
    private = hidden_matches(context, withheld)
    if not rosters and not any(item['cause'] == 'missing_history' for item in missing):
        if private:
            return private_lookup_refusal()
        return {'error': 'No matching CWL roster could be verified.', 'cause': 'source_unavailable',
                'missing_sources': missing}
    population = len(rows)
    rows = [row for row in rows if (
        not arguments.get('account_tags') or row['player_tag'] in arguments['account_tags']) and (
        not pool or not arguments.get('clan_codes') or row['clan_code'] in arguments['clan_codes'])]
    rows.sort(key=lambda row: (row['roster_id'], row['cycle_id'] or 0, row['player_tag'], row['member_id']))
    selected_count = len(rows)
    unobserved = sorted(set(arguments.get('account_tags', [])) - {row['player_tag'] for row in rows})
    return {'rows': rows[:arguments['top_n']] if arguments.get('top_n') else rows,
        'metric': arguments['metric'], 'rosters': rosters,
        'roster_population': population, 'selected_population': selected_count,
        'unobserved_accounts': unobserved,
        'missing_sources': missing, 'selection_complete': not missing, **private,
        'coverage': ('Everyone signs up together. Members choose accounts. The clan shown beside each account '
                     'is the one last seen on its Clash profile. Check the announced rosters for placements.'
                     if pool else
                     "clan_code is where the account was assigned to play CWL. in_game_clan is the clan "
                     "last seen on its Clash profile. See source_posts for the posted rosters.")}
