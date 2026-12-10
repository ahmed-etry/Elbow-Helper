"""Typed, read-only evidence queries owned by the CWL feature."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Protocol

from elbow_helper.configuration.clans import CLAN_CODES_BY_NAME, CLAN_ORDER, CLAN_TAGS
from elbow_helper.domain.cwl import (
    SCORED_WARS_LIMIT, SEASON_KEY, CwlScoringSettingsMissing, CwlWarSelectionError,
)

from .config import CWL_CLAN_NAMES
from .evidence import require_scoring_evidence
from .roster.analysis import (
    build_ass_season_metrics,
    build_mega_ass_metrics,
    profiles_for_roster_history,
)


MAX_HISTORY_SEASONS = 12


class CwlHistorySource(Protocol):
    def cache_revision(self) -> str | None: ...

    def participation(self, **selection) -> dict[str, Any]: ...

    def account_names(self) -> list[dict[str, str]]: ...

    def seasonal_cohort(self, *, clan_code: str, season: str | None = None) -> dict | None: ...

    def scoring_wars(
        self, clan_code: str, war_ids: list[str],
    ) -> list[dict[str, Any]]: ...


    def roster_history(
        self, history_limit: int | None, *, season: str | None = None,
        clan_code: str | None = None,
    ) -> dict[str, list[dict[str, Any]]]: ...

    def bonus_seasons(
        self, clan_codes: list[str] | None = None,
    ) -> list[str]: ...

    def bonus_wars(
        self, clan_code: str, season: str,
    ) -> list[dict[str, Any]]: ...


class CwlBonusAnalysisSource(Protocol):
    def analyze_wars(
        self, clan_code: str, wars: list[dict[str, Any]], config: dict[str, Any],
    ) -> tuple[
        list[dict[str, Any]], list[dict[str, Any]],
        list[dict[str, Any]], list[str], list[str],
    ]: ...


class CwlBonusConfigSource(Protocol):
    def load(self) -> tuple[dict[str, Any] | None, list[str]]: ...


@dataclass(frozen=True, slots=True)
class CwlClanSeasonSummary:
    season: str
    clan_code: str
    league: str
    latest_end_ts: int
    wars: int
    accounts: int
    attacks: int
    attacks_expected: int
    complete: bool






@dataclass(frozen=True, slots=True)
class CwlPerformanceRow:
    season: str
    clan_code: str
    league: str
    profile_key: str
    player_tag: str
    player_name: str
    townhall: int
    wars: int
    attacks: int
    attacks_expected: int
    stars: int
    average_destruction: float | None
    score: float | None
    rank: int | None
    rank_total: int
    multi_season_score: float | None
    multi_season_rank: int | None
    multi_season_rank_total: int


@dataclass(frozen=True, slots=True)
class CwlPerformanceSnapshot:
    observed_at: str
    history_limit: int
    seasons: tuple[str, ...]
    clan_seasons: tuple[CwlClanSeasonSummary, ...]
    rows: tuple[CwlPerformanceRow, ...]


@dataclass(frozen=True, slots=True)
class CwlAssScopeRow:
    player_tag: str
    player_name: str
    townhall: int
    wars: int
    attacks: int
    attacks_expected: int
    stars: int
    average_destruction: float | None
    average_target_position: float | None
    average_target_distance: float | None
    average_defensive_position: float | None
    ass_score: float | None
    rank: int | None
    rank_total: int
    projected_stars: float | None
    missed_stars: float | None
    missed_adjustment: float | None
    difficulty_adjustment: float | None


@dataclass(frozen=True, slots=True)
class CwlAssWarsSnapshot:
    observed_at: str
    clan_code: str
    seasons: tuple[str, ...]
    resolved_war_ids: tuple[str, ...]
    resolved_rounds: tuple[int, ...]
    completed_wars: int
    league: str | None
    profile_key: str | None
    profile_label: str | None
    difficulty_weight: float | None
    missed_mode: str | None
    scoring_status: str
    coverage_status: str
    rows: tuple[CwlAssScopeRow, ...]
    attack_sample: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class CwlBonusSettings:
    revision: int
    updated_at: str | None
    max_downhit: int
    max_uphit: int
    downhit_penalty_per_level: float
    uphit_bonus_per_level: float
    downhit_severe_after: int
    downhit_severe_base: float
    downhit_severe_multiplier: float


@dataclass(frozen=True, slots=True)
class CwlBonusAttackScore:
    cwl_round: int
    war_tag: str
    player_tag: str
    player_name: str
    attacker_townhall: int
    defender_tag: str
    defender_townhall: int
    stars: int
    destruction: float
    actual_score: float
    expected_score: float
    townhall_difference: int
    expected_lookup: str
    base_delta: float
    adjustment: float
    adjusted_delta: float
    star_gain: int
    flags: str


@dataclass(frozen=True, slots=True)
class CwlBonusPlayerSummary:
    player_tag: str
    player_name: str
    rank: int
    attack_count: int
    average_adjusted_delta: float
    total_adjusted_delta: float
    total_actual: float
    total_expected: float
    total_base_delta: float
    total_adjustment: float
    missed_attacks: int


@dataclass(frozen=True, slots=True)
class CwlBonusIneligiblePlayer:
    player_tag: str
    player_name: str
    missed_attacks: int
    expected_attacks: int
    used_attacks: int
    reason: str


@dataclass(frozen=True, slots=True)
class CwlBonusWarsSnapshot:
    observed_at: str
    clan_code: str
    seasons: tuple[str, ...]
    resolved_rounds: tuple[int, ...]
    resolved_war_tags: tuple[str, ...]
    settings: CwlBonusSettings
    summaries: tuple[CwlBonusPlayerSummary, ...]
    ineligible: tuple[CwlBonusIneligiblePlayer, ...]
    attacks: tuple[CwlBonusAttackScore, ...]
    warnings: tuple[str, ...]
    coverage_status: str
    resolved_war_ids: tuple[str, ...]
    completed_wars: int


@dataclass(frozen=True, slots=True)
class CwlThreadRegistration:
    clan_code: str
    clan_name: str
    clan_tag: str
    thread_id: int
    last_activity: str | None
    season: str | None = None


class CwlQueries:
    """Bounded snapshots for agent and other read consumers."""

    def __init__(
        self,
        history: CwlHistorySource,
        thread_state: Callable[[], Mapping[str, Any]],
        *,
        bonus_analysis: CwlBonusAnalysisSource | None = None,
        bonus_config: CwlBonusConfigSource | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self._history = history
        self._thread_state = thread_state
        self._bonus_analysis = bonus_analysis
        self._bonus_config = bonus_config
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def results(self, **arguments):
        """The feature-owned selection, scoring and selected-cohort summaries."""
        from .results import CwlResults
        return CwlResults(self).read(arguments)

    def result_snapshot(self, *, metric, **selection):
        """Preserve typed snapshots for retained reports and legacy score tools."""
        from .results import CwlResults
        return CwlResults(self).snapshot(metric, **selection)

    def seasonal_cohort(self, *, clan_code, season=None):
        """Collected group signups, separate from completed-war participants."""
        return self._history.seasonal_cohort(clan_code=clan_code, season=season)

    def participation(self, **selection):
        """Read stored league-war participation, including incomplete seasons."""
        return self._history.participation(**selection)

    def cache_revision(self):
        revision = getattr(self._history, 'cache_revision', None)
        version = revision() if callable(revision) else None
        if self._bonus_config is not None:
            revision = getattr(self._bonus_config, 'cache_revision', None)
            settings = revision() if callable(revision) else None
            return version + ':' + settings if version and isinstance(settings, str) else None
        return version

    def account_names(self):
        """Game account names recorded for family clans, excluding opponents."""
        return self._history.account_names()

    def latest_season(self, *, clan_code: str) -> str | None:
        """Latest stored season with completed wars for this clan, not one war."""
        if clan_code not in CWL_CLAN_NAMES:
            raise ValueError("Invalid CWL clan code")
        return max(self._history.bonus_seasons([clan_code]), default=None)

    def performance(
        self, *, history_limit: int = 3, season: str | None = None,
        clan_code: str | None = None,
    ) -> CwlPerformanceSnapshot:
        if type(history_limit) is not int or not 1 <= history_limit <= MAX_HISTORY_SEASONS:
            raise ValueError("Invalid CWL history limit")
        if season is not None and (
            not isinstance(season, str)
            or re.fullmatch(SEASON_KEY, season) is None
        ):
            raise ValueError("Invalid CWL season")
        if clan_code is not None and clan_code not in CWL_CLAN_NAMES:
            raise ValueError("Invalid CWL clan code")
        dataset = self._history.roster_history(
            history_limit, season=season, clan_code=clan_code,
        ) if season is not None or clan_code is not None else self._history.roster_history(history_limit)
        seasons = tuple(str(row["key"]) for row in dataset["seasons"])
        season_order = {
            season: index for index, season in enumerate(reversed(seasons), start=1)
        }
        profiles, latest_leagues = profiles_for_roster_history(dataset["wars"])
        metrics = build_ass_season_metrics(
            wars=dataset["wars"], roster=dataset["roster"], attacks=dataset["attacks"],
            season_order=season_order, profiles_by_clan=profiles,
        )
        multi_season = {
            (metric.clan_code, metric.player_tag): metric
            for metric in build_mega_ass_metrics(metrics)
        } if season is None else {}
        groups: dict[tuple[str, str], list[Any]] = defaultdict(list)
        for metric in metrics:
            groups[(metric.season, metric.clan_code)].append(metric)
        war_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for war in dataset["wars"]:
            war_groups[(str(war.get("cwl_season") or ""), str(war.get("clan_code") or ""))].append(war)

        summaries = []
        for key, group in groups.items():
            season, clan_code = key
            wars = war_groups[key]
            war_count = len({str(war.get("war_id") or "") for war in wars})
            summaries.append(CwlClanSeasonSummary(
                season=season, clan_code=clan_code,
                league=group[0].league or latest_leagues.get(clan_code, "Unknown"),
                latest_end_ts=max((int(war.get("end_ts") or 0) for war in wars), default=0),
                wars=war_count,
                accounts=len(group), attacks=sum(row.attacks for row in group),
                attacks_expected=sum(row.attacks_expected for row in group),
                complete=war_count >= 7,
            ))

        rows = []
        for metric in metrics:
            combined = multi_season.get((metric.clan_code, metric.player_tag))
            rows.append(CwlPerformanceRow(
                season=metric.season, clan_code=metric.clan_code, league=metric.league,
                profile_key=metric.profile.key, player_tag=metric.player_tag,
                player_name=metric.player_name, townhall=metric.townhall, wars=metric.wars,
                attacks=metric.attacks, attacks_expected=metric.attacks_expected, stars=metric.stars,
                average_destruction=metric.average_destruction, score=metric.score,
                rank=metric.rank, rank_total=metric.rank_total,
                multi_season_score=combined.score if combined else None,
                multi_season_rank=combined.rank if combined else None,
                multi_season_rank_total=combined.rank_total if combined else 0,
            ))

        clan_order = {code: index for index, code in enumerate(CWL_CLAN_NAMES)}
        summaries.sort(key=lambda row: (-season_order.get(row.season, 0), clan_order.get(row.clan_code, 999), row.clan_code))
        rows.sort(key=lambda row: (
            -season_order.get(row.season, 0), clan_order.get(row.clan_code, 999),
            row.rank if row.rank is not None else 999_999, row.player_name.casefold(), row.player_tag,
        ))
        observed_at = self._clock()
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        return CwlPerformanceSnapshot(
            observed_at=observed_at.astimezone(timezone.utc).isoformat(),
            history_limit=history_limit, seasons=seasons,
            clan_seasons=tuple(summaries), rows=tuple(rows),
        )



    def _chosen_wars(self, clan_code: str, war_ids: list[str]) -> list[dict[str, Any]]:
        if clan_code not in CWL_CLAN_NAMES:
            raise ValueError("Invalid CWL clan code")
        if (not isinstance(war_ids, (list, tuple)) or not 1 <= len(war_ids) <= SCORED_WARS_LIMIT
                or any(not isinstance(key, str) or not key.strip() or len(key) > 100
                       for key in war_ids)):
            raise CwlWarSelectionError(f"Choose between 1 and {SCORED_WARS_LIMIT} CWL war IDs.")
        keys = [key.strip().removeprefix("CWL:") for key in war_ids]
        if any(not key for key in keys) or len(set(keys)) != len(keys):
            raise CwlWarSelectionError("CWL war IDs must be unique and nonempty.")
        return self._history.scoring_wars(clan_code, keys)

    def ass_wars(self, *, clan_code: str, war_ids: list[str]) -> CwlAssWarsSnapshot:
        selected = self._chosen_wars(clan_code, war_ids)
        return score_ass_wars(clan_code, selected, self._clock())

    def bonus_wars(self, *, clan_code: str, war_ids: list[str]) -> CwlBonusWarsSnapshot:
        if self._bonus_analysis is None or self._bonus_config is None:
            raise CwlScoringSettingsMissing("CWL bonus scoring is not set up.")
        selected = self._chosen_wars(clan_code, war_ids)
        config, config_errors = self._bonus_config.load()
        if config is None:
            raise CwlScoringSettingsMissing(
                "CWL bonus settings are not set up or could not be used.", config_errors[:4])
        return score_bonus_wars(clan_code, selected, config, self._bonus_analysis, self._clock())

    def registered_threads(self) -> tuple[CwlThreadRegistration, ...]:
        registrations = []
        for raw_thread_id, value in self._thread_state().items():
            if not isinstance(value, Mapping):
                continue
            clan_name = str(value.get("clan_name") or "")
            clan_code = CLAN_CODES_BY_NAME.get(clan_name)
            try:
                thread_id = int(raw_thread_id)
            except (TypeError, ValueError):
                continue
            season = value.get("season")
            if clan_code is None or thread_id <= 0 or not isinstance(season, str) or not season:
                continue
            last_activity = value.get("last_activity")
            registrations.append(CwlThreadRegistration(
                clan_code=clan_code, clan_name=clan_name,
                clan_tag=CLAN_TAGS[clan_code], thread_id=thread_id,
                last_activity=str(last_activity) if last_activity else None,
                season=season,
            ))
        registrations.sort(key=lambda row: row.season or "", reverse=True)
        registrations.sort(key=lambda row: CLAN_ORDER.index(row.clan_code))
        return tuple(registrations)



def _flatten_bonus_wars(
    source: list[dict[str, Any]], clan_code: str,
) -> tuple[
    list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]],
]:
    wars: list[dict[str, Any]] = []
    roster: list[dict[str, Any]] = []
    attacks: list[dict[str, Any]] = []
    for value in source:
        war_id = str(value.get("war_id") or "")
        wars.append({
            key: item for key, item in value.items()
            if key not in {"roster", "attacks"}
        })
        roster.extend({
            **item, "war_id": war_id, "clan_code": clan_code,
        } for item in value.get("roster", ()))
        attacks.extend({
            **item, "war_id": war_id, "clan_code": clan_code,
        } for item in value.get("attacks", ()))
    return wars, roster, attacks


def _war_selection(selected: list[dict[str, Any]]):
    return (
        tuple(sorted({str(war["cwl_season"]) for war in selected})),
        tuple(sorted({int(war.get("cwl_round") or 0) for war in selected})),
        tuple(sorted({str(war["war_id"]) for war in selected})),
    )


def score_ass_wars(
    clan_code: str, selected: list[dict[str, Any]], observed: datetime,
) -> CwlAssWarsSnapshot:
    """Calculate one ASS projection over the complete chosen attack sample."""
    seasons, resolved_rounds, resolved_war_ids = _war_selection(selected)
    wars, roster, attacks = _flatten_bonus_wars(selected, clan_code)
    profiles, leagues = profiles_for_roster_history(wars)
    profile = profiles.get(clan_code)
    metrics = build_ass_season_metrics(
        wars=wars, roster=roster, attacks=attacks,
        season_order={seasons[0]: 1}, profiles_by_clan=profiles,
        combined_season=seasons[0],
    ) if profile is not None else []
    rows = tuple(CwlAssScopeRow(
        player_tag=metric.player_tag,
        player_name=metric.player_name,
        townhall=metric.townhall,
        wars=metric.wars,
        attacks=metric.attacks,
        attacks_expected=metric.attacks_expected,
        stars=metric.stars,
        average_destruction=metric.average_destruction,
        average_target_position=metric.average_target_position,
        average_target_distance=metric.average_target_distance,
        average_defensive_position=metric.average_defensive_position,
        ass_score=metric.score,
        rank=metric.rank,
        rank_total=metric.rank_total,
        projected_stars=metric.projected_stars,
        missed_stars=metric.missed_stars,
        missed_adjustment=metric.missed_adjustment,
        difficulty_adjustment=metric.difficulty_adjustment,
    ) for metric in sorted(metrics, key=lambda item: (
        item.rank if item.rank is not None else 999_999,
        item.player_name.casefold(), item.player_tag,
    )))
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return CwlAssWarsSnapshot(
        observed.astimezone(timezone.utc).isoformat(), clan_code,
        seasons, resolved_war_ids, resolved_rounds, len(resolved_war_ids),
        leagues.get(clan_code), profile.key if profile else None,
        profile.label if profile else None,
        profile.difficulty_weight if profile else None,
        profile.missed_mode if profile else None,
        "calculated_from_selected_scope", "selected_completed_wars", rows, tuple(attacks),
    )


def score_bonus_wars(
    clan_code: str, selected: list[dict[str, Any]], config: dict[str, Any],
    analysis: CwlBonusAnalysisSource, observed: datetime,
) -> CwlBonusWarsSnapshot:
    """Calculate combined bonus summaries and attacks from exactly these wars."""
    seasons, resolved_rounds, resolved_war_ids = _war_selection(selected)
    resolved_war_tags = tuple(key.removeprefix("CWL:") for key in resolved_war_ids)
    clan_settings = (config.get("clans") or {}).get(clan_code)
    if not isinstance(clan_settings, dict):
        raise CwlScoringSettingsMissing(f"CWL bonus settings are not set up for {clan_code}.")
    # Incomplete stored wars are told apart here; the analysis reports them only as text.
    for war in selected:
        require_scoring_evidence([war], war.get("roster", []), war.get("attacks", []))
    summary, ineligible, raw, warnings, errors = analysis.analyze_wars(
        clan_code, selected, config,
    )
    if errors:
        # With the wars complete, what is left is settings the clan lacks, such as Expected Scores.
        raise CwlScoringSettingsMissing(
            f"CWL bonus settings for {clan_code} lack what these wars need.", errors[:4])
    settings = CwlBonusSettings(
        revision=int(config.get("revision") or 0),
        updated_at=str(
            ((config.get("clan_meta") or {}).get(clan_code) or {}).get(
                "updated_at_utc"
            ) or ""
        ) or None,
        max_downhit=int(clan_settings["max_downhit"]),
        max_uphit=int(clan_settings["max_uphit"]),
        downhit_penalty_per_level=float(
            clan_settings["downhit_penalty_per_level"]
        ),
        uphit_bonus_per_level=float(clan_settings["uphit_bonus_per_level"]),
        downhit_severe_after=int(clan_settings["downhit_severe_after"]),
        downhit_severe_base=float(clan_settings["downhit_severe_base"]),
        downhit_severe_multiplier=float(
            clan_settings["downhit_severe_multiplier"]
        ),
    )
    attacks = tuple(CwlBonusAttackScore(
        cwl_round=int(row["round"]), war_tag=str(row["war_tag"]),
        player_tag=str(row["player_tag"]),
        player_name=str(row["player_name"]),
        attacker_townhall=int(row["attacker_th"]),
        defender_tag=str(row["defender_tag"]),
        defender_townhall=int(row["defender_th"]),
        stars=int(row["stars"]), destruction=float(row["destruction"]),
        actual_score=float(row["actual_score"]),
        expected_score=float(row["expected_score"]),
        townhall_difference=int(row["th_gap"]),
        expected_lookup=str(row["expected_lookup"]),
        base_delta=float(row["base_delta"]),
        adjustment=float(row["delta_adjustment"]),
        adjusted_delta=float(row["adjusted_delta"]),
        star_gain=int(row["star_gain"]), flags=str(row["flags"] or ""),
    ) for row in raw)
    summaries = tuple(CwlBonusPlayerSummary(
        player_tag=str(row["player_tag"]),
        player_name=str(row["player_name"]), rank=int(row["rank"]),
        attack_count=int(row["attack_count"]),
        average_adjusted_delta=float(row["avg_adjusted_delta"]),
        total_adjusted_delta=float(row["total_adjusted_delta"]),
        total_actual=float(row["total_actual"]),
        total_expected=float(row["total_expected"]),
        total_base_delta=float(row["total_base_delta"]),
        total_adjustment=float(row["total_adjustment"]),
        missed_attacks=int(row["missed_attacks"]),
    ) for row in summary)
    excluded = tuple(CwlBonusIneligiblePlayer(
        player_tag=str(row["player_tag"]),
        player_name=str(row["player_name"]),
        missed_attacks=int(row["missed_attacks"]),
        expected_attacks=int(row["expected_attacks"]),
        used_attacks=int(row["used_attacks"]), reason=str(row["reason"]),
    ) for row in ineligible)
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return CwlBonusWarsSnapshot(
        observed.astimezone(timezone.utc).isoformat(), clan_code, seasons,
        resolved_rounds, resolved_war_tags, settings, summaries, excluded, attacks,
        tuple(str(value) for value in warnings),
        "selected_scored_attacks" if attacks else "no_matching_scored_attacks",
        resolved_war_ids, len(resolved_war_ids),
    )
