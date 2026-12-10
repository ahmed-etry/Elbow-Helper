"""Shared CWL calendar rules.

One league a month, signed up and spun on days 1-11. A league's season key is
the month the collector stores for it (YYYY-MM); a key stored with a suffix,
such as June 2026's second league, is read as stored.
"""

from __future__ import annotations

from datetime import datetime, timezone

# A season key: the league's month, with an optional stored suffix.
SEASON_KEY = r"\d{4}-(0[1-9]|1[0-2])(-[a-z]+)?"
# One ASS or bonus scoring covers at most eight full seasons of a clan's wars.
SCORED_WARS_LIMIT = 56


class CwlWarSelectionError(ValueError):
    """Wars chosen for scoring that the scorer refuses: a wrong argument, not missing data."""


class CwlScoringSettingsMissing(ValueError):
    """Scoring needs settings the clan has not been given: missing setup. The message says which."""

    def __init__(self, message: str, details=()):
        super().__init__(message)
        self.details = tuple(details)


class CwlScoringIncomplete(ValueError):
    """The chosen wars' stored lineups or attacks are incomplete, so they cannot be scored."""


def is_cwl_window(reference: datetime | None = None) -> bool:
    """Return whether the UTC date is inside the normal CWL window."""
    current = reference or datetime.now(timezone.utc)
    return 1 <= current.astimezone(timezone.utc).day <= 11


def league_month_from_signup(opened_ts: int) -> str:
    """A signup cycle serves the league in the following month."""
    opened = datetime.fromtimestamp(opened_ts, timezone.utc)
    year, month = (opened.year + 1, 1) if opened.month == 12 else (opened.year, opened.month + 1)
    return f"{year:04d}-{month:02d}"
