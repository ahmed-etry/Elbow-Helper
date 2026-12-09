"""Destination channels and notification roles for family-clan transfers."""

from discord import app_commands

from elbow_helper.configuration.channels import CLAN_CHAT_CHANNELS, CLAN_CWL_DISCUSSION_CHANNELS
from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS
from elbow_helper.configuration.roles import ELDER_ROLE_ID

REQUEST_TTL_HOURS = 12
CWL_SEASON_TRANSFER_CLANS = frozenset({"BEP", "BEW"})

DESTINATIONS = {
    "BEH": (CLAN_CHAT_CHANNELS["BEH"], ELDER_ROLE_ID),
    "BE4": (CLAN_CHAT_CHANNELS["BE4"], ELDER_ROLE_ID),
    "BES": (CLAN_CHAT_CHANNELS["BES"], ELDER_ROLE_ID),
    "BE1": (CLAN_CHAT_CHANNELS["BE1"], ELDER_ROLE_ID),
    "BEM": (CLAN_CHAT_CHANNELS["BEM"], ELDER_ROLE_ID),
    "BEC": (CLAN_CHAT_CHANNELS["BEC"], ELDER_ROLE_ID),
    "BEE": (CLAN_CHAT_CHANNELS["BEE"], ELDER_ROLE_ID),
    "BEP": (1324125671093440532, CLAN_CWL_HELPER_ROLE_IDS["BEP"]),
    "BEW": (CLAN_CWL_DISCUSSION_CHANNELS["BEW"], CLAN_CWL_HELPER_ROLE_IDS["BEW"]),
}

CLAN_CHOICES = [app_commands.Choice(name=code, value=code) for code in DESTINATIONS]
