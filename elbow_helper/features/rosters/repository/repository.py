"""SQLite repository for roster definitions, cycles, and account signups."""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
import sqlite3
import time

from elbow_helper.infrastructure.persistence import sqlite_connection

from ..config import DB_PATH
from ..models import Roster
from .cycles import RosterCyclesMixin
from .members import RosterMembersMixin
from .migrations import initialize_roster_schema
from .posts import RosterPostsMixin


SQLITE_BUSY_TIMEOUT_SECONDS = 30.0


class RosterRepository(RosterCyclesMixin, RosterMembersMixin, RosterPostsMixin):
    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self._init_db()

    def connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return sqlite_connection(
            self.path,
            timeout_seconds=SQLITE_BUSY_TIMEOUT_SECONDS,
            busy_timeout_ms=int(SQLITE_BUSY_TIMEOUT_SECONDS * 1_000),
        )

    def _init_db(self) -> None:
        with self.connect() as conn:
            initialize_roster_schema(conn)

    @staticmethod
    def _roster(row: sqlite3.Row | None) -> Roster | None:
        return Roster.from_row(dict(row)) if row else None

    def create_roster(
        self,
        *,
        guild_id: int,
        name: str,
        clan_code: str,
        role_id: int | None,
        max_members: int,
        min_townhall: int | None = None,
    ) -> Roster:
        now = int(time.time())
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO rosters(
                    guild_id, name, clan_code, role_id, max_members, min_townhall,
                    created_ts, updated_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    name,
                    clan_code,
                    role_id,
                    max_members,
                    min_townhall,
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM rosters WHERE id = ?", (cursor.lastrowid,)).fetchone()
        roster = self._roster(row)
        if roster is None:
            raise RuntimeError("Roster was not created.")
        return roster

    def clone_roster(
        self,
        source_roster_id: int,
        *,
        name: str,
        clan_code: str | None = None,
        role_id: int | None = None,
        max_members: int | None = None,
        min_townhall: int | None = None,
    ) -> Roster:
        """Copy reusable settings without carrying over live roster state."""
        now = int(time.time())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            source = conn.execute(
                "SELECT * FROM rosters WHERE id = ?",
                (source_roster_id,),
            ).fetchone()
            if source is None:
                conn.rollback()
                raise KeyError(source_roster_id)
            copied_minimum = (
                source["min_townhall"]
                if min_townhall is None
                else (min_townhall or None)
            )
            cursor = conn.execute(
                """
                INSERT INTO rosters(
                    guild_id, name, clan_code, role_id, max_members, min_townhall,
                    buttons_hidden, status, schedule_enabled, schedule_utc_offset,
                    open_day, open_time, close_day, close_time, reset_on_open,
                    created_ts, updated_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'closed', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source["guild_id"],
                    name,
                    clan_code if clan_code is not None else source["clan_code"],
                    role_id if role_id is not None else source["role_id"],
                    max_members if max_members is not None else source["max_members"],
                    copied_minimum,
                    source["buttons_hidden"],
                    source["schedule_enabled"],
                    source["schedule_utc_offset"],
                    source["open_day"],
                    source["open_time"],
                    source["close_day"],
                    source["close_time"],
                    source["reset_on_open"],
                    now,
                    now,
                ),
            )
            clone_id = int(cursor.lastrowid)
            conn.execute(
                """
                INSERT INTO roster_layouts(
                    roster_id, show_townhall, show_discord, show_clan,
                    player_width, discord_width, sort_order
                )
                SELECT ?, show_townhall, show_discord, show_clan,
                       player_width, discord_width, sort_order
                FROM roster_layouts
                WHERE roster_id = ?
                """,
                (clone_id, source_roster_id),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM rosters WHERE id = ?",
                (clone_id,),
            ).fetchone()
        roster = self._roster(row)
        if roster is None:
            raise RuntimeError("Roster was not cloned.")
        return roster

    def get_roster(self, roster_id: int) -> Roster | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM rosters WHERE id = ?", (roster_id,)).fetchone()
        return self._roster(row)

    def list_rosters(self, guild_id: int) -> list[Roster]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rosters WHERE guild_id = ? ORDER BY name COLLATE NOCASE",
                (guild_id,),
            ).fetchall()
        return [Roster.from_row(dict(row)) for row in rows]

    def list_all_rosters(self) -> list[Roster]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rosters ORDER BY guild_id, name COLLATE NOCASE, id"
            ).fetchall()
        return [Roster.from_row(dict(row)) for row in rows]

    def update_roster(self, roster_id: int, **values: object) -> Roster:
        allowed = {
            "name", "clan_code", "role_id", "max_members", "min_townhall",
            "buttons_hidden", "status",
            "schedule_enabled", "schedule_utc_offset",
            "open_day", "open_time", "close_day", "close_time", "reset_on_open",
            "one_off_open_ts", "one_off_close_ts",
            "active_cycle_id", "last_open_cycle_key", "last_close_cycle_key",
        }
        changes = {key: value for key, value in values.items() if key in allowed}
        if not changes:
            roster = self.get_roster(roster_id)
            if roster is None:
                raise KeyError(roster_id)
            return roster
        changes["updated_ts"] = int(time.time())
        assignments = ", ".join(f"{key} = ?" for key in changes)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE rosters SET {assignments} WHERE id = ?",
                (*changes.values(), roster_id),
            )
            conn.commit()
        roster = self.get_roster(roster_id)
        if roster is None:
            raise KeyError(roster_id)
        return roster

    def delete_roster(self, roster_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM rosters WHERE id = ?", (roster_id,))
            conn.commit()
