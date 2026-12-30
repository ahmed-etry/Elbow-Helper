from __future__ import annotations

from elbow_helper.configuration.channels import (
    EXAMINATION_TICKET_CATEGORY, RECRUITMENT_TICKET_CATEGORY, SUPPORT_TICKET_CATEGORY,
)
from elbow_helper.configuration.tickets import PROMOTION_TICKET_TYPES, support_ticket_name

SCAN_RETRY_COUNT = 5
SCAN_RETRY_DELAY_SECONDS = 2.0
STARTUP_SCAN_DELAY_SECONDS = 1.5
TICKET_TOOL_ID = 557628352828014614

# These ticket sources can be reopened after the transcript is saved.
TICKET_CATEGORIES = {
    "open": SUPPORT_TICKET_CATEGORY,
    "panel": SUPPORT_TICKET_CATEGORY,
    "examination": EXAMINATION_TICKET_CATEGORY,
    "reactivation": RECRUITMENT_TICKET_CATEGORY,
    "recruitment": RECRUITMENT_TICKET_CATEGORY,
}

TICKET_TYPES = {
    "question": {
        "trigger": "will be with you soon to help you with your question",
        "emoji": "❓",
        "short": "question",
    },
    "alliance_member": {
        "trigger": "will help you get sorted with getting set up here",
        "emoji": "🏛",
        "short": "alliance",
    },
    "join_leadership": {
        "trigger": "thanks for interest in joining our leadership",
        "emoji": "👑",
        "short": "applicant",
    },
    "intern": {
        "trigger": "will be with you soon to assist you with the internship process",
        "emoji": "🤝",
        "short": "intern",
    },
    **PROMOTION_TICKET_TYPES,
    "helper_cwl": {
        "trigger": "thanks for reaching out about cwl assistance",
        "emoji": "🏅",
        "short": "helper",
    },
}

SUPPORT_TICKET_PREFIX = "🎫｜support-"
SUPPORT_TICKET_ORDER = (
    support_ticket_name(TICKET_TYPES["join_leadership"], ""),
    support_ticket_name(TICKET_TYPES["intern"], ""),
    support_ticket_name(TICKET_TYPES["helper_cwl"], ""),
    SUPPORT_TICKET_PREFIX,
    support_ticket_name(TICKET_TYPES["question"], ""),
    support_ticket_name(TICKET_TYPES["alliance_member"], ""),
)
