"""Fixed text shown by the agent."""

import re

from discord.utils import escape_markdown

FAILURE_MESSAGE = "I couldn't finish that right now. Try again in a moment."
OUT_OF_CREDIT_MESSAGE = "I'm out of juice right now, so I can't answer."
AI_NOTICE = "-# Elbow Helper is AI and runs on pocket change. **It can and will be wrong**; don't bet your ores on it."
AI_BANTER_NOTICE = "-# Elbow Helper is AI and runs on pocket change. **It can and will be wrong**; good luck telling it that."
AGENT_PLAN_UNFINISHED = "I couldn't finish that request."
ACTION_NOT_PREPARED = "I couldn't prepare that change for confirmation."
AGENT_RESEARCH_UNFINISHED = "I couldn't finish checking everything."
AGENT_ANSWER_UNFINISHED = "I couldn't finish writing that answer."
AGENT_DAILY_LIMIT = "You've hit the daily limit. Try again in {n} h."
AGENT_SHARED_DAILY_LIMIT = "I'm tapped out for today. Try again in {n} h."
ACTION_STANDING_SAVE = "{kind}: {request}"
ACTION_STANDING_DESTINATION = "Send results to {channel}."
ACTION_STANDING_POST_DESTINATION = "Post in {channel}."
ACTION_STANDING_POST_PING = "Post in {channel} and ping {members}."
ACTION_STANDING_DM_DESTINATION = "DM {members}."
ACTION_STANDING_DM_SELF = "Send results to your DMs."
ACTION_STANDING_DM_PAUSED = (
    "{kind} paused because I couldn't DM you. Open your DMs from this server "
    "and ask me to resume it."
)
ACTION_STANDING_TIME = "Next runs: {times}."
ACTION_STANDING_SCOPE = "Allowed changes:"
ACTION_STANDING_ACTION = "{action}. Up to {targets} {target_word} per run."
ACTION_STANDING_FIXED = "Same every run: {values}."
ACTION_STANDING_NO_CHANGES = "Allowed changes: none."
ACTION_STANDING_WATCHER = "Alert when: {condition}. {repeat}"
ACTION_STANDING_REPEAT = "Keep watching after an alert."
ACTION_STANDING_ONCE = "Stop after the first alert."
ACTION_STANDING_MANAGE = "{operation} the {kind}: {request}"
ACTION_STANDING_REQUEST_NAME = "Saved request"
ACTION_STANDING_REMINDER_NAME = "Reminder"
ACTION_STANDING_WATCHER_NAME = "Watcher"
ACTION_STANDING_REQUEST_NOUN = "saved request"
ACTION_STANDING_REMINDER_NOUN = "reminder"
ACTION_STANDING_WATCHER_NOUN = "watcher"
ACTION_STANDING_SAVE_LABELS = {
    "request": "Schedule request",
    "watcher": "Set up watcher",
    "reminder": "Set reminder",
}
ACTION_STANDING_MANAGE_LABELS = {
    "request": "Change saved request",
    "watcher": "Change watcher",
    "reminder": "Change reminder",
}
ACTION_STANDING_OPERATIONS = {"pause": "Pause", "resume": "Resume", "cancel": "Cancel"}
ACTION_STANDING_TARGET_ONE = "target"
ACTION_STANDING_TARGET_MANY = "targets"
ACTION_STANDING_ACCESS_PAUSED = "{kind} paused because you or I lost access here. Ask me to resume it once that's sorted."
ACTION_STANDING_INTERRUPTED = "{kind} paused after an interrupted run. Ask me to resume it."
ACTION_STANDING_RUN_FAILED = "{kind} paused because this run could not finish. Ask me to resume it."
ACTION_STANDING_AI_UNAVAILABLE = "{kind} skipped: I couldn't reach the AI service. I'll try again at the next run."
LONG_REPLY_FILENAME = "Elbow Helper.txt"
SPREADSHEET_FILENAME_STEM = "spreadsheet"
CHART_FILENAME_SUFFIX = "-graph.png"

ACTION_PRIVATE_NOTE = "Result is ready. Open it privately below."
ACTION_PRIVATE_ANSWER = "Not everyone here can see the info behind this, so only you can open it."
ACTION_PRIVATE_BUTTON = "View result"
ACTION_PRIVATE_SELECT = "Choose a result"
ACTION_EMPTY = "No results for that."
ACTION_UNAVAILABLE = "I couldn't run that command."
ACTION_RESULT_EXPIRED = "That result has expired. Ask me again."
ACTION_RESULT_OWNER = "Only the member who asked can open this result."

ACTION_PREVIEW_HEADER = "Confirm these changes:"
ACTION_CONFIRM_TITLE = "Confirm {count} {unit}"
ACTION_CONFIRM_FOOTER = "Only {name} can confirm · expires in {minutes} min"
ACTION_CONFIRM_DONE = "Done"
ACTION_CONFIRM_PARTLY_DONE = "Partly done"
ACTION_PREVIEW_DETAILS_HIDDEN = "Details are hidden in this channel."
ACTION_PREVIEW_DETAILS_BUTTON = "Show details"
ACTION_CONFIRM_BUTTON = "Confirm"
ACTION_CANCEL_BUTTON = "Cancel"
ACTION_CANCELLED = "Cancelled"
ACTION_PREVIEW_EXPIRED = "This preview has expired. Ask me again."
ACTION_PREVIEW_REPLACED = "This request was updated. Use the newer Confirm card."
ACTION_PREVIEW_OWNER ="Only the member who asked can confirm this."
ACTION_PREVIEW_USED = "This was already confirmed or cancelled."
ACTION_RUN_PARTIAL = "Done: {finished}.\nNot done: {labels}."
ACTION_RUN_NOT_DONE = "Not done: {labels}."
ACTION_RUN_NONE = "Nothing changed. Not done: {labels}."
ACTION_RUN_UNCONFIRMED = "Couldn't confirm: {labels}. Check before asking me to retry."
ACTION_RUN_PERMISSION = "I'm missing the {permission} permission for: {labels}."
ACTION_RUN_RESTARTED = "I restarted before finishing these changes."
ACTION_PREVIEW_SUMMARY = "{index}. {name}: {count} {unit}"
ACTION_PREVIEW_UNIT_ONE = "change"
ACTION_PREVIEW_UNIT_MANY = "changes"
ACTION_CANNOT_UNDO = "This can't be undone."

