"""Neutral family-record facts available to read-only SQL."""

from contextlib import closing
import json
import sqlite3

from elbow_helper.configuration.files import FAMILY_DATABASE
from elbow_helper.data.reads.core import ReadSnapshot, timestamp
from elbow_helper.data.reads.coverage import signal
from elbow_helper.data.reads.profiles import roster_fields
from elbow_helper.data.reads.war_facts import (
    ACCOUNT_MONTH_COLUMNS, ACCOUNT_WAR_COLUMNS, WAR_COLUMNS, build_war_facts,
)
from elbow_helper.infrastructure.persistence.sqlite import sqlite_transaction

from elbow_helper.agent.reads.sql.sources import DataSource


def town_hall_snapshot(paths, database_path, readable):
    if 'town_halls' not in readable or not database_path.is_file():
        return {}
    at, rows, rosters = timestamp(), [], {}
    with closing(sqlite3.connect(database_path.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        with sqlite_transaction(connection):
            snapshot = ReadSnapshot(connection)
            accounts = snapshot.execute(
                "SELECT a.id,a.player_tag,p.value_json,p.observed_at,c.tag AS clan_tag FROM accounts a "
                "LEFT JOIN player_observations p ON p.account_id=a.id AND p.field_key='townHallLevel' "
                "AND p.observed_at=(SELECT MAX(observed_at) FROM player_observations "
                "WHERE account_id=a.id AND field_key='townHallLevel' AND observed_at<=?) "
                "LEFT JOIN clan_membership m ON m.account_id=a.id AND m.from_at<=? "
                "AND (m.to_at IS NULL OR m.to_at>?) LEFT JOIN clans c ON c.id=m.clan_id "
                "WHERE a.first_observed_at<=?", (at, at, at, at))
            for account in accounts:
                value = json.loads(account['value_json']) if account['value_json'] is not None else None
                clan = account['clan_tag']
                if clan:
                    if clan not in rosters:
                        good_at = signal(snapshot, 'clan_roster', clan, at)['last_good_at']
                        rosters[clan] = (good_at, roster_fields(snapshot, clan, good_at)
                                         if good_at is not None else {})
                    good_at, fields = rosters[clan]
                    member = fields.get(account['player_tag'], {})
                    if 'townHallLevel' in member and good_at >= (account['observed_at'] or -1):
                        value = member['townHallLevel']
                rows.append((account['id'], value))
    return {'town_halls': ([('account_id', 'INTEGER PRIMARY KEY'), ('townhall', 'INTEGER')], rows)}


def war_snapshot(paths, database_path, readable):
    if not readable or not database_path.is_file():
        return {}
    with closing(sqlite3.connect(database_path.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        with sqlite_transaction(connection):
            facts = build_war_facts(ReadSnapshot(connection))
    definitions = {'wars': WAR_COLUMNS, 'account_wars': ACCOUNT_WAR_COLUMNS,
                   'account_months': ACCOUNT_MONTH_COLUMNS}
    return {name: (columns, [tuple(row[column] for column, _ in columns) for row in facts[name]])
            for name, columns in definitions.items() if name in readable}


SOURCES = (
    DataSource(
        "family", FAMILY_DATABASE,
        tables=(
            ("wars", "none",
             "One war, shared by both sides. type REG/CWL/FRIENDLY; friendly wars are separate. "
             "Filter completed history with state='warEnded' and end_at (UTC microseconds); "
             "start_at is battle start. type_basis describes classification certainty. "
             "Completeness flags alone do not prove a side's missed attacks; use war_members' checks."),
            ("war_sides", "none",
             "One clan side per war; join wars.id=war_id and clans.tag=clan_tag (is_family=1 "
             "selects family sides). side is only 0 or 1 within that war and either can be ours; "
             "pick a clan by clan_tag. Join members on BOTH war_id and side. Filter via wars.end_at "
             "(UTC microseconds). stars and attacks are side totals, destruction is percent. "
             "result is NULL when it was never recorded. "
             "extra_json.derived lists totals computed from available rows, not independent evidence."),
            ("war_members", "none",
             "One account per war side, including opponents; id joins attack member IDs. "
             "Filter via wars.end_at (UTC microseconds). townhall is the attacker's town hall in that war. "
             "Misses=max(0,attacks_expected-attacks_used) only for state='warEnded' with complete side "
             "counts: member count=team_size, all expected/used non-NULL, non-stub stored attack "
             "count=war_sides.attacks, each used count matches stored outgoing attacks, "
             "no wholly unattributed attacks, and extra_json.derived on "
             "the side excludes 'attacks'. Otherwise misses are unknown. account_id may be NULL; "
             "player_tag also joins accounts.player_tag or links.links.player_tag."),
            ("war_attacks", "none",
             "One attack per (war_id,attack_order). Filter via wars.end_at (UTC microseconds). "
             "Join attacker_member_id and defender_member_id separately to war_members.id; LEFT JOIN "
             "defenders. Exclude COALESCE(json_extract(extra_json,'$.stub'),0)=1. stars 0-3, "
             "destruction percent, duration seconds. Fair comparisons use defender townhall against "
             "the attacker's town hall, not raw star averages. Defender TH is "
             "COALESCE(defender.townhall,json_extract(attack.extra_json,'$.legacy.defender_townhall')); "
             "unknown TH cannot establish an equal match."),
            ("accounts", "none",
             "One known Clash account; id is internal, player_tag joins links.links. "
             "first_observed_at and last_profile_at are UTC microseconds, not join dates. "
             "LEFT JOIN account_links ON account_id=id AND to_at IS NULL, then members ON "
             "members.id=member_id for discord_id; unlinked accounts remain with NULL owner."),
            ("account_links", "none",
             "One observed account-to-member ownership interval. Join account_id to accounts.id and "
             "member_id to members.id (discord_id is the Discord ID). from_at/to_at are UTC "
             "microseconds; to_at IS NULL selects current links. For dated links use from_at<=:at "
             "AND (to_at IS NULL OR to_at>:at). Observation bounds do not prove exact change times."),
            ("members", "none",
             "One observed Discord member; id is internal, discord_id is the Discord member ID. "
             "first_observed_at/last_observed_at are UTC microseconds, not server join dates."),
            ("clans", "none",
             "One clan identity; id joins clan_membership.clan_id, tag joins war_sides.clan_tag. "
             "is_family=1 marks the family clans the bot tracks. family_code is the configured clan code. No time column."),
            ("clan_membership", "none",
             "One observed account-in-clan interval; join account_id=accounts.id and clan_id=clans.id. "
             "from_at/to_at/last_observed_at are UTC microseconds. to_at IS NULL selects current "
             "membership; from_at<=:at AND (to_at IS NULL OR to_at>:at) selects a dated interval. "
             "Gaps are unknown, and first observation is not a verified join date."),
            ("cwl_seasons", "none",
             "One league group per (season_key,group_key); id joins season_id. Filter season_key "
             "(YYYY-MM or a returned key); one month can have several groups. "
             "first_seen_at/final_at are UTC microseconds."),
            ("cwl_rounds", "none",
             "One war slot per (season_id,round_no,war_tag); round_no is CWL day 1-7. "
             "Join season_id=cwl_seasons.id and war_id=wars.id; unrevealed wars can have NULL war_id. "
             "Filter via season_key or wars.end_at (UTC microseconds)."),
            ("cwl_clans", "none",
             "One clan per league group; join season_id=cwl_seasons.id and clan_tag=clans.tag. "
             "Filter via cwl_seasons.season_key; no independent time column."),
            ("cwl_players", "none",
             "One account on a season's clan roster, NOT a battle-day lineup. Join on season_id "
             "AND clan_tag; player_tag joins accounts or links.links, account_id may be NULL. "
             "Filter via cwl_seasons.season_key; use war_members for actual participation."),
            ("cwl_scout_battles", "none",
             "One ranked attack by a player of another clan in one of our CWL groups, collected while that group's CWL runs. "
             "These players are not our members or accounts: never count them in member, account or clan history. "
             "player_tag joins cwl_players.player_tag for their clan and season; battle_at is UTC microseconds."),
            ("cwl_attacks", "none",
             "One CWL attack per (season_id,round_no,war_id,attack_order), with war_attacks columns. "
             "Filter season_id via cwl_seasons.season_key or join wars.id=war_id for end_at "
             "(UTC microseconds). Use war_attacks' member joins, stub exclusion and town hall checks. "
             "This view reads cwl_rounds, wars and war_attacks; do not join rounds again and multiply rows."),
        ),
        config_constant="elbow_helper.configuration.files.FAMILY_DATABASE",
        hidden_columns=(("cwl_log_summaries", "result"),),
    ),
    DataSource(
        "profiles", FAMILY_DATABASE,
        tables=(("town_halls", "none",
                 "One known account's latest observed town hall from its player profile or current clan roster; "
                 "NULL if unknown. Join account_id=family.accounts.id."),),
        config_constant="elbow_helper.configuration.files.FAMILY_DATABASE",
        snapshot=town_hall_snapshot,
    ),
    DataSource(
        'participation', FAMILY_DATABASE,
        tables=(
            ('wars', 'none',
             'One family clan per war; join family.wars.id=war_id and account_wars on war_id AND clan_tag. '
             'clan_tag/code/name and opponent_tag/name identify both clans; type is REG/CWL/FRIENDLY; '
             'state is preparation/inWar/warEnded. start_at/end_at are UTC microseconds; date/month '
             'are the UTC war-end day/month (YYYY-MM-DD/YYYY-MM). team_size is expected lineup size; '
             'members_saved and attacks_saved count saved members and saved attacks (placeholder rows excluded); attacks_reported '
             'is the saved clan total, which may be derived. lineup_complete/attacks_complete describe '
             'saved evidence; counts_final uses existing final-count rules, including independent side totals. '
             'participation_lineup_known means participation can check absence, including old lineups '
             'without a team size. Flags are 0/1; missing values are NULL. History may omit wars.'),
            ('account_wars', 'none',
             'One account per family clan per war, including accounts that made no attacks and the war in progress (state inWar); completed wars have state warEnded. '
             'war_id/clan_tag and clan_code/name, opponent_tag/name, type/state, start_at/end_at, '
             'date/month have the same meaning as participation.wars. player_tag joins family.accounts; '
             'player_name, townhall and map_position are from this war. attacks_expected/used are '
             'saved counts; missed is a proven final count or NULL with missed_reason. stars and '
             'attacks_measured describe saved attacks (placeholder rows excluded), not proof that all attacks were saved. '
             'owner_then_id/owner_now_id are Discord member IDs at war end and at this read; NULL if '
             'no ownership interval covers that time. owner_then_reason explains missing past ownership. '
             'owner_from_at/to_at (UTC microseconds, NULL end means open) and owner_basis describe '
             'the observed ownership interval at war end, not an exact real-world change time.'),
            ('account_months', 'none',
             'One ever-linked account per UTC calendar month from the first saved war month through '
             'this read. player_tag joins family.accounts; owner_now_id is its Discord owner at this '
             'read or NULL. month is YYYY-MM by war end. wars counts distinct joined family wars of '
             'all types; wars_checked counts family clan sides; wars_with_missing_lineups counts sides '
             'whose lineup cannot check absence. status is in wars, none found, or unknown; reason '
             'explains it. none found means absent from checked lineups, not proof that every war was saved.'),
        ),
        config_constant='elbow_helper.configuration.files.FAMILY_DATABASE',
        snapshot=war_snapshot,
    ),
)
