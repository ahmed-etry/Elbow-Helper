"""Read the accounts currently waiting for a transfer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .state import expiry


@dataclass(frozen=True)
class PendingTransferRequest:
    clan_code: str
    member_id: int
    player_tag: str
    player_name: str
    townhall: int
    created_at: str
    expires_at: str


class ClanTransferQueries:
    def __init__(self, state, *, clock):
        self._state = state
        self._clock = clock

    def pending(self, clan_codes):
        now = self._clock()
        clans = self._state()["clans"]
        rows = [
            PendingTransferRequest(
                code, row["user_id"], row["player_tag"], row["player_name"], row["townhall"],
                row["created_at"], expires.isoformat(),
            )
            for code in clan_codes for row in clans[code]["pending"]
            if (expires := expiry(row)) > now
        ]
        rows.sort(key=lambda row: (datetime.fromisoformat(row.created_at), row.clan_code, row.player_tag))
        return now.isoformat(), tuple(rows)