# Only fixed phrases reach Discord. Never echo search terms, names, IDs or SQL.
_LOOKUPS = {
    "read_current_war": "Checking current wars",
    "read_cwl_results": "Checking CWL results",
    "read_cwl_performance": "Checking CWL performance",
    "cwl_bonus_scores": "Checking CWL bonus scores",
    "cwl_bonus": "Checking CWL bonuses",
    "read_my_cwl_placement": "Checking CWL placements",
    "read_my_cwl_channels": "Finding CWL channels",
    "read_cwl_threads": "Finding CWL discussions",
    "cwl_roster": "Checking CWL rosters",
    "roster_export": "Preparing the roster export",
    "read_cohort_leagues": "Checking ranked leagues",
    "read_donation_history": "Checking donations",
    "read_clan_rosters": "Checking clan rosters",
    "read_membership_history": "Checking clan membership history",
    "read_clan_health_settings": "Checking clan activity requirements",
    "health_player": "Checking player activity",
    "health_clan": "Checking clan activity",
    "health_settings": "Checking clan health settings",
    "check_clash_api": "Checking the Clash API",
    "read_member_accounts": "Finding accounts",
    "read_linked_accounts": "Finding linked accounts",
    "read_missing_elder_accounts": "Checking missing Elder ranks",
    "find_discord_members": "Finding members",
    "read_discord_members": "Checking member profiles",
    "read_member_cohort": "Finding members",
    "read_member_history": "Checking server joins and leaves",
    "read_member_lifecycle": "Checking new member activity",
    "find_discord_roles": "Finding roles",
    "read_discord_access": "Checking channel permissions",
    "read_discord_role_change_preview": "Checking role changes",
    "read_role_connections": "Checking automatic role changes",
    "find_discord_channels": "Finding channels",
    "find_discord_threads": "Finding threads",
    "read_message_context": "Reading the original message",
    "read_conversation_evidence": "Reading messages",
    "read_conversation_history": "Reading earlier replies",
    "continue_discord_research_job": "Continuing the search",
    "read_discord_research_job": "Reading search results",
    "read_discord_research_jobs": "Checking search progress",
    "list_discord_research_jobs": "Checking past searches",
    "read_recruitment_pipeline": "Checking recruitment",
    "read_active_recruitment_trials": "Checking active trials",
    "read_promotion_cases": "Checking promotion requests",
    "read_accessible_examination_cases": "Checking promotion exams",
    "read_promotion_review": "Reading the promotion review",
    "read_examiner_roster": "Checking examiner availability",
    "read_my_examiner_profile": "Checking the examiner profile",
    "read_hibernation": "Checking hibernation dates",
    "read_active_hibernation": "Checking active hibernations",
    "read_pending_transfer_requests": "Checking pending transfers",
    "read_accessible_support_tickets": "Checking support tickets",
    "read_member_achievements": "Checking achievement progress",
    "read_achievement_economy_rules": "Checking achievement rewards",
    "read_member_inventory": "Checking coins and raffle tickets",
    "read_event_schedule": "Checking the event schedule",
    "read_discord_audit_log": "Checking the audit log",
    "search_approved_knowledge": "Reading my notes",
    "search_web": "Checking the web",
    "read_bot_command_help": "Reading command help",
    "search_bot_code": "Reading my code",
    "read_bot_code": "Reading my code",
    "find_bot_files": "Finding source files",
    "list_supported_attachments": "Checking attachments",
    "import_csv_attachment": "Reading the CSV",
    "import_xlsx_attachment": "Reading the spreadsheet",
    "import_text_attachment": "Reading the text file",
    "find_agent_files": "Finding earlier files",
    "prepare_spreadsheet": "Making the spreadsheet",
    "prepare_chart": "Drawing the graph",
    "read_saved_report": "Reading the saved report",
    "read_discord_poll": "Checking poll votes",
    "read_agent_action_log": "Checking past changes",
    "list_standing_rules": "Checking saved instructions",
}

# The same filters describe both a fresh lookup and a saved page of it.
_REPORT_TOPICS = {
    "achievement_progress": "read_member_achievements", "active_hibernation": "read_active_hibernation",
    "active_recruitment_trials": "read_active_recruitment_trials", "csv_import": "import_csv_attachment",
    "cwl_performance": "read_cwl_performance", "discord_research": "read_discord_research_job",
    "event_schedule": "read_event_schedule", "examination_case_status": "read_accessible_examination_cases",
    "member_lifecycle": "read_member_lifecycle", "missing_elder": "read_missing_elder_accounts",
    "pending_transfer_requests": "read_pending_transfer_requests", "support_ticket_inventory": "read_accessible_support_tickets",
    "text_import": "import_text_attachment", "xlsx_import": "import_xlsx_attachment",
}

# First matching option wins, so a specific metric takes precedence over its category.
_OPTIONS = {
    "read_cwl_results": {"metric": {
        "signup_pool": "CWL signups", "assigned_rosters": "CWL rosters", "performance": "CWL performance",
        "participation": "CWL participation", "ass": "CWL ASS scores", "mega_ass": "Mega ASS scores",
        "bonus": "CWL bonus scores", "league": "CWL leagues"}},
    "read_current_war": {"include_attacks": {True: "current war attacks"},
                         "include_roster": {True: "current war lineups"}},
    "read_donation_history": {"by_month": {True: "monthly donations"}, "unit": {"member": "donations by member"}},
    "read_clan_rosters": {"sort": {"war_stars": "war stars", "donations": "donations", "town_hall": "Town Hall levels"},
                          "basis": {"seasonal_cwl": "CWL rosters", "current_in_game": "in-game rosters",
                                    "community": "clan assignments"}},
    "read_member_cohort": {"include_activity": {True: "member activity"}, "basis": {
        "joined_discord": "server join dates", "role_holders": "members with matching roles",
        "accepted_recruitment": "accepted applicants", "clan_rosters": "clan rosters"}},
    "read_member_accounts": {"include_history": {True: "account history"}, "include_roles": {True: "member roles"},
                             "include_profile": {True: "member profiles"}, "include_standing": {True: "player stats"}},
    "read_recruitment_pipeline": {"stage": {
        "tickets": "recruitment tickets", "requester_tickets": "recruitment tickets",
        "active_trials": "active trials", "trial_followups": "trial follow-ups",
        "ticket_reminders": "ticket reminders", "lifecycle": "membership history",
        "ticket_evidence": "ticket messages", "acceptance_history": "past acceptances", "ticket_log": "ticket history"}},
    "read_promotion_cases": {"case_type": {"clan_promo": "clan promotions", "elder_promo": "Elder promotions"},
                             "include_review": {True: "promotion reviews"}},
    "read_promotion_review": {"view": {"availability": "examiner availability"}},
    "read_hibernation": {"include_activity": {True: "activity during hibernation"},
                         "sort": {"oldest_server_join": "server join dates", "longest_hibernating": "time in hibernation"}},
    "read_clan_health_settings": {"block": {"war": "war requirements", "raids": "raid requirements",
                                            "clan_games": "Clan Games requirements"}},
    "read_discord_members": {"include_roles": {True: "member roles"}},
    "read_discord_role_change_preview": {"operation": {"add": "roles to add", "remove": "roles to remove"}},
    "read_discord_audit_log": {"action_type": {
        "member_role_update": "member role changes", "message_delete": "deleted messages",
        "message_bulk_delete": "deleted messages", "ban": "server bans", "unban": "lifted bans",
        "kick": "member removals", "channel_update": "channel changes", "role_update": "role changes"}},
    "read_member_achievements": {"status": {"completed": "completed achievements", "in_progress": "unfinished achievements"}},
    "read_event_schedule": {"phase": {"live": "live events", "upcoming": "upcoming events", "ended": "past events",
                                      "expired": "expired events", "disabled": "disabled events"},
                            "event_type": {"counter": "event counters", "recurring": "recurring events",
                                           "one-time": "one-time events"}},
    "list_standing_rules": {"kind": {"request": "saved requests", "watcher": "saved watchers", "reminder": "reminders"}},
    "read_member_lifecycle": {"overdue_only": {True: "overdue applicants"}},
    "read_active_recruitment_trials": {"timing_status": {"due": "trials due for review"}},
}

_PROFILE_FIELDS = {
    "heroequipment": "hero equipment", "heroes": "hero levels", "troops": "troop levels",
    "spells": "spell levels", "pets": "pet levels", "leaguetier": "ranked leagues",
    "warleague": "CWL leagues", "warstars": "war stars", "donations": "donations",
    "donationsreceived": "donations received", "trophies": "trophies", "townhalllevel": "Town Hall levels",
    "achievements": "achievements", "memberlist": "clan rosters", "clan": "clan membership",
}
_CLASH = {
    "clan": "clan profiles", "current_war": "current wars", "cwl_group": "CWL groups",
    "cwl_war": "CWL wars", "war_log": "war history", "capital_raids": "Raid Weekends",
    "player": "player profiles", "battle_log": "battle history", "clan_search": "matching clans",
}

