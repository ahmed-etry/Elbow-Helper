"""CWL-local constants, routing maps, and command choice data."""

from __future__ import annotations

from elbow_helper.infrastructure.persistence.documents import Document


from discord import app_commands

from elbow_helper.configuration.clans import CLAN_CWL_ROLE_IDS
from elbow_helper.configuration.clans import CLAN_MEMBER_ROLE_IDS
from elbow_helper.configuration.clans import CLAN_NAMES
from elbow_helper.configuration.clans import CLAN_ORDER
from elbow_helper.configuration.clans import CLAN_TAGS

THREAD_STATE_FILE = Document("cwl_threads")
SCHEDULER_STATE_FILE = Document("cwl_reminders")
TRANSFER_STATE_FILE = Document("cwl_transfers")
ROUTER_STATE_FILE = Document("cwl_routing")
BONUS_CONFIG_FILE = Document("cwl_bonus_rules")

CWL_HQ_CHANNEL_ID = 1191331025666723941
CWL_THREAD_ARCHIVE_AFTER_DAYS = 3

TRANSFER_REMINDER_RETENTION_HOURS = 12

CWL_CLAN_CODES = tuple(code for code in CLAN_ORDER if code in CLAN_CWL_ROLE_IDS)
CWL_CLAN_NAMES = {code: CLAN_NAMES[code] for code in CWL_CLAN_CODES}
CWL_CLAN_TAGS = {code: CLAN_TAGS[code] for code in CWL_CLAN_CODES}
CLAN_NAME_TO_TAG = {CLAN_NAMES[code]: CLAN_TAGS[code] for code in CWL_CLAN_CODES}
CLAN_NAME_TO_CODE = {name: code for code, name in CWL_CLAN_NAMES.items()}

CLAN_CHOICES = [app_commands.Choice(name=code, value=code) for code in CWL_CLAN_CODES]
BONUS_CLAN_CHOICES = [app_commands.Choice(name="ALL", value="ALL"), *CLAN_CHOICES]
ROSTER_DEADLINE_MODES = [
    app_commands.Choice(name="Single deadline for all", value="single"),
    app_commands.Choice(name="Main deadline + extra time for some clans", value="preferred_delayed"),
]

CLAN_LINKS = {code: f"http://cprk.us/c/{CLAN_TAGS[code].lstrip('#')}" for code in CWL_CLAN_CODES}
WAR_SPECIALIST_ROLE_MENTION = f"<@&{CLAN_MEMBER_ROLE_IDS['BEX']}>"

BONUS_THREADS: dict[str, int] = {
    "BEH": 1323748083179196529,
    "BE4": 1323743840678576253,
    "BES": 1367563534266925096,
    "BE1": 1323752611370897418,
    "BEM": 1327718575435288656,
    "BEC": 1327702375930138746,
    "BEP": 1327713597375254594,
    "BEE": 1356459335110365335,
    "BEW": 1577478507133665421,
}

CLAN_DELTA_STAR_MULTIPLIERS = {
    0: 0.00,
    1: 0.80,
    2: 0.95,
    3: 1.00,
}
