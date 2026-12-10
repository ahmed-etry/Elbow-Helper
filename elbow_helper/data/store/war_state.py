"""War sources queue on their schedule rows; only failed items keep a receipt."""

from collections import defaultdict
from datetime import datetime, timezone
import json

from elbow_helper.domain.cwl_season import SECOND, absence_cutoff

from . import FamilyStore
from .projections import canonical_json


# A finished item leaves its schedule row exactly as an unqueued one.
CLEAR = "active_run_id=NULL,ordinal=NULL,queue_status=NULL,started_at=NULL"
# Outcomes a source's status can record; a private log is never a success.
OUTCOMES = {"ok", "not_in_war", "private_log", "failed"}


def cwl_absence_checks(row):
    """Settled negative league group observations by UTC season month."""
    checks = json.loads(row["checkpoint_json"]).get("season_absences", {})
    # Older records kept only the latest successful observation.
    checked_at = row["last_success_at"]
    if checked_at is not None and json.loads(row["observed_json"]).get("state") == "notInWar":
        month = datetime.fromtimestamp(checked_at / SECOND, timezone.utc).strftime("%Y-%m")
        checks[month] = max(checks.get(month, 0), checked_at)
    return {key: at for key, at in checks.items() if at >= absence_cutoff(key)}


def cwl_season_absences(connection, clans, since):
    absent = defaultdict(dict)
    marks = ",".join("?" for _ in clans)
    for row in connection.execute(
        "SELECT scope_id,checkpoint_json,observed_json,last_success_at FROM war_collection_state "
        f"WHERE source_kind='cwl_group' AND scope_id IN ({marks})", clans,
    ):
        for key, checked_at in cwl_absence_checks(row).items():
            if key >= since:
                absent[key][row["scope_id"]] = checked_at
    return dict(absent)


def cwl_season_groups(connection, clans, since):
    seasons = defaultdict(dict)
    marks = ",".join("?" for _ in clans)
    for row in connection.execute(
        "SELECT s.season_key,s.first_seen_at,c.clan_tag,w.id,w.end_at,w.state "
        "FROM cwl_seasons s JOIN cwl_clans c ON c.season_id=s.id "
        "LEFT JOIN cwl_rounds r ON r.season_id=s.id AND r.round_no=7 "
        "LEFT JOIN wars w ON w.id=r.war_id AND w.type='CWL' AND EXISTS ("
        "SELECT 1 FROM war_sides side WHERE side.war_id=w.id AND side.clan_tag=c.clan_tag) "
        f"WHERE s.season_key>=? AND length(s.season_key)=7 AND c.clan_tag IN ({marks}) "
        "ORDER BY s.first_seen_at", (since, *clans),
    ):
        clan = seasons[row["season_key"]].setdefault(row["clan_tag"], {
            "found_at": row["first_seen_at"], "final_wars": {},
        })
        if row["id"] is not None:
            clan["final_wars"][row["id"]] = (row["end_at"], row["state"])
    return dict(seasons)


def enqueue(connection, run, ordinal, kind, scope, at):
    connection.execute(
        "INSERT INTO war_collection_state(source_kind,scope_id,next_due_at,active_run_id,ordinal,queue_status,started_at) "
        "VALUES (?,?,?,?,?,'pending',?) ON CONFLICT(source_kind,scope_id) DO UPDATE SET "
        "active_run_id=excluded.active_run_id,ordinal=excluded.ordinal,queue_status='pending',started_at=excluded.started_at",
        (kind, scope, at, run, ordinal, at))


def queue(connection, run, specs, at):
    for ordinal, (kind, scope) in enumerate(specs):
        enqueue(connection, run, ordinal, kind, scope, at)


def requested(connection, run, ordinal, at):
    connection.execute("UPDATE war_collection_state SET queue_status='running',started_at=? "
                       "WHERE active_run_id=? AND ordinal=? AND queue_status='pending'", (at, run, ordinal))


def queued(connection, run, ordinal, kind, scope):
    state = connection.execute(
        "SELECT * FROM war_collection_state WHERE source_kind=? AND scope_id=? AND active_run_id=? AND ordinal=?",
        (kind, scope, run, ordinal)).fetchone()
    if state is None:
        raise ValueError("war_source_not_queued")
    return state


def outcome(connection, run, state, status, at, *, error=None, response=None, count=None, written=0, complete=True,
            observed=None, label=None):
    """Close the item and record the check; `observed` replaces the last observation when given."""
    label = label or ("failed" if status == "failed" else "ok")
    if label not in OUTCOMES:
        raise ValueError("invalid_war_outcome")
    connection.execute(
        "UPDATE collection_runs SET attempted=attempted+1,succeeded=succeeded+?,empty=empty+?,failed=failed+?,"
        "rows_written=rows_written+? WHERE id=?",
        (status == "ok", status == "empty", status == "failed", written, run))
    success = label in {"ok", "not_in_war"}
    connection.execute(
        f"UPDATE war_collection_state SET {CLEAR},last_attempt_at=?,last_outcome=?,last_http_status=?,last_run_id=?,"
        "last_success_at=CASE WHEN ? THEN ? ELSE last_success_at END,observed_json=COALESCE(?,observed_json) "
        "WHERE source_kind=? AND scope_id=?",
        (at, label, response.status if response else None, run, success, at,
         canonical_json(observed) if observed is not None else None, state["source_kind"], state["scope_id"]))
    if status == "failed":
        connection.execute(
            "INSERT INTO collection_items(run_id,ordinal,source_kind,scope_id,status,started_at) "
            "VALUES (?,?,?,?,'failed',?)",
            (run, state["ordinal"], state["source_kind"], state["scope_id"], state["started_at"]))
        item = FamilyStore.item(connection, run, state["ordinal"])["id"]
        FamilyStore.outcome(connection, item, status, at, error=error, response=response,
                            count=count, written=written, complete=complete)


def finish(connection, run, at, *, interrupted=False):
    # Pending sources need no receipt: they stay due for the next pass.
    running = connection.execute("SELECT * FROM war_collection_state WHERE active_run_id=? AND queue_status='running'",
                                 (run,)).fetchall()
    for state in running:
        outcome(connection, run, state, "failed", at, error="interrupted" if interrupted else "unfinished", complete=False)
    pending = connection.execute("SELECT COUNT(*) FROM war_collection_state WHERE active_run_id=?", (run,)).fetchone()[0]
    connection.execute(f"UPDATE war_collection_state SET {CLEAR} WHERE active_run_id=?", (run,))
    connection.execute("UPDATE collection_runs SET skipped=skipped+? WHERE id=?", (pending, run))
    row = connection.execute("SELECT * FROM collection_runs WHERE id=?", (run,)).fetchone()
    ok, empty, failed, skipped = row["succeeded"], row["empty"], row["failed"], row["skipped"]
    status = ("interrupted" if interrupted else "partial" if failed + skipped and ok + empty else
              "failed" if failed + skipped else "empty" if not ok else "ok")
    connection.execute("UPDATE collection_runs SET finished_at=?,status=? WHERE id=?", (at, status, run))
    return {"status": status, "failed": failed, "succeeded": ok, "empty": empty}