# Prefer the subject of a query over supporting joins for names, tags and dates.
_TABLE_TOPICS = {
    "cwl_attacks": "CWL attacks", "cwl_scout_battles": "CWL opponents' ranked attacks",
    "war_attacks": "war attacks", "account_months": "monthly war participation",
    "account_wars": "war participation", "war_members": "war lineups", "war_sides": "war results",
    "cwl_players": "CWL rosters", "cwl_rounds": "CWL rounds", "cwl_clans": "CWL groups",
    "cwl_log_summaries": "CWL results", "cwl_seasons": "CWL seasons", "wars": "war history",
    "raid_member_lines": "Raid Weekend participation", "old_raid_weekends": "Raid Weekend history",
    "donation_snapshots": "donation history", "hero_equipment": "hero equipment",
    "player_items": "player upgrades", "item_catalog": "game items", "player_ranked_references": "ranked leagues",
    "battle_log_coverage": "battle log gaps", "family_battles": "battle history",
    "battle_strings": "battle details", "battle_changes": "battle history",
    "roster_members": "roster signups", "roster_cycles": "roster dates", "rosters": "rosters",
    "roster_layouts": "roster layouts", "roster_automation_events": "roster schedules",
    "support_events": "support ticket history", "recruitment_events": "recruitment history",
    "lifecycle_events": "server joins and leaves", "examination_events": "promotion exams",
    "hibernation_events": "hibernation history", "transfers_events": "transfer history",
    "member_last_messages": "recent messages", "member_commands": "command permissions",
    "role_connections": "automatic role changes", "member_roles": "member roles",
    "member_aliases": "past nicknames", "account_aliases": "past account names",
    "guild_membership": "server membership history", "old_clan_stays": "past clans",
    "town_halls": "Town Hall levels",
    "player_observations": "player profiles", "player_counters": "player stats",
    "clan_observations": "clan profiles", "clan_counters": "clan stats",
    "clan_membership": "clan membership", "link_operations": "account link changes",
    "suggestions": "suggested account links", "ignored_tags": "ignored player tags",
    "legacy_link_aliases": "past account names", "account_link_metadata": "linked account details",
    "legacy_links": "past account links", "current_link_rows": "linked accounts",
    "account_links": "account links", "links": "linked accounts", "accounts": "accounts",
    "members": "members", "clans": "clans",
    "user_coins": "coin balances", "coin_transactions": "coin history", "raffle_tickets": "raffle tickets",
    "raffle_winners": "raffle winners", "cwl_reward_grants": "CWL coin rewards",
    "user_achievements": "achievement progress",
    "user_stats": "achievement stats", "achievements": "achievements", "economy_meta": "coin settings",
    "event_stats": "event counters", "cwl_router": "CWL channels", "cwl_scheduler": "the CWL schedule",
    "cwl_transfer": "CWL transfers", "cwl_bonus_config": "CWL bonus settings",
    "cwl_bonus_config_audit": "CWL bonus changes", "war_cache": "current wars",
    "clan_player_health_config": "player activity requirements", "player_health_config": "player activity requirements",
    "clan_health_config_audit": "clan health changes", "api_records": "Clash data",
    "api_field_changes": "Clash updates", "collection_runs": "data collection times",
    "collection_items": "data collection history", "player_coverage": "player history gaps",
    "profile_history_coverage": "profile history gaps", "old_profile_totals": "past player stats",
    "war_collection_state": "war log coverage", "war_legacy_ids": "past wars", "war_source_keys": "war history",
    "player_collection_state": "profile update times", "family_api_entities": "Clash data sources",
    "family_api_state": "Clash update times", "cwl_season_sources": "CWL season history",
}
_TABLE = re.compile(r"\b(?:from|join)\s+\w+\s*\.\s*(\w+)")
_FIELD = re.compile(r"\b(?:field_key|source_array|classification)\s*=\s*(?:'(\w+)'|:(\w+))", re.I)


def _query_topic(args):
    from ..reads.sql.query import _identifiers

    sql = args.get("sql")
    if not isinstance(sql, str):
        return None
    identifiers = _identifiers(sql)
    tables = set(_TABLE.findall(identifiers))
    fields = set(re.findall(r"\b\w+\b", identifiers))
    if tables & {"account_wars", "account_months", "war_members", "wars"} and "missed" in fields:
        return "missed war attacks"
    if tables & {"war_attacks", "war_sides", "war_members"} and tables & {"cwl_rounds", "cwl_seasons"}:
        return "CWL attacks" if "war_attacks" in tables else "CWL results"
    if "army" in fields:
        return "army compositions"
    if tables & {"player_observations", "player_items", "item_catalog", "player_counters"}:
        params = args.get("params")
        for value, key in _FIELD.findall(sql):
            if key and isinstance(params, dict):
                value = params.get(key)
            if isinstance(value, str) and value.lower() in _PROFILE_FIELDS:
                return _PROFILE_FIELDS[value.lower()]
        if "war_stars" in fields:
            return "war stars"
        if "donations" in fields:
            return "donations"
    if "member_roles" in tables and "family.member_roles" in identifiers:
        return "role history"
    topic = next((topic for table, topic in _TABLE_TOPICS.items() if table in tables), None)
    if topic:
        return topic
    if fields & {"sqlite_master", "sqlite_temp_master", "sqlite_schema", "pragma_table_info"}:
        return "available tables"
    if "rank" in fields and "player_tag" in fields:
        return "player rankings"
    if not tables and fields & {"datetime", "date", "iso_utc", "unix_us", "strftime", "julianday", "unixepoch"}:
        return "dates and times"
    return None


def _clash_topic(args):
    kind = args.get("kind")
    paths = args.get("fields")
    if isinstance(paths, list):
        fields = {path.lower().split(".")[0] for path in paths if isinstance(path, str)}
        if kind in ("player", "clan"):
            topics = [topic for field, topic in _PROFILE_FIELDS.items() if field in fields]
            if 0 < len(topics) <= 2:
                return " and ".join(topics)
        if kind in ("current_war", "cwl_war") and any(
                isinstance(path, str) and path.endswith(".attacks") for path in paths):
            return "CWL attacks" if kind == "cwl_war" else "current war attacks"
    return _CLASH.get(kind) if isinstance(kind, str) else None


def _war_topic(name, args):
    cwl = args.get("war_type") == "CWL"
    if name == "read_war_participation":
        order = args.get("sort")
        if order in ("missed", "miss_rate"):
            return "missed CWL attacks" if cwl else "missed war attacks"
        if order == "attacks_expected":
            return "expected CWL attacks" if cwl else "expected war attacks"
        if order != "attacks_used":
            return "CWL participation" if cwl else "war participation"
    return "CWL attacks" if cwl else "war attacks"


def _ranked_topic(args):
    mode = args.get("mode")
    league = "Legend League" if mode == "legend" else "ranked" if mode == "ranked" else "ranked and Legend"
    direction = args.get("direction")
    if direction not in ("attacks", "defenses"):
        return f"{league} battles"
    metric = args.get("metric")
    measure = {"average_stars": "average stars", "triple_rate_percent": "triple rate",
               "average_destruction_percent": "average destruction"}.get(metric) if isinstance(metric, str) else None
    if measure:
        side = "attack" if direction == "attacks" else "defense"
        if mode in ("ranked", "legend"):
            return f"{measure} in {league} {direction}"
        return f"{measure} on {side}"
    return f"{league} {direction}"


def _message_line(args):
    mode = args.get("mode")
    if mode == "attachments" or args.get("projection") in ("media", "attachment_text"):
        return "Reading attachments"
    if mode == "author_mentions" or args.get("mentions"):
        return "Searching mentions"
    if mode == "search":
        return "Searching messages by author" if args.get("author_id") or args.get("author_ids") else "Searching messages"
    if mode in ("reply", "reply_chain"):
        return "Reading the reply chain"
    if mode == "replay":
        return "Reading earlier replies"
    if mode == "message_window":
        return "Reading nearby messages"
    return "Reading messages by author" if args.get("author_id") else "Reading channel history"


_CODE_AREA_LINE = "Reading the code for "
_CODE_AREAS = {
    "account_links": "account linking", "achievements": "achievements", "attack_plans": "attack plans",
    "auto_reactions": "reactions", "clan_health": "clan health", "clan_reporting": "clan reports",
    "clan_transfers": "transfers", "cwl": "CWL", "diagnostics": "diagnostics", "event_stats": "events",
    "examination": "promotion exams", "help": "command help", "hibernation": "hibernation",
    "leadership_news": "leadership news", "member_lifecycle": "member history", "recruitment": "recruitment",
    "role_connections": "automatic roles", "rosters": "rosters", "support_tickets": "support tickets", "wars": "wars",
}


