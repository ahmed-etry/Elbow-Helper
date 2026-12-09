"""Clan-data-local configuration."""

from __future__ import annotations

from elbow_helper.configuration.channels import CLAN_LEADERSHIP_CHANNELS
from elbow_helper.infrastructure.persistence.documents import Document

STATE_FILE = Document("clan_reporting")

WAR_CHART_FILENAME = "war_summary.png"
MISSING_ELDER_STICKY_BURIAL_MESSAGES = 3
MISSING_ELDER_STICKY_REPOST_COOLDOWN_SECONDS = 120.0

DISCORD_HTTP_RATE_LIMIT_RETRY_DELAYS_SECONDS = (1.0, 2.0, 5.0)
DISCORD_HTTP_MAX_RATE_LIMIT_RETRY_SECONDS = 30.0

CLANS = tuple(CLAN_LEADERSHIP_CHANNELS)
