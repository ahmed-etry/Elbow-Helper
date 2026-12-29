"""One collected CWL selection and scoring adapter, called on a worker thread."""

from dataclasses import asdict
from datetime import datetime
import re
import sqlite3

from elbow_helper.configuration.clans import CLANS, CLAN_ORDER
from elbow_helper.domain.cwl import (
    SEASON_KEY, CwlScoringIncomplete, CwlScoringSettingsMissing, CwlWarSelectionError,
)
from elbow_helper.domain.war_participation import aggregate_participation
from .config import CWL_CLAN_CODES
from .results_summary import cwl_analysis


PERIOD_SETTINGS = ('season', 'season_keys', 'war_ids', 'latest_completed', 'history_limit', 'after', 'before')
# What a scoring read can meet that is not a bug; anything else is raised and logged as one.
SCORING_FAILURES = (CwlScoringSettingsMissing, CwlScoringIncomplete, OSError, sqlite3.Error)


def scoring_failure(error):
    """The result for one of SCORING_FAILURES, by where it started."""
    if isinstance(error, CwlScoringSettingsMissing):
        return {'error': str(error), 'cause': 'missing_setup',
                **({'details': list(error.details)} if error.details else {})}
    if isinstance(error, CwlScoringIncomplete):
        return {'error': 'Stored lineups or attacks of these wars are incomplete, so they cannot be scored.',
                'cause': 'incomplete_wars'}
    return {'error': 'Stored CWL wars could not be read.', 'cause': 'source_unavailable'}


def cwl_clan_error(codes):
    unknown = [code for code in codes if code not in CWL_CLAN_CODES]
    if unknown:
        return {'error': 'Not CWL clans: ' + ', '.join(unknown) + '.', 'cause': 'invalid_arguments',
                'invalid_fields': ['clan_codes']}


