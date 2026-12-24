"""Fixed text shown by the agent."""

import re

FAILURE_MESSAGE = "I couldn't finish that right now. Try again in a moment."
OUT_OF_CREDIT_MESSAGE = "I'm out of juice right now, so I can't answer."
AI_NOTICE = "-# Budget AI. Sometimes wrong, never in doubt."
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

LOOKUP_STATUSES = {
    "Checking war stats...": ("read_war_participation", "read_war_attacks"),
    "Checking current wars...": ("read_current_war",),
    "Checking CWL results...": ("read_cwl_results", "read_cwl_performance", "cwl_bonus_scores", "cwl_bonus"),
    "Checking CWL rosters...": ("read_my_cwl_placement", "read_my_cwl_channels", "cwl_roster"),
    "Checking rosters...": ("roster_export",),
    "Checking ranked battles...": ("read_ranked_activity", "read_cohort_leagues"),
    "Checking donations...": ("read_donation_history",),
    "Checking who's in each clan...": ("read_clan_rosters",),
    "Checking clan history...": ("read_membership_history",),
    "Checking clan health...": ("read_clan_health_settings", "health_player", "health_clan", "health_settings"),
    "Checking Clash...": ("read_clash", "check_clash_api"),
    "Finding accounts...": ("read_member_accounts", "read_linked_accounts", "read_missing_elder_accounts"),
    "Finding members...": ("find_discord_members", "read_discord_members", "read_member_cohort", "read_member_history",
                           "read_member_lifecycle"),
    "Checking roles...": ("find_discord_roles", "read_discord_access", "read_discord_role_change_preview",
                          "read_role_connections"),
    "Finding the channel...": ("find_discord_channels", "find_discord_threads", "read_cwl_threads"),
    "Searching messages...": ("search_discord_messages", "start_discord_research_job",
                              "start_discord_research_batch"),
    "Reading messages...": ("read_discord_channel_history", "read_message_context", "read_conversation_evidence",
                            "read_conversation_history", "start_discord_history_job", "continue_discord_research_job",
                            "read_discord_research_job", "read_discord_research_jobs"),
    "Checking past searches...": ("list_discord_research_jobs",),
    "Checking recruitment...": ("read_recruitment_pipeline", "read_active_recruitment_trials",
                                "applicant_second_opinion"),
    "Checking promotions...": ("read_promotion_cases", "read_accessible_examination_cases", "read_promotion_review",
                               "read_examiner_roster", "read_my_examiner_profile"),
    "Checking hibernation...": ("read_hibernation", "read_active_hibernation"),
    "Checking transfers...": ("read_pending_transfer_requests",),
    "Checking tickets...": ("read_accessible_support_tickets",),
    "Checking achievements...": ("read_member_achievements", "read_achievement_economy_rules",
                                 "read_member_inventory"),
    "Checking events...": ("read_event_schedule",),
    "Checking the audit log...": ("read_discord_audit_log",),
    "Reading my notes...": ("search_approved_knowledge",),
    "Checking my commands...": ("read_bot_command_help",),
    "Reading my own code...": ("search_bot_code", "read_bot_code", "find_bot_files"),
    "Reading the file...": ("list_supported_attachments", "import_csv_attachment", "import_xlsx_attachment",
                            "import_text_attachment", "find_agent_files"),
    "Making the sheet...": ("prepare_spreadsheet",),
    "Reading the report...": ("read_saved_report",),
    "Checking the poll...": ("read_discord_poll",),
    "Checking what I did...": ("read_agent_action_log",),
    "Checking my standing orders...": ("list_standing_rules",),
}
_LOOKUP_STATUS = {name: text for text, names in LOOKUP_STATUSES.items() for name in names}
# The first table a stored-data query reads says what is being checked.
_TABLE = re.compile(r"\b(?:from|join)\s+(\w+\.\w+)", re.IGNORECASE)
_TABLE_STATUSES = (
    ("cwl", "Checking CWL results..."), ("rosters.", "Checking rosters..."),
    ("war", "Checking war stats..."), ("battles", "Checking battles..."), ("raid", "Checking raids..."),
    ("donation", "Checking donations..."), ("clan_", "Checking who's in each clan..."),
    ("role", "Checking roles..."), ("link", "Finding accounts..."), ("account", "Finding accounts..."),
    ("members", "Finding members..."), ("achievement", "Checking achievements..."),
)


def lookup_status(name, arguments):
    """What a lookup shows while it runs, or None for calls that aren't lookups."""
    if name != "query_bot_data":
        return _LOOKUP_STATUS.get(name)
    table = _TABLE.search(str(arguments.get("sql", ""))) if isinstance(arguments, dict) else None
    table = table.group(1).lower() if table else ""
    return next((text for part, text in _TABLE_STATUSES if part in table), "Checking the records...")


def lookup_group_status(calls):
    """Keep the original verb for one lookup and name each topic only once."""
    lines = dict.fromkeys(text for name, args in calls if (text := lookup_status(name, args)))
    if len(lines) < 2:
        return next(iter(lines), None)
    topics = list(dict.fromkeys(line.partition(" ")[2].removesuffix("...") for line in lines))
    if len(topics) == 1:
        return next(iter(lines))
    if len(topics) == 2:
        return f"Checking {topics[0]} and {topics[1]}..."
    return f"Checking {topics[0]}, {topics[1]} and {len(topics) - 2} more..."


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
