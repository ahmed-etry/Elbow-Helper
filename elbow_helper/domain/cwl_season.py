"""CWL season moments derived from the recorded league and roster evidence."""

from datetime import datetime, timedelta, timezone

SECOND = 1_000_000
CWL_SIGNUP_DURATION = timedelta(hours=48)
CWL_MATCHMAKING_GRACE = timedelta(hours=1)


def scheduled_start(key):
    year, month = map(int, key.split("-"))
    return datetime(year, month, 1, 8, tzinfo=timezone.utc)


def helper_threads_open_at(key):
    return scheduled_start(key) - timedelta(days=4)


def absence_cutoff(key):
    settled = scheduled_start(key) + CWL_SIGNUP_DURATION + CWL_MATCHMAKING_GRACE
    return int(settled.timestamp()) * SECOND


def season_start(clans):
    return min(clan["found_at"] for clan in clans.values() if clan["found_at"] is not None)


def round_seven_war(clan):
    wars = clan["final_wars"]
    return next(iter(wars.values())) if len(wars) == 1 else (None, None)


def season_end(key, clans, absent, family_tags, checked_at):
    """Return the last round-seven end once every clan has settled."""
    cutoff = absence_cutoff(key)
    ends = []
    for tag in family_tags:
        if tag in clans:
            end, state = round_seven_war(clans[tag])
            if state != "warEnded" or end is None or end > checked_at:
                return None
            ends.append(end)
        elif not cutoff <= absent.get(tag, 0) <= checked_at:
            return None
    return max(ends, default=None)


def record_season_moments(seasons, opened, groups, absences, family_tags, checked_at):
    events = []
    for key in sorted(seasons.keys() | opened.keys() | groups.keys()):
        season = seasons.setdefault(key, {})
        if key in opened and "signup_opened" not in season:
            season["signup_opened"] = opened[key]
            events.append(("cwl_signup_opened", key, opened[key]))
        if "started" not in season:
            if key not in groups:
                continue
            season["started"] = season_start(groups[key])
            season["family_tags"] = list(family_tags)
            events.append(("cwl_started", key, season["started"]))
        if "ended" not in season:
            ended = season_end(key, groups.get(key, {}), absences.get(key, {}), season["family_tags"], checked_at)
            if ended is not None:
                season["ended"] = ended
                season["cleanup_before"] = checked_at
                events.append(("cwl_ended", key, ended))
    return events
