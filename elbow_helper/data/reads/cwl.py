"""Stored league weeks, native timestamps, lineups, attacks and source coverage."""

from collections import defaultdict
import json

from elbow_helper.domain.player_tags import normalize_player_tag
from elbow_helper.infrastructure.persistence.revisions import sqlite_revision

from ..store.api_fields import unpack
from ..store.sources import family_accounts
from ..store.war_completeness import war_side_coverages
from ..store.war_state import cwl_season_absences, cwl_season_groups
from .core import MAX_SELECTORS, RecordReads, placeholders, tags, timestamp
from .coverage import cwl_signals, envelope, war_signal
from .profiles import leaf_state
from .wars import clan_tags, cwl_round_known, final_participation, participation_rows, war_view

LEAGUE_PATH = "/warLeague/name"
STATES = ("preparation", "inWar", "warEnded")
MAX_KEYS = MAX_SELECTORS


def old_id(war_tag):
    return f"CWL:{war_tag}"


def profile_league(connection, clan, at):
    """The clan's war league as its stored profile last showed it at or before ``at``; None when unknown."""
    record = connection.execute("SELECT id,state_z FROM api_records WHERE source_kind='clan_profile' AND scope_id=?",
                                (clan,)).fetchone()
    if record is None:
        return None
    paths, _ = unpack(record["state_z"])
    if LEAGUE_PATH not in paths:
        return None
    key = str(paths.index(LEAGUE_PATH))
    for row in connection.execute("SELECT patch_z FROM api_field_changes WHERE record_id=? AND observed_at<=? "
                                  "ORDER BY source_run_id DESC", (record["id"], at)):
        changed, removed = unpack(row[0])
        if key in changed:
            return changed[key] if isinstance(changed[key], str) and changed[key] else None
        if key in removed:
            return None
    return None