def _lookup_line(name, args):
    if name == "query_bot_data":
        topic = _query_topic(args)
        return f"Checking {topic}" if topic else None
    if name == "read_clash":
        topic = _clash_topic(args)
        return f"Checking {topic}" if topic else None
    if name == "read_saved_report" and isinstance(args.get("report_kind"), str):
        name = _REPORT_TOPICS.get(args["report_kind"], name)
    if name in ("read_war_participation", "read_war_attacks"):
        return f"Checking {_war_topic(name, args)}"
    if name == "read_ranked_activity":
        return f"Checking {_ranked_topic(args)}"
    if name == "read_conversation_evidence" and args.get("mode"):
        return _message_line(args)
    if name in ("search_discord_messages", "start_discord_research_job", "start_discord_research_batch"):
        return _message_line({**args, "mode": "search"})
    if name in ("read_discord_channel_history", "start_discord_history_job"):
        return _message_line(args)
    if name in ("read_clan_rosters", "read_member_accounts", "read_member_cohort"):
        if args.get("town_hall_min") or args.get("town_hall_max"):
            return "Checking Town Hall levels"
        if args.get("ranked_tier_ids") or args.get("ranked_tier_prefix"):
            return "Checking ranked leagues"
    if name == "read_discord_members":
        if args.get("role_ids"):
            return "Finding members by role"
        if args.get("joined_after") or args.get("joined_before"):
            return "Checking server join dates"
    if name == "read_discord_access":
        if args.get("member_ids"):
            return "Checking member permissions"
        if args.get("role_ids") or args.get("role_names"):
            return "Checking role permissions"
    if name == "find_discord_threads":
        return "Finding archived threads" if args.get("state") == "archived" else "Finding active threads"
    if name == "search_approved_knowledge" and (args.get("section_id") or args.get("titles")):
        return "Reading my notes"
    if name in ("read_bot_code", "search_bot_code") and isinstance(args.get("path"), str):
        path = args["path"].replace("\\", "/").removeprefix("agent/")
        if path.startswith("features/"):
            area = _CODE_AREAS.get(path.split("/")[1])
            if area:
                return f"{_CODE_AREA_LINE}{area}"
        if name == "read_bot_code" and not path.endswith(".py"):
            return "Finding source files"
    if name == "read_donation_history" and args.get("after") and not args.get("by_month"):
        return "Checking donation history"
    for field, options in _OPTIONS.get(name, {}).items():
        value = args.get(field)
        if isinstance(value, (str, bool)) and value in options:
            return f"Checking {options[value]}"
    return _LOOKUPS.get(name)


# These read the bot itself, not community data.
_BACKGROUND_LOOKUPS = frozenset((
    "search_bot_code", "read_bot_code", "find_bot_files", "search_approved_knowledge", "read_bot_command_help"))
# Their label depends on what the call asks for.
_LOOKUPS_BY_ARGUMENTS = frozenset((
    "query_bot_data", "read_clash", "read_war_participation", "read_war_attacks", "read_ranked_activity",
    "search_discord_messages", "read_discord_channel_history"))
THINKING_LINE_MAX_LENGTH = 100


def is_lookup(name):
    return name in _LOOKUPS or name in _LOOKUPS_BY_ARGUMENTS


def thinking_line(text):
    """The model's progress line as one line of plain text, or None when it can't be shown."""
    text = " ".join(text.split()) if isinstance(text, str) else ""
    return escape_markdown(text) if 0 < len(text) <= THINKING_LINE_MAX_LENGTH else None


def lookup_status(name, arguments):
    return _lookup_line(name, arguments if isinstance(arguments, dict) else {})


def lookup_group_status(calls):
    """Deduplicate topics and keep one short line for simultaneous reads."""
    shown = [(name, text) for name, args in calls if (text := lookup_status(name, args))]
    # Code and notes only support a lookup of real data, so they are named when they are all there is.
    lines = dict.fromkeys(text for name, text in shown if name not in _BACKGROUND_LOOKUPS)
    if not lines:
        lines = dict.fromkeys(text for _, text in shown)
        areas = [line.removeprefix(_CODE_AREA_LINE)
                 for line in lines if line.startswith(_CODE_AREA_LINE)]
        if areas:
            return f"{_CODE_AREA_LINE}{' and '.join(areas[:2])}"
        return next(iter(lines), None)
    if len(lines) < 2:
        return next(iter(lines))
    topics = list(dict.fromkeys(line.partition(" ")[2] for line in lines))
    if len(topics) == 1:
        return next(iter(lines))
    if len(topics) == 2:
        if " and " in topics[0] and " and " not in topics[1]:
            topics.reverse()
        if " and " in topics[1]:
            return f"Checking {topics[0]}, {topics[1]}"
        return f"Checking {topics[0]} and {topics[1]}"
    line = f"Checking {', '.join(topics[:-1])} and {topics[-1]}"
    if len(line) > 60:
        return f"Checking {topics[0]}, {topics[1]} and {len(topics) - 2} more"
    return line


ACTION_PROGRESS_VERBS = {
    "Accept": "Accepting", "Add": "Adding", "Apply": "Applying", "Award": "Awarding",
    "Buy": "Buying", "Cancel": "Cancelling", "Change": "Changing", "Clear": "Clearing",
    "Clone": "Cloning", "Close": "Closing", "Create": "Creating", "Decline": "Declining",
    "Delete": "Deleting", "Dismiss": "Dismissing", "Draw": "Drawing", "Edit": "Editing",
    "End": "Ending", "Export": "Exporting", "Finalize": "Finalizing", "Give": "Giving",
    "Ignore": "Ignoring", "Leave": "Leaving", "Link": "Linking", "Move": "Moving",
    "Open": "Opening", "Post": "Posting", "Publish": "Publishing", "Reactivate": "Reactivating",
    "Redraw": "Redrawing", "Refresh": "Refreshing", "Register": "Registering",
    "Remove": "Removing", "Reopen": "Reopening", "Request": "Requesting", "Review": "Reviewing",
    "Save": "Saving", "Schedule": "Scheduling", "Send": "Sending", "Set": "Setting",
    "Show": "Showing", "Hide": "Hiding",
    "Start": "Starting", "Undo": "Undoing", "Unlink": "Unlinking", "Update": "Updating",
}


def action_progress_status(label: str) -> str:
    verb, separator, rest = label.partition(" ")
    return ACTION_PROGRESS_VERBS[verb] + separator + rest


