"""Reconstruct typed report data within its guild boundary."""

from typing import Any
from elbow_helper.features.clan_reporting.queries import (
    MissingElderRow, MissingElderSnapshot,
)
from elbow_helper.features.cwl.queries import (
    CwlClanSeasonSummary,
    CwlPerformanceRow,
    CwlPerformanceSnapshot,
)
from elbow_helper.features.clan_transfers.queries import PendingTransferRequest
from elbow_helper.agent.features.clan_reporting.report import MissingElderReport
from elbow_helper.agent.features.cwl.report import CwlPerformanceReport
from elbow_helper.agent.features.clan_transfers.report import TransferReport
from .guild_boundary import require_guild


def decode_missing_elder(row: dict[str, Any], guild_id: int) -> Any:
    require_guild(row, guild_id, "Missing Elder report")
    value = row["snapshot"]
    return MissingElderReport(
        row["report_id"], row["guild_id"],
        tuple(row["source_channel_ids"]),
        tuple(row["omitted_inaccessible_clan_codes"]),
        MissingElderSnapshot(
            observed_at=value["observed_at"],
            selected_clan_codes=tuple(value["selected_clan_codes"]),
            skipped_invalid_row_count=value["skipped_invalid_row_count"],
            rows=tuple(MissingElderRow(**item) for item in value["rows"]),
        ),
    )


def decode_cwl_performance(row: dict[str, Any], guild_id: int) -> Any:
    require_guild(row, guild_id, "CWL performance report")
    value = row["snapshot"]
    return CwlPerformanceReport(
        row["report_id"], row["guild_id"], CwlPerformanceSnapshot(
            value["observed_at"], value["history_limit"],
            tuple(value["seasons"]),
            tuple(CwlClanSeasonSummary(**item)
                  for item in value["clan_seasons"]),
            tuple(CwlPerformanceRow(**item) for item in value["rows"]),
        ),
    )


def decode_pending_transfer_requests(row: dict[str, Any], guild_id: int) -> Any:
    require_guild(row, guild_id, "Pending transfer report")
    return TransferReport(
        row["report_id"], row["guild_id"], row["observed_at"],
        row["omitted_inaccessible_count"],
        tuple(PendingTransferRequest(**request) for request in row["requests"]),
    )