class CwlReads(RecordReads):
    """Bounded league facts; all timestamps are UTC epoch microseconds."""

    async def clan_appearances(self, clans):
        return await self._read(self._clan_appearances, tags(clans), timestamp())

    @staticmethod
    def _clan_appearances(connection, clans, at):
        result = {}
        for tag in clans:
            fields = leaf_state(connection, "clan_profile", tag, at)
            result[tag] = (fields.get(LEAGUE_PATH), fields.get("/badgeUrls/large"))
        return result

    def cache_revision(self):
        """The record's commit revision; any write changes it."""
        path = getattr(self.store, "path", None)
        return sqlite_revision(path) if path is not None else None

    # League weeks ------------------------------------------------------------------------------

    async def weeks(self, clans, *, seasons=None, war_tags=None, ended=True, details=True, as_of=None, player_tags=None):
        """The clans' league weeks, oldest first, each with its wars in round order.

        ``seasons`` keeps weeks with these stored season keys; ``war_tags`` keeps
        these wars. With ``ended``, only ended wars are listed, and a week
        without one is left out. ``details`` adds stored members, attacks and participation.
        """
        selected = None if war_tags is None else set(tags(war_tags))
        subject = None if player_tags is None else tuple(normalize_player_tag(tag) for tag in player_tags)
        if subject is not None and None in subject:
            raise ValueError('Invalid Clash tag')
        return await self._read(self._weeks, clan_tags(clans), None if seasons is None else set(seasons),
                                selected, bool(ended), bool(details), timestamp(as_of), subject)

    def _weeks(self, connection, clans, seasons, selected, ended, details, at, player_tags):
        weeks = {}
        season_where = "" if seasons is None else " AND s.season_key IN (SELECT value FROM json_each(?))"
        args = (*clans, at) if seasons is None else (*clans, at, json.dumps(sorted(seasons)))
        for row in connection.execute(
                "SELECT s.id AS season_id,s.season_key,s.league_name,s.final_at AS season_final_at,"
                "s.group_metadata_json,src.clan_tag AS family_tag,r.round_no,w.id AS record_id,w.war_tag,w.state,"
                "w.team_size,w.attacks_per_member,w.preparation_at,w.start_at,w.end_at,w.last_seen_at,"
                "o.side AS own_side,o.name AS own_name,o.extra_json AS own_extra,x.clan_tag AS opponent_tag,"
                "x.name AS opponent_name,"
                "x.extra_json AS opponent_extra FROM cwl_season_sources src JOIN cwl_seasons s ON s.id=src.season_id "
                "JOIN cwl_rounds r ON r.season_id=s.id JOIN wars w ON w.war_tag=r.war_tag "
                "JOIN war_sides o ON o.war_id=w.id AND o.clan_tag=src.clan_tag "
                "JOIN war_sides x ON x.war_id=w.id AND x.side!=o.side "
                f"WHERE src.clan_tag IN ({placeholders(clans)}) AND w.type='CWL' AND w.first_seen_at<=? "
                f"{season_where} "
                "AND (? IS NULL OR EXISTS (SELECT 1 FROM war_members m WHERE m.war_id=w.id AND m.side=o.side "
                "AND m.player_tag IN (SELECT value FROM json_each(?)))) "
                "ORDER BY s.id,src.clan_tag,r.round_no,w.end_at,w.war_tag",
                (*args, None if player_tags is None else json.dumps(player_tags), json.dumps(player_tags))):
            weeks.setdefault((row["season_id"], row["family_tag"]), []).append(row)
        refs = list(connection.execute(
            "SELECT s.id AS season_id,s.season_key,src.clan_tag,r.round_no,r.war_tag,w.id AS war_id,w.first_seen_at,"
            "o.war_id AS own_war_id FROM cwl_season_sources src JOIN cwl_seasons s ON s.id=src.season_id "
            "JOIN cwl_rounds r ON r.season_id=s.id LEFT JOIN wars w ON w.war_tag=r.war_tag "
            "LEFT JOIN war_sides o ON o.war_id=w.id AND o.clan_tag=src.clan_tag "
            f"WHERE src.clan_tag IN ({placeholders(clans)}){season_where}",
            clans if seasons is None else (*clans, json.dumps(sorted(seasons)))))
        sources = cwl_signals(connection, clans, sorted({ref["war_tag"] for ref in refs}), at)
        coverages = war_side_coverages(connection, {
            row["record_id"] for rows in weeks.values() for row in rows
            if (not ended or row["state"] == "warEnded") and (selected is None or row["war_tag"] in selected)})
        known_rounds = {(ref["season_id"], ref["round_no"], ref["clan_tag"]) for ref in refs
                        if ref["own_war_id"] is not None and ref["first_seen_at"] <= at}
        result = []
        for (season_id, clan), rows in weeks.items():
            first = rows[0]
            metadata = json.loads(first["group_metadata_json"])
            legacy = metadata.get("legacy") if isinstance(metadata.get("legacy"), dict) else None
            # The key is read as stored: the collector's month, or a copied week's old key.
            key = first["season_key"]
            if legacy:
                label, league = legacy.get("season_label") or key, first["league_name"]
            else:
                label = key
                league = first["league_name"] or self._league(connection, clan, rows)
            if seasons is not None and key not in seasons:
                continue
            kept = [row for row in rows if (not ended or row["state"] == "warEnded")
                    and (selected is None or row["war_tag"] in selected)]
            if not kept:
                continue
            wars = [dict(row) for row in kept]
            for war in wars:
                war["coverage"] = coverages[war["record_id"], clan]
                war["source_coverage"] = envelope([sources["cwl_war", war["war_tag"]]], at=at)
            if details:
                self._details(connection, wars, clan)
            result.append({"season_id": season_id, "season_key": key, "label": label, "league_name": league,
                           "clan_tag": clan, "final": first["season_final_at"] is not None,
                           "legacy": bool(legacy), "rounds": len({row["round_no"] for row in rows}), "wars": wars})
        result.sort(key=lambda week: (max(war["end_at"] for war in week["wars"]), week["clan_tag"], week["season_key"]))
        signals = [sources["cwl_group", clan] for clan in clans]
        missing = []
        for ref in refs:
            if seasons is not None and ref["season_key"] not in seasons or selected is not None and ref["war_tag"] not in selected:
                continue
            source = sources["cwl_war", ref["war_tag"]]
            if source["observed"].get("unrelated"):
                continue
            if ref["war_id"] is not None and ref["first_seen_at"] <= at and ref["own_war_id"] is None:
                continue
            if ref["own_war_id"] is None and (ref["season_id"], ref["round_no"], ref["clan_tag"]) in known_rounds:
                continue
            signals.append(source)
            if ref["war_id"] is None or ref["first_seen_at"] > at:
                missing.append({"clan_tag": ref["clan_tag"], "round": ref["round_no"], "war_tag": ref["war_tag"]})
        coverage = envelope(signals, at=at)
        coverage["missing_wars"] = missing
        coverage["incomplete_wars"] = [
            {"war_id": war["record_id"], "clan_tag": week["clan_tag"], "coverage": war["coverage"]}
            for week in result for war in week["wars"]
            if not all(war["coverage"][side][field] for side in ("own", "opponent")
                       for field in ("lineup_complete", "attacks_complete"))]
        coverage["complete"] &= not (missing or coverage["incomplete_wars"])
        return {"weeks": result, "coverage": coverage}

    @staticmethod
    def _league(connection, clan, rows):
        """The clan's saved profile league at the season's earliest war start; None if unknown."""
        return profile_league(connection, clan, min(row["start_at"] for row in rows))

    @staticmethod
    def _details(connection, wars, clan):
        """Stored member and attack facts, without feature columns or position changes."""
        ids = json.dumps([war["record_id"] for war in wars])
        members, attacks = defaultdict(list), defaultdict(list)
        for member in connection.execute(
                "SELECT * FROM war_members WHERE war_id IN (SELECT value FROM json_each(?))", (ids,)):
            members[member["war_id"]].append(dict(member))
        for attack in connection.execute(
                "SELECT * FROM war_attacks WHERE war_id IN (SELECT value FROM json_each(?)) "
                "AND COALESCE(json_extract(extra_json,'$.stub'),0)=0 ORDER BY war_id,attack_order", (ids,)):
            attacks[attack["war_id"]].append(dict(attack))
        measured = defaultdict(list)
        for rows in attacks.values():
            for attack in rows:
                measured[attack["attacker_member_id"]].append(attack)
        for war in wars:
            war["members"] = members[war["record_id"]]
            war["attacks"] = attacks[war["record_id"]]
            lineup = []
            for member in war["members"]:
                if member["side"] != war["own_side"]:
                    continue
                hits = measured[member["id"]]
                lineup.append({**member, "measured": len(hits),
                               "stars": sum(hit["stars"] or 0 for hit in hits),
                               "triples": sum(hit["stars"] == 3 for hit in hits),
                               "destruction": sum(hit["destruction"] or 0 for hit in hits)})
            war["participation"] = participation_rows(
                {"id": war["record_id"], "type": "CWL", "state": war["state"], "end_at": war["end_at"]},
                clan, war["coverage"], sorted(lineup, key=lambda row: row["player_tag"]), war["own_extra"])

    async def selected_participation_rows(self, wars, *, player_tags=None):
        """Selected accounts' participation, with whole-lineup evidence kept for each war."""
        selected = None if player_tags is None else tags(player_tags)
        return await self._read(self._selected_participation_rows, wars, selected)

    @staticmethod
    def _selected_participation_rows(connection, wars, selected, at=None):
        from .war_facts import account_war_fact

        at = timestamp(at)
        keys = json.dumps([[war["id"], war["clan_tag"]] for war in wars])
        facing = ("WITH facing AS (SELECT s.* FROM war_sides s JOIN json_each(?) k "
                  "ON s.war_id=json_extract(k.value,'$[0]') AND s.clan_tag=json_extract(k.value,'$[1]')) ")
        totals = {(row["war_id"], row["clan_tag"]): dict(row) for row in connection.execute(
            facing + "SELECT s.war_id,s.clan_tag,s.extra_json,COUNT(m.id) AS members,"
            "COALESCE(SUM(m.attacks_expected IS NULL OR m.attacks_used IS NULL),0) AS missing_counts,"
            "COALESCE(SUM(m.attacks_used),0) AS used,"
            "COALESCE(SUM(m.attacks_used<m.attacks_expected),0) AS unspent "
            "FROM facing s LEFT JOIN war_members m ON m.war_id=s.war_id AND m.side=s.side "
            "GROUP BY s.war_id,s.clan_tag", (keys,))}
        args = (keys,) if selected is None else (keys, json.dumps(selected))
        where = "" if selected is None else " WHERE m.player_tag IN (SELECT value FROM json_each(?))"
        members = defaultdict(list)
        for row in connection.execute(
                facing + "SELECT m.*,s.clan_tag,COUNT(a.attack_order) AS measured,"
                "COALESCE(SUM(CASE WHEN typeof(a.stars)='integer' AND a.stars BETWEEN 0 AND 3 THEN a.stars END),0) AS stars,"
                "SUM(typeof(a.stars)='integer' AND a.stars BETWEEN 0 AND 3) AS stars_measured,"
                "COALESCE(SUM(a.stars=3),0) AS triples,"
                "COALESCE(SUM(CASE WHEN typeof(a.destruction) IN ('integer','real') "
                "AND a.destruction BETWEEN 0 AND 100 THEN a.destruction END),0) AS destruction,"
                "SUM(typeof(a.destruction) IN ('integer','real') AND a.destruction BETWEEN 0 AND 100) AS destruction_measured "
                "FROM facing s JOIN war_members m ON m.war_id=s.war_id AND m.side=s.side "
                "LEFT JOIN war_attacks a ON a.war_id=m.war_id AND (a.attacker_member_id=m.id OR "
                "a.attacker_member_id IS NULL AND json_extract(a.extra_json,'$.attacker_tag')=m.player_tag) "
                "AND COALESCE(json_extract(a.extra_json,'$.stub'),0)=0" + where +
                " GROUP BY s.clan_tag,m.id ORDER BY m.player_tag", args):
            members[row["war_id"], row["clan_tag"]].append(dict(row))
        result = {}
        for war in wars:
            key = war["id"], war["clan_tag"]
            total, lineup = totals[key], members[key]
            rows = participation_rows(
                {**war, "type": "CWL"},
                key[1], war["coverage"], lineup, total["extra_json"], total)
            for row, member in zip(rows, lineup):
                row['account_war'] = account_war_fact(connection, key[0], key[1], row, at)
                row["performance"] = {"attacks": member["measured"], "stars": member["stars"],
                    "stars_measured": member["stars_measured"], "triples": member["triples"],
                    "destruction_total": member["destruction"], "destruction_measured": member["destruction_measured"]}
            final = final_participation(war["state"], war["coverage"], total, total["extra_json"])
            result[key] = {"rows": rows, "has_roster": bool(total["members"]),
                           "unproven": bool(total["members"] and (total["missing_counts"] or
                               war["state"] != "warEnded" or not final and total["unspent"]))}
        return result

    # War IDs ------------------------------------------------------------------------------------

    async def resolve(self, keys, as_of=None):
        """The record wars each chosen ID names: a war tag, or an old ``CWL:`` or other clan-health war ID.

        Each key maps to its wars as {war_tag, type, state, clan_tags}; an unknown key maps to none.
        """
        keys = tuple(keys)
        if not 1 <= len(keys) <= MAX_KEYS or any(not isinstance(key, str) or not key for key in keys):
            raise ValueError(f"Expected 1..{MAX_KEYS} war IDs")
        return await self._read(self._resolve, keys, timestamp(as_of))

    @staticmethod
    def _resolve(connection, keys, at):
        result = {}
        for key in keys:
            found = {}
            tag = normalize_player_tag(key)
            rows = connection.execute("SELECT * FROM wars WHERE war_tag=? AND first_seen_at<=?", (tag, at)).fetchall() \
                if tag else []
            rows += connection.execute(
                "SELECT w.* FROM war_legacy_ids l JOIN wars w ON w.id=l.war_id WHERE l.source='clan_health' "
                "AND l.legacy_id IN (?,?) AND w.first_seen_at<=?", (key, old_id(key), at)).fetchall()
            for row in rows:
                found[row["id"]] = {"war_id": row["id"], "war_tag": row["war_tag"], "type": row["type"], "state": row["state"],
                                    "clan_tags": [side[0] for side in connection.execute(
                                        "SELECT clan_tag FROM war_sides WHERE war_id=? ORDER BY side", (row["id"],))]}
            result[key] = [found[war_id] for war_id in sorted(found)]
        signals = []
        for matches in result.values():
            for war in matches:
                if war["war_tag"]:
                    signals.append(war_signal(connection, "cwl_war", war["war_tag"], at))
                for clan in war["clan_tags"]:
                    signals.append(war_signal(connection, "cwl_group", clan, at))
        coverage = envelope(signals, at=at)
        coverage["observed_war_ids"] = sorted({war["war_id"] for matches in result.values() for war in matches})
        coverage["unresolved_keys"] = [key for key in keys if not result[key]]
        coverage["complete"] &= not coverage["unresolved_keys"]
        return {"matches": result, "coverage": coverage}

    async def season_clock(self, clans, *, since):
        """Read league groups, last rounds, and settled negative group checks."""
        return await self._read(self._season_clock, clan_tags(clans), since)

    @staticmethod
    def _season_clock(connection, clans, since):
        seasons = cwl_season_groups(connection, clans, since)
        # A completed league can disappear from the live endpoint. A logged
        # placement proves participation even if the group was missed.
        for row in connection.execute(
            "SELECT DISTINCT strftime('%Y-%m',end_at/1000000,'unixepoch') AS season_key,clan_tag "
            f"FROM cwl_log_summaries WHERE clan_tag IN ({placeholders(clans)}) "
            "AND end_at>=unixepoch(? || '-01')*1000000", (*clans, since),
        ):
            if row["season_key"] in seasons:
                seasons[row["season_key"]].setdefault(row["clan_tag"], {
                    "found_at": None, "final_wars": {},
                })
        return seasons, cwl_season_absences(connection, clans, since)

    # League group as it stands -----------------------------------------------------------------

    async def group(self, clan, as_of=None):
        """The clan's league group as its latest check saw it, with the clan's wars in round order.

        Each war carries its record view with both lineups and its own source's
        status. No group when the latest good check found none.
        """
        return await self._read(self._group, clan_tags([clan])[0], timestamp(as_of))

    def _group(self, connection, clan, at):
        signal = war_signal(connection, "cwl_group", clan, at)
        observed = signal["observed"]
        season = None
        if observed.get("state") not in (None, "notInWar") and observed.get("season_id"):
            season = connection.execute("SELECT * FROM cwl_seasons WHERE id=?", (observed["season_id"],)).fetchone()
        return self._group_wars(connection, clan, at, signal, season, observed.get("state"))

    async def board_group(self, clan, *, season_id=None):
        """A board's published season, or the newest one with a recorded war."""
        return await self._read(self._board_group, clan_tags([clan])[0], timestamp(), season_id)

    def _board_group(self, connection, clan, at, season_id):
        season = connection.execute(
            "SELECT s.* FROM cwl_seasons s JOIN cwl_season_sources src ON src.season_id=s.id "
            "WHERE src.clan_tag=? AND s.first_seen_at<=? AND (? IS NULL OR s.id=?) AND EXISTS ("
            "SELECT 1 FROM cwl_rounds r JOIN wars w ON w.war_tag=r.war_tag "
            "JOIN war_sides side ON side.war_id=w.id AND side.clan_tag=src.clan_tag "
            "WHERE r.season_id=s.id AND w.type='CWL' AND w.first_seen_at<=? "
            "AND w.state IN ('preparation','inWar','warEnded')) "
            "ORDER BY s.season_key DESC,s.first_seen_at DESC,s.id DESC LIMIT 1",
            (clan, at, season_id, season_id, at),
        ).fetchone()
        signal = war_signal(connection, "cwl_group", clan, at)
        return self._group_wars(connection, clan, at, signal, season, season["state"] if season else None)

    async def recorded_war_group(self, clan, war_tag):
        """Find a saved war's group even after the live league lookup loses it."""
        return await self._read(self._recorded_war_group, clan_tags([clan])[0], war_tag, timestamp())

    def _recorded_war_group(self, connection, clan, war_tag, at):
        season = connection.execute(
            "SELECT s.* FROM cwl_seasons s JOIN cwl_clans c ON c.season_id=s.id "
            "JOIN cwl_rounds r ON r.season_id=s.id "
            "WHERE c.clan_tag=? AND r.war_tag=? ORDER BY s.first_seen_at DESC LIMIT 1",
            (clan, war_tag),
        ).fetchone()
        if season is None:
            return None
        signal = war_signal(connection, "cwl_group", clan, at)
        return self._group_wars(connection, clan, at, signal, season, season["state"], war_tags={war_tag})

    async def ended_war_groups(self, clans, *, since, through):
        """Find recently ended or updated wars even when no live group remains."""
        return await self._read(self._ended_war_groups, clan_tags(clans), since, through)

    def _ended_war_groups(self, connection, clans, since, through):
        matches = defaultdict(set)
        for row in connection.execute(
            "SELECT s.id,src.clan_tag,r.war_tag FROM wars w "
            "JOIN cwl_rounds r ON r.war_tag=w.war_tag JOIN cwl_seasons s ON s.id=r.season_id "
            "JOIN cwl_season_sources src ON src.season_id=s.id "
            "JOIN war_sides side ON side.war_id=w.id AND side.clan_tag=src.clan_tag "
            "WHERE w.type='CWL' AND w.state='warEnded' AND w.end_at<=? AND length(s.season_key)=7 "
            "AND (w.end_at>=? OR w.last_seen_at>=? OR s.first_seen_at>=?) "
            f"AND src.clan_tag IN ({placeholders(clans)}) ORDER BY s.season_key,w.end_at,r.war_tag",
            (through, since, since, since, *clans),
        ):
            matches[row["id"], row["clan_tag"]].add(row["war_tag"])
        groups = []
        for (season_id, clan), war_tags in matches.items():
            season = connection.execute("SELECT * FROM cwl_seasons WHERE id=?", (season_id,)).fetchone()
            signal = war_signal(connection, "cwl_group", clan, through)
            groups.append(self._group_wars(connection, clan, through, signal, season, season["state"],
                                           war_tags=war_tags))
        return groups

    async def bonus_group(self, clan, season, final_war_id):
        """The saved group and full signup roster for the clan's recorded final round."""
        return await self._read(self._bonus_group, clan_tags([clan])[0], season, final_war_id, timestamp())

    def _bonus_group(self, connection, clan, key, final_war_id, at):
        season = connection.execute(
            "SELECT s.* FROM cwl_seasons s JOIN cwl_season_sources c ON c.season_id=s.id "
            "JOIN cwl_rounds r ON r.season_id=s.id JOIN wars w ON w.war_tag=r.war_tag "
            "WHERE s.season_key=? AND c.clan_tag=? AND w.id=?", (key, clan, final_war_id),
        ).fetchone()
        if season is None:
            return None
        signal = war_signal(connection, "cwl_group", clan, at)
        result = self._group_wars(connection, clan, at, signal, season, season["state"])
        result["roster"] = [dict(player) for player in connection.execute(
            "SELECT player_tag AS tag,name,townhall FROM cwl_players WHERE season_id=? AND clan_tag=? ORDER BY player_tag",
            (season["id"], clan),
        )]
        return result

    async def other_bonus_roster_tags(self, clan, clans, season):
        return await self._read(self._other_bonus_roster_tags, clan, clan_tags(clans), season)

    @staticmethod
    def _other_bonus_roster_tags(connection, clan, clans, season):
        return [row[0] for row in connection.execute(
            "SELECT DISTINCT p.player_tag FROM cwl_players p JOIN cwl_seasons s ON s.id=p.season_id "
            f"WHERE s.season_key=? AND p.clan_tag!=? AND p.clan_tag IN ({placeholders(clans)})",
            (season, clan, *clans),
        )]

    def _group_wars(self, connection, clan, at, signal, season, state, *, war_tags=None):
        result = {"clan_tag": clan, "state": state, "season_id": None, "season_key": None,
                  "round_count": 0, "wars": [], "signal": signal, "coverage": envelope([signal], at=at)}
        if season is None:
            return result
        metadata = json.loads(season["group_metadata_json"])
        result.update(season_id=season["id"], season_key=season["season_key"], league=season["league_name"],
                      round_count=metadata.get("round_count") or 0)
        missing, missing_rounds, signals = [], set(), [signal]
        for ref in connection.execute("SELECT round_no,war_tag FROM cwl_rounds WHERE season_id=? ORDER BY round_no,war_tag",
                                      (season["id"],)):
            if war_tags is not None and ref["war_tag"] not in war_tags:
                continue
            source = war_signal(connection, "cwl_war", ref["war_tag"], at)
            if source["observed"].get("unrelated"):
                continue
            row = connection.execute("SELECT * FROM wars WHERE war_tag=? AND first_seen_at<=?", (ref["war_tag"], at)).fetchone()
            if row is None or row["state"] not in STATES:
                if cwl_round_known(connection, season["id"], ref["round_no"], clan, at):
                    continue
                signals.append(source)
                missing.append(ref["war_tag"])
                missing_rounds.add(ref["round_no"])
                continue
            if not connection.execute("SELECT 1 FROM war_sides WHERE war_id=? AND clan_tag=?", (row["id"], clan)).fetchone():
                continue
            signals.append(source)
            result["wars"].append({"round": ref["round_no"], "war_tag": ref["war_tag"],
                                   "war": war_view(connection, row, clan, at, lineups=True),
                                   "signal": source})
        result["coverage"] = envelope(signals, at=at)
        result["coverage"]["missing_wars"] = missing
        result["coverage"]["missing_rounds"] = sorted(missing_rounds)
        result["coverage"]["complete"] &= not missing
        if not result["league"] and result["wars"]:
            result["league"] = self._league(connection, clan, [item["war"] for item in result["wars"]])
        return result

    async def prior_group_wars(self, season_id, clan, before_round):
        """Saved battle-day lineups and attacks for a clan in this group."""
        return await self._read(self._prior_group_wars, season_id, clan_tags([clan])[0], before_round, timestamp())

    @staticmethod
    def _prior_group_wars(connection, season_id, clan, before_round, at):
        rows = connection.execute(
            "SELECT w.*,r.round_no FROM cwl_rounds r JOIN wars w ON w.war_tag=r.war_tag AND w.type='CWL' "
            "JOIN war_sides s ON s.war_id=w.id AND s.clan_tag=? "
            "WHERE r.season_id=? AND r.round_no<? AND w.state IN ('preparation','inWar','warEnded') "
            "ORDER BY r.round_no", (clan, season_id, before_round),
        ).fetchall()
        if [row["round_no"] for row in rows] != list(range(1, before_round)):
            return None
        return {row["round_no"]: war_view(connection, row, clan, at, lineups=True)
                for row in rows if row["state"] != "preparation"}

    async def scout_data(self, season_id, war_tag, opponent, player_tags, at):
        return await self._read(self._scout_data, season_id, war_tag, opponent, tags(player_tags), timestamp(at))

    @staticmethod
    def _scout_data(connection, season_id, war_tag, opponent, players, at):
        start = connection.execute(
            "SELECT MIN(w.preparation_at) FROM cwl_rounds r JOIN wars w ON w.war_tag=r.war_tag "
            "WHERE r.season_id=? AND r.round_no=1 AND w.type='CWL'", (season_id,),
        ).fetchone()[0]
        if start is None:
            return None

        family = {row["player_tag"] for row in family_accounts(connection)}
        family_players = tuple(tag for tag in players if tag in family)
        other_players = tuple(tag for tag in players if tag not in family)
        hits = defaultdict(list)
        for row in connection.execute(
            "SELECT player_tag,stars,army FROM cwl_scout_battles "
            f"WHERE player_tag IN ({placeholders(other_players)}) AND battle_at>=? AND battle_at<=? "
            "AND stars BETWEEN 0 AND 3 ORDER BY battle_at DESC,id DESC", (*other_players, start, at),
        ):
            hits[row["player_tag"]].append((row["stars"], row["army"]))
        if family_players:
            for row in connection.execute(
                "SELECT player.value AS tag,b.stars,army.value AS army FROM family_battles b "
                "JOIN battle_strings player ON player.id=b.account_string_id "
                "JOIN battle_strings mode ON mode.id=b.battle_type_id "
                "LEFT JOIN battle_strings army ON army.id=b.army_id "
                f"WHERE player.value IN ({placeholders(family_players)}) AND b.battle_at>=? AND b.battle_at<=? "
                "AND b.is_attack=1 AND UPPER(mode.value)='RANKED' AND b.stars BETWEEN 0 AND 3 "
                "ORDER BY b.battle_at DESC,b.id DESC", (*family_players, start, at),
            ):
                hits[row["tag"]].append((row["stars"], row["army"]))

        # Typed lineups are in map order. The stored leaf dictionary retains
        # the order in which the source first showed the lineup members.
        order = []
        record = connection.execute(
            "SELECT state_z FROM api_records WHERE source_kind='cwl_war' AND scope_id=?", (war_tag,),
        ).fetchone()
        if record is not None:
            paths, leaves = unpack(record[0])
            state = {path: leaves[str(index)][0] for index, path in enumerate(paths)
                     if str(index) in leaves and path.endswith("/tag")}
            side = "clan" if state.get("/clan/tag") == opponent else "opponent"
            prefix = f"/{side}/members/"
            order = [tag for path, tag in state.items() if path.startswith(prefix) and tag in players]
        return order, hits

    async def standing_scores(self, season_id):
        """Group participants and saved scores for every scheduled pairing."""
        return await self._read(self._standing_scores, season_id)

    @staticmethod
    def _standing_scores(connection, season_id):
        def clan(row):
            return {"tag": row["clan_tag"], "name": row["name"] or row["clan_tag"],
                    "badgeUrls": json.loads(row["badge_json"]) if row["badge_json"] else {}}

        clans = [clan(row) for row in connection.execute(
            "SELECT clan_tag,name,badge_json FROM cwl_clans WHERE season_id=? ORDER BY clan_tag", (season_id,))]
        rounds = defaultdict(list)
        for row in connection.execute(
                "SELECT r.round_no,w.state,w.team_size,w.start_at,"
                " a.clan_tag,a.name,a.badge_json,a.stars,a.destruction,"
                " b.clan_tag AS other_tag,b.name AS other_name,b.badge_json AS other_badge,"
                " b.stars AS other_stars,b.destruction AS other_destruction"
                " FROM cwl_rounds r LEFT JOIN wars w ON w.war_tag=r.war_tag AND w.type='CWL'"
                " LEFT JOIN war_sides a ON a.war_id=w.id AND a.side=0"
                " LEFT JOIN war_sides b ON b.war_id=w.id AND b.side=1"
                " WHERE r.season_id=? ORDER BY r.round_no,r.war_tag", (season_id,)):
            war = None
            if row["state"] == "preparation" and row["start_at"] is not None:
                war = {"state": row["state"], "start_at": row["start_at"]}
            elif row["state"] in ("inWar", "warEnded") and all(row[key] is not None for key in (
                    "team_size", "clan_tag", "other_tag", "stars", "destruction", "other_stars", "other_destruction")):
                own = {**clan(row), "stars": row["stars"], "destructionPercentage": row["destruction"]}
                other = clan({"clan_tag": row["other_tag"], "name": row["other_name"], "badge_json": row["other_badge"]})
                other.update(stars=row["other_stars"], destructionPercentage=row["other_destruction"])
                war = {"state": row["state"], "teamSize": row["team_size"], "clan": own, "opponent": other}
            rounds[row["round_no"]].append(war)
        return {"clans": clans, "rounds": dict(rounds)}

    # Names --------------------------------------------------------------------------------------

    async def cohort(self, clan, *, season=None, as_of=None):
        """The checked league group's signup roster, including players outside battle lineups."""
        return await self._read(self._cohort, clan_tags([clan])[0], season, timestamp(as_of))

    @staticmethod
    def _cohort(connection, clan, season, at):
        signal = war_signal(connection, 'cwl_group', clan, at)
        if signal['status'] != 'observed' or signal['last_outcome'] != 'ok':
            return None
        season_id = signal['observed'].get('season_id')
        row = connection.execute(
            'SELECT s.season_key FROM cwl_seasons s JOIN cwl_clans c ON c.season_id=s.id '
            'WHERE s.id=? AND c.clan_tag=?', (season_id, clan)).fetchone()
        if row is None or season is not None and season != row['season_key']:
            return None
        players = connection.execute(
            'SELECT player_tag FROM cwl_players WHERE season_id=? AND clan_tag=? ORDER BY player_tag',
            (season_id, clan)).fetchall()
        return {'player_tags': [player['player_tag'] for player in players],
                'season': row['season_key'], 'observed_at': signal['last_good_at']}

    async def account_names(self, clans, as_of=None):
        """Every name an account carried in a family clan's lineup, regular and league wars alike."""
        return await self._read(self._account_names, clan_tags(clans), timestamp(as_of))

    @staticmethod
    def _account_names(connection, clans, at):
        rows = [{"player_tag": row["player_tag"], "player_name": row["name"]} for row in connection.execute(
            "SELECT DISTINCT m.player_tag,m.name FROM war_members m JOIN war_sides s ON s.war_id=m.war_id "
            f"AND s.side=m.side JOIN wars w ON w.id=m.war_id WHERE s.clan_tag IN ({placeholders(clans)}) "
            "AND m.name IS NOT NULL AND w.first_seen_at<=? ORDER BY m.player_tag,m.name", (*clans, at))]

        signals = [war_signal(connection, kind, clan, at) for clan in clans
                   for kind in ("current_war", "war_log", "cwl_group")]
        coverage = envelope(signals, at=at)
        coverage["name_history_complete"] = False
        return {"rows": rows, "coverage": coverage}
