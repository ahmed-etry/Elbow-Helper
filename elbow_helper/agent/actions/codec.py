"""Bound JSON records written by action and scheduling stores."""

from __future__ import annotations

import json
from typing import Any


def encode_record(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    if len(encoded) > 100_000:
        raise ValueError("Action record is too large")
    return encoded


def _outcome(encoded: str | None) -> dict:
    if not encoded:
        return {}
    try:
        outcome = json.loads(encoded)
    except ValueError:
        return {}
    return outcome if isinstance(outcome, dict) else {}


def outcome_reason(encoded: str | None) -> str | None:
    reason = _outcome(encoded).get("reason")
    return reason if isinstance(reason, str) and reason else None


def outcome_result(encoded: str | None) -> dict:
    """What the change made or touched, such as the channel it opened."""
    result = _outcome(encoded).get("result")
    return result if isinstance(result, dict) else {}
