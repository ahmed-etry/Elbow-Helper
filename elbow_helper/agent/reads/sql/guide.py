"""Collect table and clan descriptions at process setup."""

from contextlib import closing
import sqlite3

from elbow_helper.configuration.clans import CLANS, CLAN_ORDER
from elbow_helper.configuration.channels import TRIAL_LIST, TICKETS_LOG

from elbow_helper.agent.reads.sql.catalogue import SOURCES


RECRUITMENT = (
    "Recruitment: read_recruitment_pipeline returns active trials, trial-end "
    "follow-ups and applicant reply reminders by ticket channel ID. "
    "These are current workflow records, not application/conversion totals. "
    f"Trial-list is channel {TRIAL_LIST}; saved ticket transcripts are in {TICKETS_LOG}. "
    "Combine these records with trial-list posts, ticket acceptance messages and "
    "transcripts by ticket/member ID before claiming placement or acceptance is missing. "
    "Recruitment Support concerns advertisements, not application ticket state. "
    "/accept admits the applicant and starts the trial. Trial-end follow-up asks "
    "whether the member will stay and requests feedback; wait for their reply, "
    "then /finalize and close with a transcript. It is not a new accept/decline stage. "
    "No active trial or missing reminder does not prove a trial never happened."
)


class DataGuide:
    def __init__(self, paths, sources=SOURCES):
        self.entries = []
        for source in sources:
            path = source.resolve(paths)
            if source.snapshot is None and not path.is_file():
                continue
            if source.state_name:
                self.entries.append((
                    source.level,
                    f"state.{source.state_name} [{source.level}]: {source.note}; doc TEXT",
                ))
                continue
            try:
                with closing(sqlite3.connect(
                    ":memory:" if source.snapshot else path.resolve().as_uri() + "?mode=ro", uri=True,
                )) as connection:
                    if source.snapshot:
                        tables = source.snapshot(paths, path, {table: level for table, level, _ in source.tables})
                        for table, (columns, _) in tables.items():
                            definition = ",".join(f'"{name}" {kind}' for name, kind in columns)
                            connection.execute(f'CREATE TABLE "{table}" ({definition})')
                    for table, level, note in source.tables:
                        columns = connection.execute(f"PRAGMA table_info(\"{table}\")").fetchall()
                        if columns:
                            self.entries.append((
                                level,
                                f"{source.alias}.{table} [{level}]: {note}\n"
                                + ",".join(_column(row, source.alias == "family") for row in columns
                                           if (table, row[1]) not in source.hidden_columns),
                            ))
            except sqlite3.Error:
                continue
        self.clans = "\n".join(
            f"{code}: {CLANS[code].name}, {CLANS[code].tag}, utility={CLANS[code].is_utility}, "
            f"member={CLANS[code].member_role_id}, war={CLANS[code].war_role_id}, "
            f"CWL={CLANS[code].cwl_role_id}, leadership={CLANS[code].leadership_role_id}"
            for code in CLAN_ORDER
        )


def _column(row, family=False):
    name, kind = row[1], row[2]
    unit = (
        " (Unix us UTC)" if family and kind.upper() == "INTEGER" and name.endswith("_at")
        else " (Unix s UTC)" if name.endswith("_ts")
        else " (ISO UTC)" if kind.upper() == "TEXT" and name.endswith(("_utc", "_at")) else ""
    )
    kind = "INT" if kind.upper() == "INTEGER" else kind
    primary = f" PK{row[5]}" if row[5] else ""
    return f"{name} {kind}{primary}{unit}"
