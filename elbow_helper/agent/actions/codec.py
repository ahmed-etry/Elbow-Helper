"""Bound JSON records written by action and scheduling stores."""

from __future__ import annotations

import json
from typing import Any


def encode_record(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    if len(encoded) > 100_000:
        raise ValueError("Action record is too large")
    return encoded


def outcome_reason(encoded: str | None) -> str | None:
    if not encoded:
        return None
    try:
        outcome = json.loads(encoded)
    except ValueError:
        return None
    reason = outcome.get("reason") if isinstance(outcome, dict) else None
    return reason if isinstance(reason, str) and reason else None
