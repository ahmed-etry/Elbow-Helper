"""Roster signups, account details, and role checks."""

from __future__ import annotations

import time
from typing import Iterable

from ..models import RosterMember


class RosterMembersMixin:
    def list_members(self, roster_id: int, cycle_id: int | None) -> list[RosterMember]:
        if cycle_id is None:
            return []
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT player_tag, discord_user_id, player_name, clan_code, townhall,
                       signed_up_ts, hero_sum
                FROM roster_members
                WHERE roster_id = ? AND cycle_id = ?
                ORDER BY townhall DESC, hero_sum DESC,
                         player_name COLLATE NOCASE, player_tag
                """,
                (roster_id, cycle_id),
            ).fetchall()
        return [RosterMember.from_row(dict(row)) for row in rows]

    def list_members_for_user(
        self,
        roster_ids: Iterable[int],
        discord_user_id: int,
    ) -> dict[int, list[RosterMember]]:
        ids = tuple(dict.fromkeys(int(roster_id) for roster_id in roster_ids))
        if not ids:
            return {}
        placeholders = ", ".join("?" for _ in ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT members.roster_id, members.player_tag,
                       members.discord_user_id, members.player_name,
                       members.clan_code, members.townhall,
                       members.signed_up_ts, members.hero_sum
                FROM roster_members AS members
                JOIN rosters AS rosters
                  ON rosters.id = members.roster_id
                 AND rosters.active_cycle_id = members.cycle_id
                WHERE members.roster_id IN ({placeholders})
                  AND members.discord_user_id = ?
                ORDER BY members.roster_id, members.townhall DESC,
                         members.hero_sum DESC,
                         members.player_name COLLATE NOCASE,
                         members.player_tag
                """,
                (*ids, discord_user_id),
            ).fetchall()
        result: dict[int, list[RosterMember]] = {}
        for row in rows:
            result.setdefault(int(row["roster_id"]), []).append(
                RosterMember.from_row(dict(row))
            )
        return result

    def refresh_member_snapshots(
        self,
        roster_id: int,
        cycle_id: int | None,
        accounts: dict[str, dict[str, object]],
    ) -> int:
        if cycle_id is None or not accounts:
            return 0
        updated = 0
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for player_tag, account in accounts.items():
                cursor = conn.execute(
                    """
                    UPDATE roster_members
                    SET player_name = ?,
                        clan_code = ?,
                        townhall = CASE WHEN ? > 0 THEN ? ELSE townhall END,
                        hero_sum = CASE WHEN ? > 0 THEN ? ELSE hero_sum END
                    WHERE roster_id = ? AND cycle_id = ? AND player_tag = ?
                    """,
                    (
                        str(account.get("player_name") or player_tag),
                        str(account.get("clan_code") or ""),
                        int(account.get("townhall") or 0),
                        int(account.get("townhall") or 0),
                        int(account.get("hero_sum") or 0),
                        int(account.get("hero_sum") or 0),
                        roster_id,
                        cycle_id,
                        player_tag,
                    ),
                )
                updated += int(cursor.rowcount)
            conn.commit()
        return updated

    def add_member_tags(
        self,
        roster_id: int,
        cycle_id: int,
        discord_user_id: int,
        accounts: list[dict[str, object]],
        max_members: int,
        min_townhall: int | None = None,
    ) -> tuple[tuple[str, ...], int]:
        now = int(time.time())
        added = []
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            count = int(conn.execute(
                "SELECT COUNT(*) FROM roster_members WHERE roster_id = ? AND cycle_id = ?",
                (roster_id, cycle_id),
            ).fetchone()[0])
            for account in accounts:
                if count >= max_members:
                    break
                if (
                    min_townhall is not None
                    and int(account.get("townhall") or 0) < min_townhall
                ):
                    continue
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO roster_members(
                        roster_id, cycle_id, player_tag, discord_user_id,
                        player_name, clan_code, townhall, hero_sum, signed_up_ts
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        roster_id,
                        cycle_id,
                        str(account["player_tag"]),
                        discord_user_id,
                        str(account["player_name"]),
                        str(account.get("clan_code") or ""),
                        int(account.get("townhall") or 0),
                        int(account.get("hero_sum") or 0),
                        now,
                    ),
                )
                if cursor.rowcount:
                    added.append(str(account["player_tag"]))
                    count += 1
            conn.commit()
        return tuple(added), count

    def remove_members(
        self,
        roster_id: int,
        cycle_id: int,
        *,
        discord_user_id: int,
        player_tags: list[str],
    ) -> int:
        return len(self.remove_member_tags(
            roster_id, cycle_id, discord_user_id=discord_user_id, player_tags=player_tags,
        ))

    def remove_member_tags(
        self,
        roster_id: int,
        cycle_id: int,
        *,
        discord_user_id: int,
        player_tags: list[str],
    ) -> tuple[str, ...]:
        if not player_tags:
            return ()
        placeholders = ", ".join("?" for _ in player_tags)
        with self.connect() as conn:
            cursor = conn.execute(
                f"""
                DELETE FROM roster_members
                WHERE roster_id = ? AND cycle_id = ? AND discord_user_id = ?
                    AND player_tag IN ({placeholders})
                RETURNING player_tag
                """,
                (roster_id, cycle_id, discord_user_id, *player_tags),
            )
            removed = {row[0] for row in cursor}
            conn.commit()
            return tuple(tag for tag in dict.fromkeys(player_tags) if tag in removed)

    def clear_members(self, roster_id: int, cycle_id: int | None) -> list[int]:
        if cycle_id is None:
            return []
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT discord_user_id FROM roster_members WHERE roster_id = ? AND cycle_id = ?",
                (roster_id, cycle_id),
            ).fetchall()
            conn.execute(
                "DELETE FROM roster_members WHERE roster_id = ? AND cycle_id = ?",
                (roster_id, cycle_id),
            )
            conn.commit()
        return [int(row["discord_user_id"]) for row in rows]

    def member_has_signup(self, roster_id: int, cycle_id: int | None, discord_user_id: int) -> bool:
        if cycle_id is None:
            return False
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM roster_members
                WHERE roster_id = ? AND cycle_id = ? AND discord_user_id = ?
                LIMIT 1
                """,
                (roster_id, cycle_id, discord_user_id),
            ).fetchone()
        return row is not None

    def role_still_needed(self, role_id: int, discord_user_id: int, *, excluding_roster_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM roster_members m
                JOIN rosters r ON r.id = m.roster_id AND r.active_cycle_id = m.cycle_id
                WHERE r.role_id = ? AND m.discord_user_id = ? AND r.id != ?
                LIMIT 1
                """,
                (role_id, discord_user_id, excluding_roster_id),
            ).fetchone()
        return row is not None

    def role_has_signup(self, role_id: int, discord_user_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM roster_members m
                JOIN rosters r ON r.id = m.roster_id AND r.active_cycle_id = m.cycle_id
                WHERE r.role_id = ? AND m.discord_user_id = ?
                LIMIT 1
                """,
                (role_id, discord_user_id),
            ).fetchone()
        return row is not None