ACTION_RUN_DONE = "Done: {finished}."
ACTION_STOP_BUTTON = "Stop"
ACTION_STOP_OWNER = "Only the member who confirmed can stop this."
ACTION_AUDIT_REASON = "Requested by {member} ({member_id})"
ACTION_UNDO_CHANGED = "This has changed since then."
ACTION_ROLE_ADD_LINE = "Add {role} to {member}."
ACTION_ROLE_REMOVE_LINE = "Remove {role} from {member}."
ACTION_ROLE_ADD_LABEL = "Add role"
ACTION_ROLE_REMOVE_LABEL = "Remove role"
ACTION_ROLE_UNDO_LABEL = "Undo role change"
ACTION_ROLE_OPEN_TRIAL = "{member} is in an open trial, so their roles change when the trial ends."
ACTION_ROLE_HIBERNATING = "{member} is hibernating, so their roles come back when they return."
ACTION_POST_LINE = "📢 Post this message in {channel}"
ACTION_POST_FUTURE_LINE = "📢 Post this message in {target}"
ACTION_POST_LABEL = "Post message"
ACTION_DM_LINE = "✉️ Send this DM to {members}"
ACTION_DM_LABEL = "Send DM"
ACTION_DM_TARGET = "DM to {member}"
DM_SENT_FOR = "{member} asked me to send this."
ACTION_EDIT_LINE = "✏️ {operation} {message} in {channel}"
ACTION_EDIT_LABEL = "Edit message"
ACTION_DELETE_LINE = "🗑️ Delete {message} from {channel}"
ACTION_DELETE_LABEL = "Delete message"
ACTION_PINGS_LINE = "Pings: {targets}"
ACTION_REPLY_NO_PING = "Reply to {member}, no ping: [{excerpt}]({url})"
ACTION_REPLY_WITH_PING = "Reply to {member}, with ping: [{excerpt}]({url})"
ACTION_SCHEDULE_END = "Ends: {time}"
ACTION_SCHEDULE_RUNS_ONE = "Ends after 1 run."
ACTION_SCHEDULE_RUNS_MANY = "Ends after {count} runs."
ACTION_SCHEDULE_END_AFTER_FIRST = "The end must be after the first run."
ACTION_SCHEDULE_END_CHOICE = "Choose an end time or a number of runs, not both."
ACTION_SCHEDULE_RUN_COUNT = "Choose a positive number of runs."
ACTION_SCHEDULE_ONCE_END = "One-off schedules cannot have an end."
ACTION_REMINDER_DM_STOP = "Stop these messages"
ACTION_REMINDER_DM_STOPPED = "You won't get these messages anymore."
ACTION_ATTACH_LINE = "Attach {filename}"
ACTION_THREAD_CREATE_LINE = "🧵 Create **{name}** in {channel}"
ACTION_THREAD_CREATE_LABEL = "Create thread"
ACTION_THREAD_NEW_LABEL = "the new thread {name}"
ACTION_THREAD_UPDATE_LINE = "🧵 {action} {thread}{detail}"
ACTION_THREAD_UPDATE_LABEL = "Change thread"
ACTION_THREAD_MEMBER_LINE = "🧵 {action} {member} {relation} {thread}"
ACTION_THREAD_MEMBER_LABEL = "Change thread members"
ACTION_THREAD_ACTIONS = {
    "rename": ("Rename", "Renamed"),
    "archive": ("Archive", "Archived"),
    "unarchive": ("Unarchive", "Unarchived"),
    "lock": ("Lock", "Locked"),
    "unlock": ("Unlock", "Unlocked"),
}
ACTION_THREAD_MEMBER_ADD = ("Add", "Added", "to")
ACTION_THREAD_MEMBER_REMOVE = ("Remove", "Removed", "from")
ACTION_REACTION_ADD_LINE = "😀 Add {emoji} to {message}"
ACTION_REACTION_REMOVE_LINE = "😀 Remove {emoji} from {message}"
ACTION_REACTION_LABEL = "Change reaction"
ACTION_PIN_LINE = "📌 {action} {message}"
ACTION_PIN_LABEL = "Change pin"
ACTION_PIN_ADD = ("Pin", "Pinned")
ACTION_PIN_REMOVE = ("Unpin", "Unpinned")
ACTION_NICKNAME_LINE = "✏️ Set {member}'s nickname to **{nickname}**"
ACTION_NICKNAME_RESET_LINE = "✏️ Reset {member}'s nickname"
ACTION_NICKNAME_LABEL = "Change nickname"
ACTION_CONNECTIONS_BOARD_LINE = "📢 Post the role connections board in {channel}"
ACTION_CONNECTIONS_BOARD_LABEL = "Post role connections board"
ACTION_EVENT_UPDATE_LINE = "Update event tracker counts and posts."
ACTION_EVENT_UPDATE_TARGET = "Tracker: {name}"
ACTION_EVENT_UPDATE_LABEL = "Update event stats"
ACTION_RAFFLE_PRIZE_LINE = "Set this month's raffle prize."
ACTION_RAFFLE_PRIZE_VALUE = "Prize: {old} to {new}"
ACTION_RAFFLE_WINNERS_VALUE = "Winners to draw: {old} to {new}"
ACTION_RAFFLE_PRIZE_LABEL = "Set raffle prize"
ACTION_RAFFLE_PRIZE_UNDO_LABEL = "Undo raffle prize change"
ACTION_ACHIEVEMENT_AWARD_LINE = "🏆 Award **{achievement}** to {member}"
ACTION_ACHIEVEMENT_REMOVE_LINE = "➖ Remove **{achievement}** from {member}"
ACTION_ACHIEVEMENT_COIN_LINE = "{action} {count} {coin_word}."
ACTION_ACHIEVEMENT_COIN_SINGULAR = "coin"
ACTION_ACHIEVEMENT_COIN_PLURAL = "coins"
ACTION_ACHIEVEMENT_COIN_ADD = "Give"
ACTION_ACHIEVEMENT_COIN_REMOVE = "Take back"
ACTION_ACHIEVEMENT_ANNOUNCE_LINE = "Announce it in {channel}."
ACTION_ACHIEVEMENT_AWARD_LABEL = "Award achievement"
ACTION_ACHIEVEMENT_REMOVE_LABEL = "Remove achievement"
ACTION_COIN_GRANT_LINE = "🪙 Give {count} {coin_word} to {member} for {category}"
ACTION_REASON_LINE = "Reason: {reason}"
ACTION_COIN_GRANT_BALANCE = "Their balance goes from {old} to {new}."
ACTION_COIN_GRANT_LABEL = "Give coins"
ACTION_TICKET_GRANT_LINE = "🎟️ Give {member} a raffle ticket for this month"
ACTION_RAFFLE_HUB_UPDATE = "Update the raffle post."
ACTION_TICKET_GRANT_LABEL = "Give raffle ticket"
ACTION_RAFFLE_REMOVE_LINE = "➖ Remove {member}'s raffle ticket for this month"
ACTION_RAFFLE_REMOVE_LABEL = "Remove raffle ticket"
ACTION_RAFFLE_CLEAR_LINE = "🗑️ Clear this month's raffle winners"
ACTION_RAFFLE_CLEAR_TICKETS_LINE = "🗑️ Clear this month's raffle winners and tickets"
ACTION_RAFFLE_CLEAR_WINNER = "Winner: {member}"
ACTION_RAFFLE_CLEAR_TICKET = "Ticket: {member}"
ACTION_RAFFLE_CLEAR_NONE = "None recorded."
ACTION_RAFFLE_CLEAR_LABEL = "Clear raffle"
ACTION_RAFFLE_DRAW_LINE = "Draw {count} {winner_word} for {month} and announce them in {channel}."
ACTION_RAFFLE_REROLL_LINE = "Redraw {count} {winner_word} for this month in {channel}."
ACTION_RAFFLE_DRAW_ELIGIBLE = "Eligible ticket: {member}"
ACTION_RAFFLE_DRAW_OLD = "Current winner: {member}"
ACTION_RAFFLE_DRAW_PRIOR = "Earlier winner record: {member}"
ACTION_RAFFLE_DRAW_PRIZE = "Prize: {prize}"
ACTION_RAFFLE_DRAW_PINGS = "The drawn winners will be mentioned."
ACTION_RAFFLE_DRAW_COLLECT = "The announcement tells winners to contact {contact}."
ACTION_RAFFLE_DRAW_HISTORY = "Replace this month's raffle winner history."
ACTION_RAFFLE_DRAW_LABEL = "Draw raffle winners"
ACTION_RAFFLE_REROLL_LABEL = "Redraw raffle winners"
ACTION_RAFFLE_WINNER_ONE = "winner"
ACTION_RAFFLE_WINNER_MANY = "winners"
ACTION_RAFFLE_CURRENT_MONTH = "this month"
ACTION_RAFFLE_NO_PRIZE = "Prize not set"
ACTION_ACCOUNT_ADD_LINE = "🔗 Link **{name}** `{tag}` to {member}"
ACTION_ACCOUNT_REASSIGN_LINE = "Reassign {name} (`{tag}`) from {old} to {member}."
ACTION_ACCOUNT_REMOVE_LINE = "➖ Unlink `{tag}` from {member}"
ACTION_ACCOUNT_NO_LINK = "No Discord member is linked to `{tag}`."
ACTION_ACCOUNT_NAME_LINE = "Saved name: {old} to {new}"
ACTION_ACCOUNT_LOCATION_CLEAR = "Clear the saved clan and role for `{tag}`."
ACTION_ACCOUNT_BOARD = "Refresh Missing Elder Rank boards."
ACTION_ACCOUNT_ADD_LABEL = "Link Clash accounts"
ACTION_ACCOUNT_REMOVE_LABEL = "Unlink Clash accounts"
ACTION_ACCOUNT_ADD_UNDO_LABEL = "Undo account links"
ACTION_WAR_STATEMENT_LINE = "📢 Post this war statement in {channel}"
ACTION_WAR_STATEMENT_LABEL = "Post war statement"
ACTION_PREVIEW_BLANK = "(blank line)"
ACTION_RECSTATEMENT_LINE = "📢 Post this recruitment message in {channel}"
ACTION_RECSTATEMENT_LABEL = "Post recruitment message"
ACTION_SUPPORT_OPEN_LINE = "🧵 Open **{name}** for {member}{place}"
ACTION_SUPPORT_OPEN_TOPIC = "Topic: {topic}"
ACTION_SUPPORT_OPEN_CATEGORY = "Category: {category}"
ACTION_TICKET_MEMBER = "Ticket member: {member}"
ACTION_TICKET_SUPPORT_ROLE = "{roles} can see the ticket."
ACTION_NO_CATEGORY = "No category"
ACTION_SUPPORT_OPEN_DEFAULT_TOPIC = "General assistance"
ACTION_SUPPORT_OPEN_POST = "Post this welcome in the new ticket:"
ACTION_TICKET_CONTROLS = "Add support ticket controls."
ACTION_SUPPORT_OPEN_LABEL = "Open support ticket"
ACTION_PLAN_LINE = "📢 Post this attack plan in {channel}"
ACTION_PLAN_LABEL = "Post attack plan"
ACTION_PLAN_PINGS = "Ping {roles}."
ACTION_PLAN_STRATEGY = "Army screenshot: {url}"
ACTION_PLAN_BASE = "Base screenshot: {url}"
ACTION_PLAN_PAGE = "Page {number}:"
ACTION_CHECKUP_LINE = "📢 Post this recruitment checkup in {channel}"
ACTION_CHECKUP_LABEL = "Start recruitment checkup"
ACTION_TRANSFER_REQUEST_LINE = "➕ Ask {clan} to let in {accounts}"
ACTION_TRANSFER_CANCEL_LINE = "➖ Cancel {member}'s transfer request for {clan}"
ACTION_TRANSFER_PING = "Ping {roles} in {channel}."
ACTION_TRANSFER_REQUEST_LABEL = "Request clan transfer"
ACTION_TRANSFER_CANCEL_LABEL = "Cancel clan transfer"
ACTION_ROSTER_CREATE_LINE = "➕ Create roster **{name}** for {clan}"
ACTION_ROSTER_CREATE_CLAN = "Clan: {clan}"
ACTION_ROSTER_CREATE_LIMIT = "Maximum accounts: {count}"
ACTION_SIGNUP_ROLE = "Signup role: {role}"
ACTION_ROSTER_NO_ROLE = "None"
ACTION_ROSTER_CREATE_LABEL = "Create roster"
ACTION_ROSTER_CLONE_LINE = "➕ Create roster **{name}** using settings from **{source}**"
ACTION_ROSTER_CLONE_MINIMUM = "Minimum Town Hall: {minimum}"
ACTION_ROSTER_CLONE_SCHEDULE = "Monthly schedule: {schedule}"
ACTION_ROSTER_CLONE_RESET = "Clear signups on open: {value}"
ACTION_ROSTER_CLONE_CONTROLS = "Signup controls: {value}"
ACTION_ROSTER_CLONE_START = "It starts closed with no signups."
ACTION_ROSTER_CLONE_LABEL = "Clone roster"
ACTION_VALUE_YES = "Yes"
ACTION_VALUE_NO = "No"
ACTION_VALUE_HIDDEN = "Hidden"
ACTION_VALUE_VISIBLE = "Visible"
ACTION_VALUE_OFF = "Off"
ACTION_VALUE_NOT_SET = "Not set"
ACTION_EVENT_FORM_FIELDS = {
    "name": "Event Name", "start": "Start", "end": "End",
    "timezone": "Timezone", "grace_hours": "Grace Period (Hours)",
}
ACTION_EVENT_PRESET_FIELDS = {"name": "Display Name", "grace_hours": "Grace Period (Hours)"}
ACTION_EXAMINER_PROFILE_FIELDS = {
    "th_levels": "Town Hall Coverage", "status": "Status",
    "timezone": "Timezone", "availability": "Availability",
}
ACTION_ROSTER_LAYOUT_FIELDS = {
    "show_townhall": "Town Hall", "show_discord": "Discord username", "show_clan": "Clan",
    "player_width": "Player names ({minimum}–{maximum} characters)",
    "discord_width": "Discord usernames ({minimum}–{maximum} characters)",
}
ACTION_ROSTER_DELETE_LINE = "🗑️ Delete **{name}** and all {signup_count} {signup_word} across {cycle_count} {cycle_word}"
ACTION_ROSTER_DELETE_ROLE = "Remove signup role {role} from these members:"
ACTION_MEMBER_LINE = "{member}"
ACTION_ROSTER_DELETE_POST = "Disable controls on the roster post in {channel}."
ACTION_ROSTER_DELETE_LABEL = "Delete roster"
ACTION_ROSTER_DELETE_HISTORY = "Delete {signup_count} {signup_word} across {cycle_count} {cycle_word}."
ACTION_ROSTER_SIGNUP_ONE = "signup"
ACTION_ROSTER_SIGNUP_MANY = "signups"
ACTION_ROSTER_CYCLE_ONE = "cycle"
ACTION_ROSTER_CYCLE_MANY = "cycles"
ACTION_ROSTER_EDIT_LINE = "⚙️ Edit **{name}**"
ACTION_FIELD_CHANGE = "{field} goes from {old} to {new}."
ACTION_ROSTER_EDIT_FIELDS = {
    "name": "Name", "clan_code": "Clan", "role_id": "Signup role",
    "max_members": "Maximum accounts", "min_townhall": "Minimum Town Hall",
}
ACTION_ROSTER_POST_REFRESH = "Refresh the roster post in {channel}."
ACTION_ROSTER_EDIT_LABEL = "Edit roster"
ACTION_ROSTER_TIMING_CLEAR = "⏰ Clear one-off opening and closing times for **{name}**"
ACTION_ROSTER_TIMING_SET = "⏰ Open **{name}** at {opens} and close at {closes}"
ACTION_ROSTER_TIMING_RESET = "Clear existing signups when the roster opens."
ACTION_ROSTER_TIMING_KEEP = "Keep existing signups when the roster opens."
ACTION_ROSTER_TIMING_LABEL = "Set roster timing"
ACTION_ROSTER_SCHEDULE_DISABLE = "⏰ Turn off monthly scheduling for **{name}**"
ACTION_ROSTER_SCHEDULE_ENABLE = "Enable monthly scheduling for **{name}**."
ACTION_ROSTER_SCHEDULE_RULE = "⏰ Open **{name}** on day {open_day} at {open_time} and close on day {close_day} at {close_time} each month ({timezone})"
ACTION_ROSTER_SCHEDULE_WINDOW = "{kind} window: {opens} to {closes}."
ACTION_ROSTER_SCHEDULE_RESET = "Clear existing signups at each opening."
ACTION_ROSTER_SCHEDULE_KEEP = "Carry existing signups into each opening."
ACTION_ROSTER_SCHEDULE_LABEL = "Set roster schedule"
ACTION_ROSTER_SCHEDULE_FIELDS = {
    "schedule_enabled": "Automatic scheduling", "open_day": "Opening day",
    "open_time": "Opening time", "close_day": "Closing day",
    "close_time": "Closing time", "schedule_utc_offset": "Timezone",
    "reset_on_open": "Clear signups on open",
}
ACTION_VALUE_CURRENT = "Current"
ACTION_VALUE_NEXT = "Next"
ACTION_ROSTER_POST_LINE = "📢 Post **{name}** in {channel}"
ACTION_ROSTER_POST_OPEN = "The roster opens when posted."
ACTION_ROSTER_POST_CLOSED = "The roster stays closed."
ACTION_ROSTER_POST_ACCOUNTS = "Accounts shown: {count}"
ACTION_ROSTER_POST_CONTROLS = "Include signup controls."
ACTION_ROSTER_POST_HIDDEN = "Signup controls are hidden."
ACTION_ROSTER_POST_RESET = "Start a new signup cycle before posting."
ACTION_ROSTER_POST_LABEL = "Post roster"
ACTION_ROSTER_POST_CHANNEL_OPTION = "Channel where the roster should appear."
ACTION_ROSTER_POST_PAGE = "Roster page {number}:"
ACTION_ROSTER_POST_IMAGE = "Image: {url}"
ACTION_ROSTER_EXPORT_LINE = "📋 Publish signups for **{name}** as a Google Sheet"
ACTION_ROSTER_EXPORT_FILE = "Spreadsheet: {name}"
ACTION_ROSTER_EXPORT_GOOGLE = "If publishing fails, deliver **{name}** here."
ACTION_ROSTER_EXPORT_ACCOUNT = "{tag} linked to {member}"
ACTION_ROSTER_EXPORT_LABEL = "Export roster"
ACTION_CWL_ANNOUNCEMENT_CHANNEL = "📢 Post the CWL roster announcement in {channel}"
ACTION_CWL_ANNOUNCEMENT_HUB = "Post a CWL Rosters and Transfers message first."
ACTION_CWL_ANNOUNCEMENT_LINK = "link added when posted"
ACTION_CWL_ANNOUNCEMENT_CYCLE = "**{name}**"
ACTION_CWL_ANNOUNCEMENT_LABEL = "Post CWL roster announcement"
ACTION_CWL_ANNOUNCEMENT_PREVIEW_ONLY = "Preview only. Nothing was posted."
ACTION_DECLINE_LINE = "📢 Decline {member} and post the decision in {channel}"
ACTION_TICKET_RENAME = "Rename the ticket to **{new}**."
ACTION_DECLINE_RENAME_SKIP = "Ticket name is too long to change: {new}"
ACTION_DECLINE_LABEL = "Decline applicant"
ACTION_FINALIZE_LINE = "📢 End {member}'s trial in {channel}"
ACTION_FINALIZE_CLOSE_LINE = "Save the transcript in {log} and delete {channel} after 24 hours."
ACTION_FINALIZE_LABEL = "Finalize recruit trial"
ACTION_ACCEPT_LINE = "📝 Accept {member} for {clans} and start a {days}-day trial in {channel}"
ACTION_ACCEPT_WARNING = "Note: {message}"
ACTION_ACCEPT_NICKNAME = "Nickname: {old} to {new}"
ACTION_ACCEPT_ACCOUNT = "Link {tag}: {old} to {member}"
ACTION_ACCEPT_ACCOUNT_OLD = "linked to {member}"
ACTION_ACCEPT_NO_LINK = "not linked"
ACTION_ACCEPT_BOARD = "Refresh linked-account boards."
ACTION_ACCEPT_TRACK = "Start a {days}-day trial in {channel}, including its tracking message and ticket rename."
ACTION_ACCEPT_ACHIEVEMENT = "Award Fresh Recruit to {member}."
ACTION_ACCEPT_LABEL = "Accept applicant"
ACTION_ACCEPT_ROLE_MISSING = "These recruitment roles aren't available: {roles}."
ACTION_HIBERNATE_LINE = "🏷️ Move {member} into hibernation on {date}"
ACTION_HIBERNATE_SAVE_ROLE = "Save role {role} for reactivation."
ACTION_HIBERNATE_SAVE_RANK = "Record previous rank {role}."
ACTION_HIBERNATE_LOG = "Post the hibernation record in {channel}."
ACTION_HIBERNATE_NOTICE = "Send reactivation instructions to {member}."
ACTION_HIBERNATE_FALLBACK = "If the message can't be delivered, post it in a thread under {channel}."
ACTION_HIBERNATE_MISSING_ROLE = "These hibernation roles aren't available: {roles}."
ACTION_HIBERNATE_LABEL = "Move member to hibernation"
ACTION_REACTIVATE_LINE = "🏷️ Reactivate {member} and restore their saved roles"
ACTION_REACTIVATE_ACHIEVEMENT = "Award Hibernation Survivor to {member}."
ACTION_REACTIVATE_TICKET = "Create ticket **{name}**."
ACTION_REACTIVATE_CATEGORY = "Ticket category: {category}"
ACTION_REACTIVATE_FALLBACK = "Archive the hibernation thread {thread}."
ACTION_REACTIVATE_LABEL = "Reactivate member"
ACTION_SUPPORT_CLOSE_LINE = "🧵 Close {channel}{access}"
ACTION_SUPPORT_CLOSE_STATUS = "Post a close notice from {member} and a transcript status in the ticket."
ACTION_SUPPORT_CLOSE_LOG = "Post the ticket log in {channel}."
ACTION_SUPPORT_CLOSE_TRANSCRIPT = "Upload the transcript if it's under {limit} MB."
ACTION_SUPPORT_CLOSE_HISTORY = "Ticket messages in the transcript: {count}"
ACTION_SUPPORT_CLOSE_CONTROLS = "Restore support ticket controls in the ticket."
ACTION_SUPPORT_CLOSE_DONE = "Ticket log saved in {channel}."
ACTION_SUPPORT_CLOSE_LABEL = "Close support ticket"
ACTION_SUPPORT_CLOSE_CHANNEL_OPTION = "Support ticket to close; defaults to this channel."
ACTION_TRANSFER_REMINDER_CHANNEL = "Post the CWL transfer reminder in {channel}."
ACTION_TRANSFER_REMINDER_CLEAR = "Clear the previous CWL transfer reminder."
ACTION_TRANSFER_REMINDER_DELETE = "Replace the CWL reminder in {channel}."
ACTION_TRANSFER_REMINDER_PAGE = "Reminder message {number}:"
ACTION_TRANSFER_REMINDER_LABEL = "Change CWL transfer reminder"
ACTION_ROSTER_CONTROL_LINE = "{action} for **{name}**."
ACTION_ROSTER_CONTROL_STATUS = "Current status: {status}"
ACTION_ROSTER_CONTROL_MEMBER = "Remove the signup role from {member}."
ACTION_ROSTER_CONTROL_COUNT = "Current signups to clear: {count}"
ACTION_ROSTER_CONTROL_OPEN = "Open roster"
ACTION_ROSTER_CONTROL_CLOSE = "Close roster"
ACTION_ROSTER_CONTROL_SHOW = "Show roster signup controls"
ACTION_ROSTER_CONTROL_HIDE = "Hide roster signup controls"
ACTION_ROSTER_CONTROL_CLEAR = "Clear roster signups"
ACTION_ROSTER_LAYOUT_LINE = "⚙️ {action} the layout of **{name}**"
ACTION_ROSTER_LAYOUT_LABEL = "Set roster layout"
ACTION_ROSTER_ACCOUNT_LABEL = "Change roster signups"
ACTION_EVENT_MANAGE_ON = "⚙️ Turn on **{name}**"
ACTION_EVENT_MANAGE_OFF = "⚙️ Turn off **{name}**"
ACTION_EVENT_MANAGE_CATEGORY = "Set **{name}** category: {old} to {new}."
ACTION_EVENT_MANAGE_MOVE = "⚙️ Move **{name}** from position {old} to {new}"
ACTION_EVENT_MANAGE_RESET = "⚙️ Restore default settings for **{name}**"
ACTION_EVENT_MANAGE_DELETE = "Delete **{name}**."
ACTION_EVENT_MANAGE_CHANNEL = "Delete its voice channel {channel}."
ACTION_EVENT_MANAGE_LABEL = "Change event tracker"
ACTION_EVENT_FORM_CREATE = "⚙️ Create event tracker **{name}**"
ACTION_EVENT_FORM_EDIT = "⚙️ Edit event tracker **{name}**"
ACTION_EVENT_FORM_CHANNEL = "Create its event voice channel."
ACTION_EVENT_FORM_REFRESH = "Refresh its voice channel {channel}."
ACTION_EVENT_FORM_LABEL = "Save event tracker"
ACTION_CONNECTION_MANAGE_LINE = "{operation} role connection for {role}."
ACTION_CONNECTION_MANAGE_TARGET = "Managed role: {old} to {new}"
ACTION_CONNECTION_MANAGE_OLD_RULE = "Before {group}: {kind} {role}"
ACTION_CONNECTION_MANAGE_NEW_RULE = "After {group}: {kind} {role}"
ACTION_CONNECTION_MANAGE_BOARD = "Post the updated role connections board in {channel}."
ACTION_CONNECTION_MANAGE_LABEL = "Change role connection"
ACTION_CONNECTION_MANAGE_DONE = "Role connections board posted in {channel}: {url}"
ACTION_ROLE_SCAN_LABEL = "Apply role connections"
ACTION_BONUS_SCORING_LINE = "⚙️ {action} CWL bonus scoring for {clan}"
ACTION_BONUS_SCORING_COPY_LINE = "⚙️ Copy CWL bonus scoring from {source} to {clan}"
ACTION_BONUS_SCORING_DONE = "{action} CWL bonus scoring for {clan}."
ACTION_BONUS_SCORING_LABEL = "Set CWL bonus scoring"
ACTION_BONUS_SCORING_RESTORE = "Restored prior scoring setup"
ACTION_RAFFLE_BUY_LINE = "🎟️ Buy this month's raffle ticket for {member} for {cost} {coin_word}"
ACTION_RAFFLE_BUY_BALANCE = "Balance after buying {new} {coin_word}."
ACTION_RAFFLE_BUY_LABEL = "Buy raffle ticket"
ACTION_ELDER_REFRESH_LINE = "🔄 Refresh {clan}'s Missing Elder board in {channel}"
ACTION_ELDER_REFRESH_BOARD = "Refresh the Missing Elder board."
ACTION_ELDER_REFRESH_LABEL = "Refresh Missing Elder board"
ACTION_ROSTER_REFRESH_LINE = "🔄 Refresh account details, signup roles and posts for **{name}**"
ACTION_ROSTER_REFRESH_MEMBER = "Check signup role for {member}."
ACTION_ROSTER_REFRESH_LABEL = "Refresh roster"
ACTION_HEALTH_SETTINGS_LINE = "⚙️ {action} {clan}'s {section}"
ACTION_HEALTH_SETTINGS_LABEL = "Set Clan Health settings"
ACTION_EXAMINER_PROFILE_LINE = "✏️ {action} {member}'s examiner profile in {channel}"
ACTION_EXAMINER_PROFILE_LABEL = "Set examiner profile"
ACTION_EXAMINER_PROFILE_LEAVE = "➖ Remove {member} from the examiner roster in {channel}"
ACTION_EXAMINER_PROFILE_LEAVE_LABEL = "Leave examiner roster"
ACTION_ROSTER_BULK_LINE = "Add linked accounts to **{name}**."
ACTION_ROSTER_BULK_ACCOUNT = "{name} (`{tag}`) linked to {member}{status}"
ACTION_ROSTER_BULK_SIGNED = " (already signed up)"
ACTION_ROSTER_BULK_LABEL = "Add roster accounts"
ACTION_TICKET_REOPEN_LINE = "🧵 Reopen {channel} so {member} can send messages"
ACTION_TICKET_REOPEN_ACCESS = "Allow {member} to send messages: {old} to {new}."
ACTION_TICKET_REOPEN_LABEL = "Reopen ticket"
ACTION_PROMOTION_ROUTE_LINE = "✏️ Change the promotion request in {channel} to {from_clan} → {to_clan}"
ACTION_PROMOTION_ROUTE_REVIEW = "Replace the review in {channel}."
ACTION_PROMOTION_ROUTE_PROMPT = "Update the availability prompt in {channel}."
ACTION_PROMOTION_ROUTE_LABEL = "Change promotion request"
ACTION_TICKET_CLOSE_LINE = "🧵 Close {channel}{access}"
ACTION_TICKET_CLOSE_ACCESS = "Stop {member} from sending in the ticket."
ACTION_TICKET_CLOSE_LOG = "Save the transcript and ticket log in {channel}."
ACTION_TICKET_CLOSE_CONTROLS = "Post reopen controls in {channel}."
ACTION_TICKET_CLOSE_LABEL = "Close reactivation ticket"
ACTION_TICKET_AUTO_DELETE = "The bot deletes the ticket 24 hours after saving the transcript unless someone reopens it."
ACTION_TRIAL_END_LINE = "📢 End {member}'s trial and post the follow-up in {channel}"
ACTION_TRIAL_END_RENAME = "Rename the ticket to **{new}**."
ACTION_TRIAL_END_TRACKING = "Remove the trial tracking post in {channel}."
ACTION_TRIAL_END_REMINDER = "Mark the trial reminder in {channel} handled."
ACTION_TRIAL_END_FOLLOWUP = "Post this follow-up in the ticket:"
ACTION_TRIAL_END_LABEL = "End recruit trial"
ACTION_TRIAL_END_DONE = "Trial ended."
ACTION_SUGGESTION_OLD = "Currently linked to {member}."
ACTION_SUGGESTION_IGNORE = "➖ Stop suggesting **{name}** `{tag}`"
ACTION_SUGGESTION_REVIEW = "Remove the account suggestion in {channel}."
ACTION_SUGGESTION_BOARD = "Refresh the Missing Elder board in {channel}."
ACTION_SUGGESTION_LINK_LABEL = "Link suggested account"
ACTION_SUGGESTION_IGNORE_LABEL = "Ignore account suggestion"
ACTION_EVENT_REFRESH_LINE = "Refresh {count} event {noun}."
ACTION_EVENT_REFRESH_ITEM = "{name}: {status}, {channel}."
ACTION_EVENT_REFRESH_LABEL = "Refresh event trackers"
ACTION_CC_STATUS_LINE = "✏️ Set {clan}'s day {round} Clan Castle status for {season} to **{new}**"
ACTION_CC_STATUS_FIELD = "Previous status {old}."
ACTION_CC_STATUS_POST = "Update the Clan Castle status post in {channel}."
ACTION_CC_STATUS_LABEL = "Set Clan Castle status"
ACTION_ROSTER_REMOVE_LINE = "Remove these accounts from **{name}**."
ACTION_ROSTER_REMOVE_ROW = "{name} (`{tag}`) signed up by {member}."
ACTION_ROSTER_REMOVE_LABEL = "Remove roster signups"
ACTION_SCHEDULE_DESTINATION_LIMIT = (
    "You can schedule at most one message a minute to the same member's DMs or channel, "
    "across all your reminders, requests and watchers."
)

# Destination-scoped evidence and the optional requester-only check.
AGENT_SCOPE_EMPTY = "The details for this aren't visible to everyone here."
AGENT_PRIVATE_OFFER = "Some details aren't visible to everyone here. You can see the full answer privately."
AGENT_PRIVATE_CHECK_BUTTON = "Show full answer"
ACTION_POST_HERE_BUTTON = "Post here"
