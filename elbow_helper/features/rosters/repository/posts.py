"""Roster post layouts and Discord message registrations."""

from __future__ import annotations

import time
from typing import Iterable

from ..config import ROSTER_DISCORD_COLUMN_MAX_WIDTH
from ..config import ROSTER_DISCORD_COLUMN_MIN_WIDTH
from ..config import ROSTER_ORDER_TOWNHALL
from ..config import ROSTER_ORDER_WAR
from ..config import ROSTER_PLAYER_COLUMN_MAX_WIDTH
from ..config import ROSTER_PLAYER_COLUMN_MIN_WIDTH
from ..models import RosterLayout
from ..models import RosterPost


class RosterPostsMixin:
    def get_layout(self, roster_id: int) -> RosterLayout:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM roster_layouts WHERE roster_id = ?",
                (roster_id,),
            ).fetchone()
        return RosterLayout.from_row(dict(row)) if row else RosterLayout()

    def update_layout(
        self,
        roster_id: int,
        *,
        show_townhall: bool | None = None,
        show_discord: bool | None = None,
        show_clan: bool | None = None,
        player_width: int | None = None,
        discord_width: int | None = None,
        sort_order: str | None = None,
    ) -> RosterLayout:
        current = self.get_layout(roster_id)
        updated = RosterLayout(
            show_townhall=current.show_townhall if show_townhall is None else show_townhall,
            show_discord=current.show_discord if show_discord is None else show_discord,
            show_clan=current.show_clan if show_clan is None else show_clan,
            player_width=current.player_width if player_width is None else player_width,
            discord_width=current.discord_width if discord_width is None else discord_width,
            sort_order=current.sort_order if sort_order is None else sort_order,
        )
        if updated.sort_order not in (ROSTER_ORDER_TOWNHALL, ROSTER_ORDER_WAR):
            raise ValueError("Invalid roster order.")
        if not (
            ROSTER_PLAYER_COLUMN_MIN_WIDTH
            <= updated.player_width
            <= ROSTER_PLAYER_COLUMN_MAX_WIDTH
        ):
            raise ValueError("Invalid player column width.")
        if not (
            ROSTER_DISCORD_COLUMN_MIN_WIDTH
            <= updated.discord_width
            <= ROSTER_DISCORD_COLUMN_MAX_WIDTH
        ):
            raise ValueError("Invalid Discord column width.")
        with self.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM rosters WHERE id = ?",
                (roster_id,),
            ).fetchone()
            if exists is None:
                raise KeyError(roster_id)
            conn.execute(
                """
                INSERT INTO roster_layouts(
                    roster_id, show_townhall, show_discord, show_clan,
                    player_width, discord_width, sort_order
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(roster_id) DO UPDATE SET
                    show_townhall = excluded.show_townhall,
                    show_discord = excluded.show_discord,
                    show_clan = excluded.show_clan,
                    player_width = excluded.player_width,
                    discord_width = excluded.discord_width,
                    sort_order = excluded.sort_order
                """,
                (
                    roster_id,
                    int(updated.show_townhall),
                    int(updated.show_discord),
                    int(updated.show_clan),
                    updated.player_width,
                    updated.discord_width,
                    updated.sort_order,
                ),
            )
            conn.commit()
        return updated

    def list_posts(self, roster_id: int | None = None) -> list[RosterPost]:
        with self.connect() as conn:
            if roster_id is None:
                rows = conn.execute(
                    "SELECT * FROM roster_posts ORDER BY created_ts, message_id"
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM roster_posts
                    WHERE roster_id = ?
                    ORDER BY created_ts, message_id
                    """,
                    (roster_id,),
                ).fetchall()
        return [RosterPost.from_row(dict(row)) for row in rows]

    def add_post(self, roster_id: int, channel_id: int, message_id: int) -> RosterPost:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO roster_posts(roster_id, channel_id, message_id, created_ts)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    roster_id = excluded.roster_id,
                    channel_id = excluded.channel_id
                """,
                (roster_id, channel_id, message_id, int(time.time())),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM roster_posts WHERE message_id = ?",
                (message_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError("Roster post was not registered.")
        return RosterPost.from_row(dict(row))

    def remove_post(self, message_id: int) -> None:
        self.remove_posts((message_id,))

    def remove_posts(self, message_ids: Iterable[int]) -> None:
        ids = tuple(int(message_id) for message_id in message_ids)
        if not ids:
            return
        with self.connect() as conn:
            conn.executemany(
                "DELETE FROM roster_posts WHERE message_id = ?",
                ((message_id,) for message_id in ids),
            )
            conn.commit()

    def remove_posts_for_channel(self, channel_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM roster_posts WHERE channel_id = ?", (channel_id,))
            conn.commit()
