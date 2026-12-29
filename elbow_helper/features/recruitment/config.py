"""Recruitment-local settings and persisted file paths."""

from __future__ import annotations

from elbow_helper.configuration.roles import (
    APPLICANT_ROLE_ID, TRIAL_ROLE_ID,
)
from elbow_helper.configuration.tickets import (
    TICKET_BASE_PREFIX, TICKET_DECLINED, TICKET_ON_TRIAL, TICKET_OPEN, TICKET_TRIAL_ENDED,
    recruitment_prefix,
)


def managed_role_ids() -> frozenset[int]:
    return frozenset({APPLICANT_ROLE_ID, TRIAL_ROLE_ID})

TRIAL_DAYS_DEFAULT = 7
TRIAL_RESOLVED_REMINDER_RETENTION_HOURS = 12
TRIAL_ENDED_THUMBNAIL = "trial_puddle.webp"
REMINDER_HOURS = 18
APPLICANT_AI_CLEANUP_HOURS = 12
TICKET_CLOSE_DELAY_SECONDS = 24 * 60 * 60

TRIAL_TICKET_PREFIXES_START = [
    (recruitment_prefix(TICKET_OPEN), recruitment_prefix(TICKET_ON_TRIAL)),
]
TRIAL_TICKET_PREFIXES_END = [
    (recruitment_prefix(TICKET_ON_TRIAL), recruitment_prefix(TICKET_TRIAL_ENDED)),
]
DECLINED_TICKET_PREFIXES = [
    (recruitment_prefix(status), recruitment_prefix(TICKET_DECLINED))
    for status in (TICKET_OPEN, TICKET_ON_TRIAL, TICKET_TRIAL_ENDED)
] + [(TICKET_BASE_PREFIX, recruitment_prefix(TICKET_DECLINED))]
