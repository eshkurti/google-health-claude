"""What the tools return: one TypedDict per response, and the presentation rules.

The SDK turns each tool's return type into its outputSchema and checks every
answer against it, so these types are the contract with the model. Presentation
lives here, not in query.insights: paces as "m:ss" text plus whole seconds
(models misread decimal minutes such as 6.772 as "6:77"), and 0..1 ratios as
percentages.

TypedDict comes from typing_extensions: pydantic (under the SDK) refuses
typing.TypedDict before Python 3.12.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

from typing_extensions import NotRequired, TypedDict

from ..query.health import Run
from ..query.insights import (
    DataStatus,
    Recovery,
    RunSelection,
    Trend,
    WeekComparison,
)
from ..query.models import Note, PersonalBest, RunFacts, RunSplit
from .autopull import DISABLED, PullReport, PullStatus

# -- presentation --------------------------------------------------------------------------


def pace_seconds(min_per_km: float | None) -> int | None:
    """Decimal minutes per km as whole seconds, half up (6.772 -> 406, 7.825 -> 470).

    Decimal on the float's shortest repr, so the CSV's 3-decimal value is rounded,
    not its binary approximation (round() would also round 469.5 half to even).
    """
    if min_per_km is None:
        return None
    return int((Decimal(repr(min_per_km)) * 60).quantize(Decimal(1), ROUND_HALF_UP))


def pace_text(seconds: int | None) -> str | None:
    """Whole seconds per km as "m:ss" (406 -> "6:46", 360 -> "6:00", never "5:60")."""
    if seconds is None:
        return None
    return f"{seconds // 60}:{seconds % 60:02d}"


def percent(share: float | None) -> float | None:
    """A 0..1 ratio from the CSVs as a percentage with 1 decimal (0.065 -> 6.5)."""
    return None if share is None else round(share * 100, 1)


def _plain(answer: object) -> dict[str, Any]:
    """A frozen dataclass from query.insights as the JSON-shaped dict of its fields."""
    return dataclasses.asdict(cast(Any, answer))


def _with_pull(out: dict[str, Any], pull: PullReport) -> dict[str, Any]:
    """Adds auto-pull's two fields to data_freshness, and its caveat after the tool's own."""
    freshness = out["data_freshness"]
    freshness["last_pull_utc"] = pull.last_pull_utc
    freshness["pull_status"] = pull.status
    out["caveats"] = [*out["caveats"], *pull.caveats(freshness["last_fetch_utc"])]
    return out


# -- shared --------------------------------------------------------------------------------


class DataFreshnessOut(TypedDict):
    last_day: str | None
    complete_through: str | None
    last_fetch_utc: str | None
    last_pull_utc: str | None
    pull_status: PullStatus


class NoteOut(TypedDict):
    date: str | None
    rpe_1_10: str | None
    feeling: str | None
    pain: str | None
    shoes: str | None
    other: str | None


def _note(note: Note) -> NoteOut:
    return cast(NoteOut, _plain(note))


# -- get_data_status -----------------------------------------------------------------------


class DayMissingOut(TypedDict):
    date: str
    missing: list[str]


class CountsOut(TypedDict):
    training_runs: int
    auto_detected_runs: int
    main_sleeps: int
    naps: int
    notes: int


class DataStatusOut(TypedDict):
    first_day: str | None
    last_day: str | None
    complete_through: str | None
    partial_days: list[str]
    missing_days: list[str]
    last_fetch_utc: str | None
    last_pull_utc: str | None
    pull_status: PullStatus
    days_with_data: int
    days_missing_metrics: list[DayMissingOut]
    counts: CountsOut
    caveats: list[str]


def data_status(status: DataStatus, pull: PullReport = DISABLED) -> DataStatusOut:
    out = _plain(status)
    out["last_pull_utc"] = pull.last_pull_utc
    out["pull_status"] = pull.status
    out["caveats"] = [*status.caveats, *pull.caveats(status.last_fetch_utc)]
    return cast(DataStatusOut, out)


# -- check_recovery ------------------------------------------------------------------------


class SignalOut(TypedDict):
    value: float | None
    baseline_median_28d: float | None
    delta: float | None
    baseline_days: int
    outlier: bool | None


class SignalsOut(TypedDict):
    resting_hr_bpm: SignalOut
    hrv_ms: SignalOut
    spo2_avg_pct: SignalOut
    resp_rate_brpm: SignalOut
    sleep_temp_vs_baseline_c: SignalOut


class SleepSignalOut(TypedDict):
    value: float | None
    baseline_median_28d: float | None
    delta: float | None


class RecoverySleepOut(TypedDict):
    bed_local: str | None
    wake_local: str | None
    baseline_days: int
    asleep_h: SleepSignalOut
    sleep_efficiency_pct: SleepSignalOut
    sleep_deep_min: SleepSignalOut
    sleep_rem_min: SleepSignalOut
    sleep_awake_min: SleepSignalOut


class LastRunOut(TypedDict):
    workout_id: str
    date: str
    distance_km: float | None
    days_before: int


class LoadOut(TypedDict):
    run_km_7d: float
    run_km_7d_avg_prev_28d: float | None
    runs_7d: int
    runs_7d_avg_prev_28d: float | None
    azm_points_7d: float | None
    azm_points_7d_avg_prev_28d: float | None
    days_with_data_7d: int
    days_with_data_prev_28d: int
    last_run: LastRunOut | None


class RecoveryOut(TypedDict):
    date: str
    date_was_defaulted: bool
    is_partial: bool
    signals: SignalsOut
    sleep: RecoverySleepOut | None
    load: LoadOut
    notes: list[NoteOut]
    missing_metrics: list[str]
    data_freshness: DataFreshnessOut
    caveats: list[str]


def recovery(answer: Recovery, pull: PullReport = DISABLED) -> RecoveryOut:
    return cast(RecoveryOut, _with_pull(_plain(answer), pull))


# -- compare_weeks -------------------------------------------------------------------------


class WeekChangeOut(TypedDict):
    runs: int | None
    run_km: float | None
    long_run_km: float | None
    run_duration_min: float | None
    run_avg_hr_bpm: float | None
    run_hard_share_pct: float | None
    azm_points: float | None
    sleep_h_avg: float | None
    resting_hr_avg_bpm: float | None
    hrv_avg_ms: float | None
    hrv_avg_ex_outliers_ms: float | None
    weight_kg_avg: float | None


class WeekOut(TypedDict):
    week_start: str
    week_end: str | None
    is_complete: bool | None
    days_with_data: int | None
    runs: int | None
    run_km: float | None
    long_run_km: float | None
    run_duration_min: float | None
    run_avg_hr_bpm: float | None
    run_hard_share_pct: float | None
    azm_points: float | None
    sleep_h_avg: float | None
    resting_hr_avg_bpm: float | None
    hrv_avg_ms: float | None
    hrv_avg_ex_outliers_ms: float | None
    weight_kg_avg: float | None
    change_vs_previous: WeekChangeOut | None


class OutlierDayOut(TypedDict):
    date: str
    signals: dict[str, SignalOut]  # only the flagged ones: resting_hr_bpm, hrv_ms, spo2_avg_pct


class WeekComparisonOut(TypedDict):
    weeks: list[WeekOut]
    missing_days: list[str]
    partial_days: list[str]
    hrv_outlier_days: list[str]
    outlier_days: list[OutlierDayOut]
    data_freshness: DataFreshnessOut
    caveats: list[str]


def week_comparison(answer: WeekComparison, pull: PullReport = DISABLED) -> WeekComparisonOut:
    return cast(WeekComparisonOut, _with_pull(_plain(answer), pull))


# -- get_runs ------------------------------------------------------------------------------


class FactsOut(TypedDict):
    first_km_pace_per_km: str | None
    first_km_pace_s_per_km: int | None
    fastest_km_pace_per_km: str | None
    fastest_km_pace_s_per_km: int | None
    slowest_km_pace_per_km: str | None
    slowest_km_pace_s_per_km: int | None
    pace_fade_s_per_km: float | None
    slow_km_count: int | None
    hr_second_half_minus_first_half_bpm: float | None
    walk_s: float | None
    gps_gap_total_s: float | None
    avg_hr_delta_vs_previous_run_bpm: float | None
    avg_hr_delta_vs_4wk_avg_bpm: float | None


class SplitOut(TypedDict):
    km_no: int
    distance_km: float | None
    duration_s: float | None
    pace_per_km: str | None
    pace_s_per_km: int | None
    avg_hr_bpm: float | None
    max_hr_bpm: float | None


class RunOut(TypedDict):
    workout_id: str
    date: str | None
    start_local: str | None
    is_training: bool | None
    has_gps: bool | None
    is_partial: bool | None
    distance_km: float | None
    duration_min: float | None
    pace_per_km: str | None
    pace_s_per_km: int | None
    avg_hr_bpm: float | None
    peak_hr_bpm: float | None
    hard_share_pct: float | None
    azm_points: float | None
    cadence_spm: float | None
    elevation_gain_m: float | None
    run_vo2max: float | None
    facts: FactsOut | None
    splits_count: NotRequired[int]  # without include_splits
    splits: NotRequired[list[SplitOut]]  # with include_splits, in place of splits_count
    notes: list[NoteOut]


class RunSummaryOut(TypedDict):
    runs_matched: int
    runs_returned: int
    total_km: float | None
    longest_km: float | None
    longest_date: str | None


class PersonalBestOut(TypedDict):
    record: str
    target_km: float | None
    workout_id: str | None
    date: str | None
    distance_km: float | None
    duration_s: float | None
    pace_per_km: str | None
    pace_s_per_km: int | None


class RunListOut(TypedDict):
    runs: list[RunOut]
    summary: RunSummaryOut
    personal_bests_all_time: list[PersonalBestOut]
    data_freshness: DataFreshnessOut
    caveats: list[str]


def _paces(prefix: str, min_per_km: float | None) -> dict[str, Any]:
    seconds = pace_seconds(min_per_km)
    return {f"{prefix}pace_per_km": pace_text(seconds), f"{prefix}pace_s_per_km": seconds}


def _facts(facts: RunFacts | None) -> FactsOut | None:
    if facts is None:
        return None
    return cast(
        FactsOut,
        {
            **_paces("first_km_", facts.first_km_pace_min_km),
            **_paces("fastest_km_", facts.fastest_km_pace_min_km),
            **_paces("slowest_km_", facts.slowest_km_pace_min_km),
            "pace_fade_s_per_km": facts.pace_fade_s_per_km,
            "slow_km_count": facts.slow_km_count,
            "hr_second_half_minus_first_half_bpm": facts.hr_second_half_minus_first_half_bpm,
            "walk_s": facts.walk_s,
            "gps_gap_total_s": facts.gps_gap_total_s,
            "avg_hr_delta_vs_previous_run_bpm": facts.avg_hr_delta_vs_previous_run_bpm,
            "avg_hr_delta_vs_4wk_avg_bpm": facts.avg_hr_delta_vs_4wk_avg_bpm,
        },
    )


def _split(split: RunSplit) -> SplitOut:
    return cast(
        SplitOut,
        {
            "km_no": split.km_no,
            "distance_km": split.distance_km,
            "duration_s": split.duration_s,
            **_paces("", split.pace_min_km),
            "avg_hr_bpm": split.avg_hr_bpm,
            "max_hr_bpm": split.max_hr_bpm,
        },
    )


def _run(run: Run, notes: Sequence[Note], with_splits: bool) -> RunOut:
    w = run.workout
    shaped: dict[str, Any] = {
        "workout_id": w.id,
        "date": w.date,
        "start_local": w.start_local,
        "is_training": w.is_training,
        "has_gps": w.has_gps,
        "is_partial": run.is_partial,
        "distance_km": w.distance_km,
        "duration_min": w.duration_min,
        **_paces("", w.pace_min_km),
        "avg_hr_bpm": w.avg_hr_bpm,
        "peak_hr_bpm": w.peak_hr_bpm,
        "hard_share_pct": percent(w.hard_share),
        "azm_points": w.azm_points,
        "cadence_spm": w.cadence_spm,
        "elevation_gain_m": w.elevation_gain_m,
        "run_vo2max": w.run_vo2max,
        "facts": _facts(run.facts),
    }
    if with_splits:
        shaped["splits"] = [_split(s) for s in run.splits]
    else:
        shaped["splits_count"] = len(run.splits)
    shaped["notes"] = [_note(n) for n in notes]
    return cast(RunOut, shaped)


def _best(best: PersonalBest) -> PersonalBestOut:
    return cast(
        PersonalBestOut,
        {
            "record": best.record,
            "target_km": best.target_km,
            "workout_id": best.workout_id,
            "date": best.date,
            "distance_km": best.distance_km,
            "duration_s": best.duration_s,
            **_paces("", best.pace_min_km),
        },
    )


def run_list(answer: RunSelection, with_splits: bool, pull: PullReport = DISABLED) -> RunListOut:
    out = {
        "runs": [_run(e.run, e.notes, with_splits) for e in answer.runs],
        "summary": {
            "runs_matched": answer.runs_matched,
            "runs_returned": answer.runs_returned,
            "total_km": answer.total_km,
            "longest_km": answer.longest_km,
            "longest_date": answer.longest_date,
        },
        "personal_bests_all_time": [_best(b) for b in answer.personal_bests_all_time],
        "data_freshness": _plain(answer.data_freshness),
        "caveats": list(answer.caveats),
    }
    return cast(RunListOut, _with_pull(out, pull))


# -- get_trend -----------------------------------------------------------------------------

# A day row is {"date", "is_partial", <metric>...}; a week row is {"week_start",
# "days_with_data", "has_partial_days", <metric>, <metric>_n...}. The metric keys
# depend on the request, so rows are plain dicts in the schema.
TrendRow = dict[str, str | int | float | bool | None]


class StatsOut(TypedDict):
    n: int
    mean: float | None
    median: float | None
    min: float | None
    min_date: str | None
    max: float | None
    max_date: str | None


class TrendOut(TypedDict):
    group_by: str
    start_date: str
    end_date: str
    rows: list[TrendRow]
    stats: dict[str, StatsOut]
    missing_days: list[str]
    data_freshness: DataFreshnessOut
    caveats: list[str]


def _trend_rows(answer: Trend) -> list[TrendRow]:
    if answer.group_by == "day":
        return [{"date": d.date, "is_partial": d.is_partial, **d.values} for d in answer.days]
    rows: list[TrendRow] = []
    for week in answer.weeks:
        row: TrendRow = {
            "week_start": week.week_start,
            "days_with_data": week.days_with_data,
            "has_partial_days": week.has_partial_days,
        }
        for metric, mean in week.means.items():
            row[metric] = mean
            row[f"{metric}_n"] = week.counts[metric]
        rows.append(row)
    return rows


def trend(answer: Trend, pull: PullReport = DISABLED) -> TrendOut:
    out = {
        "group_by": answer.group_by,
        "start_date": answer.start_date,
        "end_date": answer.end_date,
        "rows": _trend_rows(answer),
        "stats": {m: cast(StatsOut, _plain(s)) for m, s in answer.stats.items()},
        "missing_days": list(answer.missing_days),
        "data_freshness": _plain(answer.data_freshness),
        "caveats": list(answer.caveats),
    }
    return cast(TrendOut, _with_pull(out, pull))