class CwlResults:
    """Select first, call the feature scorers, then filter and summarize before paging."""

    def __init__(self, queries):
        self.queries = queries

    def snapshot(self, metric, **selection):
        method = {'performance': 'performance', 'ass': 'ass_wars', 'bonus': 'bonus_wars'}[metric]
        return getattr(self.queries, method)(**selection)

    @staticmethod
    def refusal(arguments):
        metric, clan = arguments.get('metric', 'performance'), arguments.get('clan_codes', [])
        if metric in ('ass', 'bonus') or metric in ('performance', 'mega_ass') and len(clan) == 1:
            refused = cwl_clan_error(clan)
            if refused:
                return refused
        if metric in ('ass', 'bonus'):
            if not clan:
                return {'error': 'Which clan should I score?', 'cause': 'invalid_arguments',
                        'invalid_fields': ['clan_codes']}
            return CwlResults.validate_selection(arguments)

    @staticmethod
    def validate_selection(arguments):
        try:
            after, before = [datetime.fromisoformat(arguments[key]) if arguments.get(key) else None
                             for key in ('after', 'before')]
            if any(value is not None and value.utcoffset() is None for value in (after, before)):
                raise ValueError('Choose timezone-aware dates.')
            if (after is None) != (before is None) or after is not None and before <= after:
                raise ValueError('Choose a complete date window with its end after its start.')
            if sum(bool(arguments.get(key)) for key in PERIOD_SETTINGS
                   if key not in ('after', 'before')) + (after is not None) - bool(
                       arguments.get('season') and arguments.get('latest_completed')) > 1:
                raise ValueError('Choose one season selection, war selection or date window.')
            for season in arguments.get('season_keys', []) or ([arguments['season']] if arguments.get('season') else []):
                if not isinstance(season, str) or re.fullmatch(SEASON_KEY, season) is None:
                    raise ValueError('Choose a season in YYYY-MM form, or a CWL season key a read returned.')
        except ValueError as error:
            return {'error': str(error), 'cause': 'invalid_arguments'}

    def selection(self, arguments):
        """Ended league wars, preserving the existing season, subset and date-window units."""
        refused = self.validate_selection(arguments)
        if refused:
            return refused
        try:
            after, before = [datetime.fromisoformat(arguments[key]) if arguments.get(key) else None
                             for key in ('after', 'before')]
            if not any(arguments.get(key) for key in PERIOD_SETTINGS):
                return {'error': 'Which season, wars or date window do you want?', 'cause': 'invalid_arguments',
                        'missing_fields': [key for key in PERIOD_SETTINGS if key != 'before']}
            return self.queries.participation(
                clan_codes=arguments.get('clan_codes', list(CLANS)), war_type='CWL',
                after_ts=int(after.timestamp()) if after else None,
                before_ts=int(before.timestamp()) if before else None,
                season=arguments.get('season'), war_ids=arguments.get('war_ids', ()),
                **{key: arguments[key] for key in ('season_keys', 'history_limit', 'latest_completed')
                   if arguments.get(key)},
                **({'player_tags': arguments['account_tags']} if arguments.get('account_tags')
                   and arguments.get('latest_completed') else {}))
        except ValueError as error:
            return {'error': str(error), 'cause': 'invalid_arguments'}
        except (OSError, sqlite3.Error):
            return {'error': 'Stored war evidence is unavailable.', 'cause': 'source_unavailable'}

    def read(self, arguments):
        metric = arguments.get('metric', 'performance')
        clan = arguments.get('clan_codes', [])
        refused = self.refusal(arguments)
        if refused:
            return refused
        if metric in ('ass', 'bonus') and len(clan) > 1:
            # Options every clan would refuse alike are one mistake to correct, not a gap per clan.
            rows, summaries, gaps, population = [], [], [], 0
            for code in clan:
                part = self.read({**{key: value for key, value in arguments.items()
                    if key != 'top_n'}, 'clan_codes': [code]})
                if 'error' in part:
                    gaps.append({'clan_code': code, 'cause': part.get('cause'), 'error': part['error']})
                    continue
                rows.extend(dict(row, clan_code=code) for row in part['rows'])
                population += part.get('ranked_population', len(part['rows']))
                summaries.append({'clan_code': code, **{key: value for key, value in part.items()
                    if key not in ('rows', 'unobserved_accounts', 'selected_group_metrics',
                                   'score_comparisons', 'analysis_scope')}})
            if gaps and not summaries and all(gap['cause'] == 'invalid_arguments' for gap in gaps):
                return {'error': gaps[0]['error'], 'cause': 'invalid_arguments'}
            selected_rows = rows[:arguments['top_n']] if arguments.get('top_n') else rows
            for summary in summaries:
                summary['top_rows'] = [row for row in selected_rows
                    if row['clan_code'] == summary['clan_code'] and row.get('rank') is not None][:3]
            return {'rows': selected_rows,
                    **cwl_analysis(rows, metric, scopes=summaries),
                    'metric': metric, 'clan_results': summaries, 'missing_sources': gaps,
                    'ranked_population': population, 'status': 'partial' if gaps else 'resolved',
                    'unobserved_accounts': sorted(set(arguments.get('account_tags', []))
                        - {row['player_tag'] for row in rows}),
                    'rank_scope': 'separate ranking for each selected clan and season',
                    'coverage': 'Finished CWL wars only. Check each clan’s scoring rules and missing results.'}
        try:
            if arguments.get('season_keys'):
                if metric == 'mega_ass':
                    return {'error': 'Choose the MEGA ASS history depth rather than separate season scores.', 'cause': 'invalid_arguments'}
                parts = []
                for season in sorted(arguments['season_keys'], reverse=True):
                    part = self.read({**{key: value for key, value in arguments.items()
                        if key not in ('season_keys', 'top_n')}, 'season': season})
                    if 'error' in part:
                        return part
                    parts.append(part)
                rows = [dict(row, season=row.get('season') or season) for season, part in
                        zip(sorted(arguments['season_keys'], reverse=True), parts) for row in part['rows']]
                return {'rows': rows[:arguments['top_n']] if arguments.get('top_n') else rows,
                        'metric': metric, 'component_seasons': sorted(arguments['season_keys'], reverse=True),
                        'ranked_population': sum(part.get('ranked_population', len(part['rows'])) for part in parts),
                        'clan_seasons': [row for part in parts for row in part.get('clan_seasons', [])],
                        'clan_totals': [row for part in parts for row in part.get('clan_totals', [])],
                        'missing_sources': [row for part in parts for row in part.get('missing_sources', [])],
                        'participation_coverage': [part['participation_coverage'] for part in parts if 'participation_coverage' in part],
                        # League rows belong to clans, so no account goes unobserved in them.
                        **({} if metric == 'league' else {'unobserved_accounts': sorted(
                            set(arguments.get('account_tags', [])) - {row['player_tag'] for row in rows})}),
                        'coverage': [part.get('coverage') for part in parts], 'score_scope': 'separate season results'}
            if metric in ('ass', 'bonus'):
                if len(clan) != 1:
                    return {'error': 'Which clan should I score?', 'cause': 'invalid_arguments', 'invalid_fields': ['clan_codes']}
                if not any(arguments.get(key) for key in PERIOD_SETTINGS):
                    season = self.queries.latest_season(clan_code=clan[0])
                    if season is None:
                        return {'rows': [], 'metric': metric, 'seasons': [],
                                'coverage': 'No results found for this clan in finished CWL wars.'}
                    arguments = {**arguments, 'season': season}
                selected = ({'war_ids': arguments['war_ids']} if arguments.get('war_ids')
                            else self.selection(arguments))
                if 'error' in selected:
                    return selected
                if not selected['war_ids']:
                    return {'rows': [], 'coverage': selected['coverage'], 'metric': metric}
                snapshot = self.snapshot(metric, clan_code=clan[0], war_ids=selected['war_ids'])
                data = asdict(snapshot)
                rows = data.pop('rows' if metric == 'ass' else 'summaries')
                data.pop('attacks', None)
                rows = sorted(rows, key=lambda row: (row.get('rank') is None,
                             row.get('rank') or 0, row['player_tag']))
            else:
                if arguments.get('after') or arguments.get('before') or arguments.get('war_ids') or arguments.get('latest_completed'):
                    return {'error': 'Choose ASS or bonus for an explicit subset of wars.', 'cause': 'invalid_arguments'}
                history_limit = arguments.get('history_limit', 3)
                snapshot = self.snapshot('performance',
                    history_limit=history_limit, season=arguments.get('season'),
                    clan_code=clan[0] if len(clan) == 1 else None)
                data = asdict(snapshot)
                rows = [row for row in data.pop('rows') if not clan or row['clan_code'] in clan]
                season = arguments.get('season')
                complete_groups = {(row['season'], row['clan_code']) for row in rows}
                requested = {season: clan or list(CWL_CLAN_CODES)} if season else {}
                default_account_history = (metric == 'performance' and arguments.get('account_tags')
                    and not any(arguments.get(key) for key in PERIOD_SETTINGS))
                if default_account_history:
                    for code in clan or CWL_CLAN_CODES:
                        if code not in CWL_CLAN_CODES:
                            continue
                        latest = self.queries.latest_season(clan_code=code)
                        if latest is not None:
                            requested.setdefault(latest, []).append(code)
                for season, codes in requested.items():
                    missing_clans = [code for code in codes if (season, code) not in complete_groups]
                    if not missing_clans:
                        continue
                    partial = self.selection({**arguments, 'season': season, 'clan_codes': missing_clans})
                    data['missing_sources'] = list(data.get('missing_sources', []))
                    if 'error' not in partial:
                        data['seasons'] = tuple(dict.fromkeys((*data.get('seasons', ()), season)))
                        data['participation_coverage'] = partial['coverage']
                        data['clan_seasons'] = list(data.get('clan_seasons', []))
                    for code in missing_clans:
                        if 'error' in partial:
                            data['missing_sources'].append({'source': 'CWL performance', 'clan_code': code,
                                'season': season, 'cause': partial['cause']})
                            continue
                        source_rows = [row for row in partial['rows'] if row['clan_code'] == code]
                        participation_rows = aggregate_participation(source_rows, {}, 'account')
                        war_ids = {row['war_id'] for row in source_rows}
                        war_ids.update(row['war_id'] for row in partial.get('war_aliases', []) if row['clan_code'] == code)
                        scores, scoring_status = {}, 'incomplete_season'
                        if metric == 'performance' and war_ids:
                            try:
                                scored = self.snapshot('ass', clan_code=code, war_ids=sorted(war_ids))
                            except (CwlScoringIncomplete, CwlWarSelectionError):
                                # Missing attack details or wars the scorer refuses leave the running season unscored.
                                scored = None
                            if scored is not None:
                                scores = {row.player_tag: row for row in scored.rows if row.attacks}
                                scoring_status = 'finished_wars_so_far'
                        season_rows = [dict(row, clan_code=code, season=season,
                            score=scores[row['player_tag']].ass_score if row['player_tag'] in scores else None,
                            rank=scores[row['player_tag']].rank if row['player_tag'] in scores else None,
                            scoring_status=scoring_status, league=None) for row in participation_rows]
                        rows.extend(season_rows)
                        data['clan_seasons'].append({'clan_code': code, 'season': season, 'wars': len(war_ids),
                            'accounts': len(participation_rows), 'complete': False, 'league': None,
                            **({'scoring_status': scoring_status} if scoring_status == 'finished_wars_so_far' else {})})
                        if not season_rows or any(row['score'] is None for row in season_rows):
                            data['missing_sources'].append({'source': 'CWL performance', 'clan_code': code,
                                'season': season, 'cause': 'incomplete_season' if war_ids else 'missing_history'})
                if default_account_history:
                    data['seasons'] = tuple(sorted(data.get('seasons', ()), reverse=True))
                if metric == 'mega_ass':
                    unique = {}
                    for row in rows:
                        unique.setdefault((row['clan_code'], row['player_tag']), row)
                    rows = sorted(unique.values(), key=lambda row: (row.get('multi_season_rank') is None,
                                 row.get('multi_season_rank') or 0, row['player_tag']))
            if arguments.get('sheet_by') == 'clan_code' and len(clan) == 1:
                rows = [dict(row, clan_code=clan[0]) for row in rows]
            if metric == 'league':
                # The season league belongs to the clan, not to each account's scores.
                leagues = [{key: row[key] for key in ('clan_code', 'season', 'league')}
                           for row in data.get('clan_seasons', []) if not clan or row['clan_code'] in clan]
                return {**{key: value for key, value in data.items() if key != 'clan_seasons'},
                        'rows': leagues[:arguments['top_n']] if arguments.get('top_n') else leagues,
                        'metric': metric, 'ranked_population': len(leagues)}
            full_count = len(rows)
            rows = [row for row in rows if not arguments.get('account_tags') or row['player_tag'] in arguments['account_tags']]
            unobserved = sorted(set(arguments.get('account_tags', [])) - {row['player_tag'] for row in rows})
            analysis = cwl_analysis(rows, metric, scopes=[{**data,
                'clan_code': clan[0] if len(clan) == 1 else None}])
            if metric == 'mega_ass':
                rows.sort(key=lambda row: (CLAN_ORDER.index(row['clan_code']), row.get('multi_season_rank') is None,
                                          row.get('multi_season_rank') or 0, row['player_tag']))
            elif metric not in ('ass', 'bonus'):
                rows.sort(key=lambda row: (tuple(data.get('seasons', ())).index(row['season']),
                    CLAN_ORDER.index(row['clan_code']), row.get('rank') is None,
                    row.get('rank') or 0, row['player_tag']))
            if arguments.get('top_n'):
                rows = rows[:arguments['top_n']]
            return {**data, **analysis, 'rows': rows, 'metric': metric, 'ranked_population': full_count,
                    'unobserved_accounts': unobserved,
                    'rank_scope': 'selected clan, season and completed wars before account filtering',
                    'coverage': 'Finished CWL wars only. Missing seasons tell us nothing about whether someone played.'}
        except CwlWarSelectionError as error:
            # Too many wars or a war ID that cannot be scored: the selection is to change, the data is there.
            return {'error': str(error), 'cause': 'invalid_arguments',
                    'invalid_fields': [key for key in PERIOD_SETTINGS if arguments.get(key)] or ['war_ids']}
        except SCORING_FAILURES as error:
            return scoring_failure(error)
