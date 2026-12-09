"""Retained snapshots of accounts waiting in accessible clan chats."""

from dataclasses import asdict, dataclass, field
import json

from elbow_helper.features.clan_transfers.queries import PendingTransferRequest


@dataclass(frozen=True)
class TransferReport:
    report_id: str
    guild_id: int
    observed_at: str
    omitted_inaccessible_count: int
    requests: tuple[PendingTransferRequest, ...]
    retained_bytes: int = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        size = len(json.dumps(self.storage_payload(), ensure_ascii=False).encode("utf-8"))
        object.__setattr__(self, "retained_bytes", size)

    def storage_payload(self):
        return {
            "report_id": self.report_id,
            "guild_id": self.guild_id,
            "observed_at": self.observed_at,
            "omitted_inaccessible_count": self.omitted_inaccessible_count,
            "requests": [asdict(row) for row in self.requests],
        }

    def manifest(self):
        return {
            "report_id": self.report_id if self.requests else None,
            "kind": "pending_transfer_requests",
            "observed_at": self.observed_at,
            "pending_request_count": len(self.requests),
            "omitted_inaccessible_count": self.omitted_inaccessible_count,
        }

    def page(self, *, offset=0, limit=25, clan_code=None, member_id=None):
        rows = [row for row in self.requests
                if (clan_code is None or row.clan_code == clan_code)
                and (member_id is None or row.member_id == member_id)]
        return {
            **self.manifest(), "matched_count": len(rows),
            "requests": [asdict(row) for row in rows[offset:offset + limit]],
            "next_offset": offset + limit if offset + limit < len(rows) else None,
        }
