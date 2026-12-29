"""Ticket names and fields shared by intake, recruitment, hibernation and exams."""

import re

TICKET_BASE_PREFIX = "ticket-"
PLAY_STYLE_FIELD = "Play style"
ANSWER_START = "```\n"
ANSWER_END = "\n```"

TICKET_OPEN = "🚧"
TICKET_REACTIVATION = "🔗"
TICKET_DECLINED = "⛔"
TICKET_ON_TRIAL = "⏳"
TICKET_TRIAL_ENDED = "🤔"
TICKET_ACCEPTED = "✅"

TICKET_STATUS_ORDER = (
    TICKET_OPEN, TICKET_REACTIVATION, TICKET_DECLINED,
    TICKET_ON_TRIAL, TICKET_TRIAL_ENDED, TICKET_ACCEPTED,
)

PROMOTION_TICKET_TYPES = {
    "clan_promo": {
        "title": "Clan Promotion",
        "trigger": "will soon check with you regarding your clan promotion",
        "emoji": "🏡",
        "short": "promotion",
    },
    "elder_promo": {
        "title": "Elder Promotion",
        "trigger": "will soon check with you regarding your elder promotion",
        "emoji": "🪬",
        "short": "promotion",
    },
}


def recruitment_prefix(status: str) -> str:
    return f"{status}{TICKET_BASE_PREFIX}"


def support_ticket_name(details: dict[str, str], username: str) -> str:
    return f"{details['emoji']}｜{details['short']}-{username}"


def legacy_ticket_name(details: dict[str, str], username: str) -> str:
    """Keep the original username spelling rules for Ticket Tool channels."""
    suffix = re.sub(r"[^a-zA-Z0-9]", "-", username).strip("-").lower() or "user"
    return support_ticket_name(details, suffix)
