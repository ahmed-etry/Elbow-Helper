"""Schedules, automation claims, and roster cycle history."""

from __future__ import annotations

import sqlite3
import time

from elbow_helper.infrastructure.time import fixed_utc_offset_name

from ..models import Roster
from ..models import RosterCycle
from ..models import RosterCyclePage
from ..models import RosterMember
from ..models import RosterPost
from ..models import RosterSnapshot


class RosterCyclesMixin:
    def list_scheduled_rosters(self) -> list[Roster]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rosters WHERE schedule_enabled = 1 ORDER BY id"
            ).fetchall()
        return [Roster.from_row(dict(row)) for row in rows]

    def list_timed_rosters(self) -> list[Roster]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM rosters
                WHERE one_off_open_ts IS NOT NULL AND one_off_close_ts IS NOT NULL
                ORDER BY id
                """
            ).fetchall()
        return [Roster.from_row(dict(row)) for row in rows]

    def configure_schedule(
        self,
        roster_id: int,
        *,
        enabled: bool,
        timezone_name: str,
        open_day: str,
        open_time: str,
        close_day: str,
        close_time: str,
        reset_on_open: bool,
    ) -> Roster:
        fixed_timezone = fixed_utc_offset_name(timezone_name)
        if fixed_timezone is None:
            raise ValueError("Invalid schedule timezone.")
        return self.update_roster(
            roster_id,
            schedule_enabled=int(enabled),
            schedule_utc_offset=fixed_timezone,
            open_day=open_day,
            open_time=open_time,
            close_day=close_day,
            close_time=close_time,
            reset_on_open=int(reset_on_open),
        )

    def claim_automation_event(
        self,
        roster_id: int,
        cycle_key: str,
        event_key: str,
    ) -> bool:
        """Claim one scheduled action before it is sent to Discord."""
        with self.connect() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO roster_automation_events(
                    roster_id, cycle_key, event_key, claimed_ts
                ) VALUES (?, ?, ?, ?)
                """,
                (roster_id, cycle_key, event_key, int(time.time())),
            )
            conn.commit()
        return cursor.rowcount == 1

    def release_automation_event(
        self,
        roster_id: int,
        cycle_key: str,
        event_key: str,
    ) -> None:
        """Allow a failed Discord send to be retried on the next scheduler pass."""
        with self.connect() as conn:
            conn.execute(
                """
                DELETE FROM roster_automation_events
                WHERE roster_id = ? AND cycle_key = ? AND event_key = ?
                """,
                (roster_id, cycle_key, event_key),
            )
            conn.commit()

    @staticmethod
    def _start_cycle(
        conn: sqlite3.Connection, roster_id: int, cycle_key: str, now: int,
    ) -> tuple[int, int | None]:
        row = conn.execute("SELECT active_cycle_id FROM rosters WHERE id = ?", (roster_id,)).fetchone()
        if row is None:
            raise KeyError(roster_id)
        previous_cycle_id = int(row["active_cycle_id"]) if row["active_cycle_id"] else None
        conn.execute(
            """
            INSERT INTO roster_cycles(roster_id, cycle_key, opened_ts)
            VALUES (?, ?, ?)
            ON CONFLICT(roster_id, cycle_key) DO UPDATE SET
                opened_ts = excluded.opened_ts,
                closed_ts = NULL
            """,
            (roster_id, cycle_key, now),
        )
        cycle = conn.execute(
            "SELECT id FROM roster_cycles WHERE roster_id = ? AND cycle_key = ?",
            (roster_id, cycle_key),
        ).fetchone()
        cycle_id = int(cycle["id"])
        conn.execute(
            """
            UPDATE rosters
            SET active_cycle_id = ?, status = 'open', last_open_cycle_key = ?, last_close_cycle_key = NULL,
                updated_ts = ?
            WHERE id = ?
            """,
            (cycle_id, cycle_key, now, roster_id),
        )
        return cycle_id, previous_cycle_id

    def start_cycle(self, roster_id: int, cycle_key: str) -> tuple[Roster, int | None]:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _, previous_cycle_id = self._start_cycle(conn, roster_id, cycle_key, int(time.time()))
            conn.commit()
        roster = self.get_roster(roster_id)
        if roster is None:
            raise KeyError(roster_id)
        return roster, previous_cycle_id

    def start_scheduled_cycle(self, roster_id: int, cycle_key: str) -> tuple[Roster, int | None]:
        """Open a scheduled cycle and carry signups in the same transaction."""
        now = int(time.time())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM rosters WHERE id = ?", (roster_id,)).fetchone()
            roster = self._roster(row)
            if roster is None:
                raise KeyError(roster_id)
            if roster.last_open_cycle_key == cycle_key:
                return roster, roster.active_cycle_id
            cycle_id, previous_cycle_id = self._start_cycle(conn, roster_id, cycle_key, now)
            if not roster.reset_on_open and previous_cycle_id is not None:
                previous_members = conn.execute(
                    """SELECT * FROM roster_members WHERE roster_id = ? AND cycle_id = ?
                    ORDER BY townhall DESC, hero_sum DESC,
                             player_name COLLATE NOCASE, player_tag""",
                    (roster_id, previous_cycle_id),
                ).fetchall()
                by_member: dict[int, list[sqlite3.Row]] = {}
                for member in previous_members:
                    by_member.setdefault(member["discord_user_id"], []).append(member)
                # Preserve the existing member grouping and capacity order.
                carried = [member for accounts in by_member.values() for member in accounts]
                conn.executemany(
                    """INSERT OR IGNORE INTO roster_members(
                        roster_id, cycle_id, player_tag, discord_user_id, player_name,
                        clan_code, townhall, hero_sum, signed_up_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    ((roster_id, cycle_id, member["player_tag"], member["discord_user_id"],
                      member["player_name"], member["clan_code"], member["townhall"],
                      member["hero_sum"], now) for member in carried[:roster.max_members]),
                )
            opened = self._roster(conn.execute(
                "SELECT * FROM rosters WHERE id = ?", (roster_id,),
            ).fetchone())
            conn.commit()
        return opened, previous_cycle_id

    def close_cycle(self, roster_id: int, cycle_key: str | None = None) -> Roster:
        now = int(time.time())
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT active_cycle_id, last_open_cycle_key FROM rosters WHERE id = ?",
                (roster_id,),
            ).fetchone()
            if row is None:
                raise KeyError(roster_id)
            active_cycle_id = row["active_cycle_id"]
            if active_cycle_id:
                conn.execute(
                    "UPDATE roster_cycles SET closed_ts = ? WHERE id = ?",
                    (now, active_cycle_id),
                )
            close_key = cycle_key or row["last_open_cycle_key"]
            conn.execute(
                """
                UPDATE rosters SET status = 'closed', last_close_cycle_key = ?,
                    updated_ts = ? WHERE id = ?
                """,
                (close_key, now, roster_id),
            )
            conn.commit()
        roster = self.get_roster(roster_id)
        if roster is None:
            raise KeyError(roster_id)
        return roster

    def ensure_manual_cycle(self, roster_id: int) -> Roster:
        roster = self.get_roster(roster_id)
        if roster is None:
            raise KeyError(roster_id)
        if roster.active_cycle_id:
            return self.update_roster(roster_id, status="open")
        key = f"manual-{int(time.time())}"
        return self.start_cycle(roster_id, key)[0]

    def list_cycles(
        self, guild_id: int, roster_id: int, *, before_id: int | None = None,
        limit: int = 25,
    ) -> RosterCyclePage | None:
        """Page newest-created cycles, without inferring seasons from names."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Cycle page limit must be between 1 and 100")
        if before_id is not None and (type(before_id) is not int or before_id <= 0):
            raise ValueError("Cycle cursor must be a positive integer")
        with self.connect() as conn:
            conn.execute("BEGIN")
            if conn.execute(
                "SELECT 1 FROM rosters WHERE id = ? AND guild_id = ?", (roster_id, guild_id),
            ).fetchone() is None:
                return None
            rows = conn.execute(
                """SELECT * FROM roster_cycles WHERE roster_id = ?
                AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?""",
                (roster_id, before_id, before_id, limit + 1),
            ).fetchall()
        cycles = tuple(RosterCycle.from_row(dict(row)) for row in rows[:limit])
        return RosterCyclePage(cycles, cycles[-1].id if len(rows) > limit else None)

    def snapshot(
        self, guild_id: int, roster_id: int, cycle_id: int | None = None,
    ) -> RosterSnapshot | None:
        """Read an exact guild/roster/cycle in one SQLite read transaction.

        None selects the active cycle. An explicit missing/foreign cycle raises
        KeyError instead of silently falling back to another season's members.
        Discord source access remains the calling feature's responsibility.
        """
        with self.connect() as conn:
            conn.execute("BEGIN")
            row = conn.execute(
                "SELECT * FROM rosters WHERE id = ? AND guild_id = ?",
                (roster_id, guild_id),
            ).fetchone()
            roster = self._roster(row)
            if roster is None:
                return None
            selected_id = roster.active_cycle_id if cycle_id is None else cycle_id
            cycle = None
            members = ()
            if selected_id is not None:
                row = conn.execute(
                    "SELECT * FROM roster_cycles WHERE id = ? AND roster_id = ?",
                    (selected_id, roster_id),
                ).fetchone()
                if row is None:
                    raise KeyError(selected_id)
                cycle = RosterCycle.from_row(dict(row))
                members = tuple(RosterMember.from_row(dict(item)) for item in conn.execute(
                    """SELECT * FROM roster_members WHERE roster_id = ? AND cycle_id = ?
                    ORDER BY townhall DESC, hero_sum DESC,
                             player_name COLLATE NOCASE, player_tag""",
                    (roster_id, selected_id),
                ))
            posts = tuple(RosterPost.from_row(dict(item)) for item in conn.execute(
                "SELECT * FROM roster_posts WHERE roster_id = ? ORDER BY channel_id, message_id",
                (roster_id,),
            ))
            return RosterSnapshot(roster, cycle, members, posts, int(time.time()))
