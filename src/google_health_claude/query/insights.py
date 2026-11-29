"""Answers to the questions behind the MCP server's tools, computed from HealthData.

Pure functions over a HealthData: no wall clock ("today" is the latest day in
the data), no output, nothing cached. Each returns a frozen dataclass whose
fields are the numbers a tool reports; presentation (pace text, percentages of
pace) is left to the caller. Rules, from docs/mcp-spec.md:

- Missing is None, never 0. A day with data is a row of daily.csv; a calendar
  day between the first and last such day without one is a missing day.
- Values are rounded to 3 decimals, like the CSVs; every float sum uses math.fsum.
- Caveats are plain sentences that never quote a note's text.

QueryError carries a message meant for the model (no cell values, no paths).
"""

from __future__ import annotations

import dataclasses
import math
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from .health import HealthData, Run
from .models import Day, DayQuality, Note, PersonalBest, SleepSession, Week

BASELINE_DAYS = 28  # the window of quality.csv's outlier flags
BASELINE_MIN_VALUES = 14
LOAD_DAYS = 7
LIST_LIMIT = 31  # data_status lists at most this many missing days
MAX_TREND_DAYS = 120
MAX_RUNS_WITH_SPLITS = 10

DAILY_METRICS = (
    "steps",
    "distance_km",
    "active_kcal",
    "resting_hr_bpm",
    "hrv_ms",
    "hrv_deep_rmssd_ms",
    "spo2_avg_pct",
    "resp_rate_brpm",
    "sleep_temp_vs_baseline_c",
    "vo2max",
    "azm_points",
    "sedentary_min",
    "weight_kg",
)
# Trend name -> SleepSession field, from the main sleep dated by its wake-up day.
SLEEP_METRICS = {
    "asleep_h": "asleep_h",
    "time_in_bed_min": "time_in_bed_min",
    "sleep_efficiency_pct": "efficiency_pct",
    "sleep_deep_min": "deep_min",
    "sleep_rem_min": "rem_min",
    "sleep_light_min": "light_min",
    "sleep_awake_min": "awake_min",
    "sleep_latency_min": "latency_min",
}
METRICS = (*DAILY_METRICS, *SLEEP_METRICS)

# Recovery signal -> its outlier flag in quality.csv (None: the data defines no flag).
SIGNALS: dict[str, str | None] = {
    "resting_hr_bpm": "resting_hr_outlier",
    "hrv_ms": "hrv_outlier",
    "spo2_avg_pct": "spo2_outlier",
    "resp_rate_brpm": None,
    "sleep_temp_vs_baseline_c": None,
}
# Recovery sleep metric -> SleepSession field.
SLEEP_SIGNALS = {
    "asleep_h": "asleep_h",
    "sleep_efficiency_pct": "efficiency_pct",
    "sleep_deep_min": "deep_min",
    "sleep_rem_min": "rem_min",
    "sleep_awake_min": "awake_min",
}
NO_DATA = "There is no data yet. Call get_data_status to see what the data holds."
NOTES_CAVEAT = "notes.csv not found; no notes available."
META_CAVEAT = "Last fetch time unknown (_meta.json not available)."


class QueryError(Exception):
    """A question the data cannot answer; the message says why and what to do next."""


# -- shared -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DataFreshness:
    last_day: str | None
    complete_through: str | None
    last_fetch_utc: str | None


@dataclass(frozen=True, slots=True)
class _Data:
    """What every answer needs: the days with data, their checks and the freshness."""

    days: tuple[Day, ...]
    quality: Mapping[str, DayQuality]
    freshness: DataFreshness
    first_day: str | None
    caveats: tuple[str, ...]  # about the data as a whole (the fetch time)

    def covers(self) -> str:
        return f"the data covers {self.first_day} to {self.freshness.last_day}"


def _load(h: HealthData) -> _Data:
    days = tuple(h.daily())
    quality = h.quality()
    settled = [q.date for q in quality if q.is_partial is False]
    try:
        fetched = h.last_fetch_utc()
    except (OSError, ValueError):  # unreadable or not JSON: say so, do not fail
        fetched = None
    return _Data(
        days=days,
        quality={q.date: q for q in quality},
        freshness=DataFreshness(
            last_day=quality[-1].date if quality else None,
            complete_through=settled[-1] if settled else None,
            last_fetch_utc=fetched,
        ),
        first_day=quality[0].date if quality else None,
        caveats=() if fetched else (META_CAVEAT,),
    )


def _iso(day: date) -> str:
    return day.isoformat()


def _day(text: str) -> date:
    return date.fromisoformat(text)


def _calendar(start: str, end: str) -> list[str]:
    first, last = _day(start), _day(end)
    return [_iso(first + timedelta(days=i)) for i in range((last - first).days + 1)]


def _r3(value: float | None) -> float | None:
    return None if value is None else round(value, 3)


def _median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 3) if values else None


def _mean(values: Sequence[float]) -> float | None:
    return round(math.fsum(values) / len(values), 3) if values else None


def _delta(value: float | None, base: float | None) -> float | None:
    return None if value is None or base is None else round(value - base, 3)


def _present(values: Iterable[float | None]) -> list[float]:
    return [v for v in values if v is not None]


def _span(days: Sequence[str]) -> str:
    """'2026-10-24 is' or '2026-10-24 to 2026-10-26 are' (partial days are consecutive)."""
    return f"{days[0]} is" if len(days) == 1 else f"{days[0]} to {days[-1]} are"


def _join(parts: Sequence[str]) -> str:
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def _partial_caveat(days: Sequence[str]) -> list[str]:
    if not days:
        return []
    its = "its values" if len(days) == 1 else "their values"
    return [f"{_span(days)} partial; {its} can still change."]


def _missing_between(data: _Data, start: str, end: str) -> list[str]:
    """Calendar days in [start, end] and inside the data's span that have no data."""
    if data.first_day is None or data.freshness.last_day is None:
        return []
    start, end = max(start, data.first_day), min(end, data.freshness.last_day)
    if start > end:
        return []
    have = {d.date for d in data.days}
    return [day for day in _calendar(start, end) if day not in have]


def _range_caveats(data: _Data, start: str, end: str, rows: int) -> list[str]:
    """'No data between' for an empty range, else whether it reaches outside the data."""
    if data.first_day is None or data.freshness.last_day is None:
        return ["There is no data yet."]
    if rows == 0:
        return [f"No data between {start} and {end}; {data.covers()}."]
    caveats = []
    if start < data.first_day:
        caveats.append(f"The data starts on {data.first_day}; earlier days are unknown, not zero.")
    if end > data.freshness.last_day:
        last = data.freshness.last_day
        caveats.append(f"The data ends on {last}; later days are unknown, not zero.")
    return caveats


def _notes_caveat(h: HealthData) -> list[str]:
    return [] if h.has_notes() else [NOTES_CAVEAT]


def _main_sleeps(h: HealthData, start: date, end: date) -> dict[str, SleepSession]:
    """The main sleep of each wake-up day in the range (the first if there are several)."""
    found: dict[str, SleepSession] = {}
    for night in h.sleep(start, end):
        if night.sleep.is_main and night.sleep.date is not None:
            found.setdefault(night.sleep.date, night.sleep)
    return found


def _training(run: Run) -> bool:
    return run.workout.is_training is True


# -- data_status ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DayMissing:
    date: str
    missing: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Counts:
    training_runs: int
    auto_detected_runs: int
    main_sleeps: int
    naps: int
    notes: int


@dataclass(frozen=True, slots=True)
class DataStatus:
    first_day: str | None
    last_day: str | None
    complete_through: str | None
    partial_days: tuple[str, ...]
    missing_days: tuple[str, ...]  # the LIST_LIMIT most recent
    last_fetch_utc: str | None
    days_with_data: int
    days_missing_metrics: tuple[DayMissing, ...]  # the LIST_LIMIT most recent
    counts: Counts
    caveats: tuple[str, ...]


def data_status(h: HealthData) -> DataStatus:
    """How far the data reaches and how far it can be trusted."""
    data = _load(h)
    last = data.freshness.last_day
    missing = _missing_between(data, data.first_day or "", last or "")
    gaps = [
        DayMissing(q.date, tuple(q.missing_metrics.split(";")))
        for q in data.quality.values()
        if q.missing_metrics
    ]
    caveats = []
    if len(missing) > LIST_LIMIT:
        caveats.append(
            f"{len(missing)} days have no data at all; "
            f"missing_days lists the {LIST_LIMIT} most recent."
        )
    if len(gaps) > LIST_LIMIT:
        caveats.append(
            f"{len(gaps)} days miss some metrics; "
            f"days_missing_metrics lists the {LIST_LIMIT} most recent."
        )
    runs = h.runs()
    nights = h.sleep()
    training = sum(1 for r in runs if _training(r))
    counts = Counts(
        training_runs=training,
        auto_detected_runs=len(runs) - training,
        main_sleeps=sum(1 for n in nights if n.sleep.is_main),
        naps=sum(1 for n in nights if n.sleep.is_main is False),
        notes=len(h.notes()),
    )
    return DataStatus(
        first_day=data.first_day,
        last_day=last,
        complete_through=data.freshness.complete_through,
        partial_days=tuple(q.date for q in data.quality.values() if q.is_partial),
        missing_days=tuple(missing[-LIST_LIMIT:]),
        last_fetch_utc=data.freshness.last_fetch_utc,
        days_with_data=len(data.days),
        days_missing_metrics=tuple(gaps[-LIST_LIMIT:]),
        counts=counts,
        caveats=(*caveats, *_notes_caveat(h), *data.caveats),
    )


# -- recovery ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Signal:
    value: float | None
    baseline_median_28d: float | None
    delta: float | None
    baseline_days: int
    outlier: bool | None  # copied from quality.csv; None where it defines no flag


@dataclass(frozen=True, slots=True)
class Signals:
    resting_hr_bpm: Signal
    hrv_ms: Signal
    spo2_avg_pct: Signal
    resp_rate_brpm: Signal
    sleep_temp_vs_baseline_c: Signal


@dataclass(frozen=True, slots=True)
class SleepSignal:
    value: float | None
    baseline_median_28d: float | None
    delta: float | None


@dataclass(frozen=True, slots=True)
class RecoverySleep:
    bed_local: str | None
    wake_local: str | None
    baseline_days: int  # main sleeps in the 28 days before
    asleep_h: SleepSignal
    sleep_efficiency_pct: SleepSignal
    sleep_deep_min: SleepSignal
    sleep_rem_min: SleepSignal
    sleep_awake_min: SleepSignal


@dataclass(frozen=True, slots=True)
class LastRun:
    workout_id: str
    date: str
    distance_km: float | None
    days_before: int


@dataclass(frozen=True, slots=True)
class Load:
    run_km_7d: float
    run_km_7d_avg_prev_28d: float | None
    runs_7d: int
    runs_7d_avg_prev_28d: float | None
    azm_points_7d: float | None
    azm_points_7d_avg_prev_28d: float | None
    days_with_data_7d: int
    days_with_data_prev_28d: int
    last_run: LastRun | None


@dataclass(frozen=True, slots=True)
class Recovery:
    date: str
    date_was_defaulted: bool
    is_partial: bool
    signals: Signals
    sleep: RecoverySleep | None
    load: Load
    notes: tuple[Note, ...]
    missing_metrics: tuple[str, ...]
    data_freshness: DataFreshness
    caveats: tuple[str, ...]


def _recovery_day(data: _Data, day: date | None) -> tuple[Day, bool]:
    """The day to check, and whether it was defaulted; QueryError when it has no data."""
    if day is None:
        for row in reversed(data.days):
            if row.resting_hr_bpm is not None or row.hrv_ms is not None:
                return row, True
        raise QueryError(
            "No day in the data has resting heart rate or HRV. "
            "Call get_data_status to see what the data holds."
        )
    wanted = _iso(day)
    for row in data.days:
        if row.date == wanted:
            return row, False
    first, last = data.first_day, data.freshness.last_day
    if first is None or last is None:
        raise QueryError(NO_DATA)
    if wanted > last:
        raise QueryError(
            f"No data for {wanted}: the data ends on {last} (final through "
            f"{data.freshness.complete_through}). Call check_recovery without a date for "
            "the latest day, or tell the user the data has not been fetched yet."
        )
    if wanted < first:
        raise QueryError(
            f"No data for {wanted}: the data starts on {first}. "
            f"Call check_recovery with a date from {first} on."
        )
    before = max(d.date for d in data.days if d.date < wanted)
    after = min(d.date for d in data.days if d.date > wanted)
    raise QueryError(
        f"No data for {wanted} (a day with no data at all). "
        f"Nearest days with data: {before} and {after}."
    )


def _history(data: _Data, row: Day) -> list[Day]:
    """The days with data in the 28 days before ``row``: the window of every baseline."""
    start = _iso(_day(row.date) - timedelta(days=BASELINE_DAYS))
    return [d for d in data.days if start <= d.date < row.date]


def _signals(data: _Data, row: Day, history: Sequence[Day]) -> Signals:
    flags = data.quality.get(row.date)
    made = {}
    for name, flag in SIGNALS.items():
        value: float | None = getattr(row, name)
        past = _present(getattr(d, name) for d in history)
        base = _median(past) if len(past) >= BASELINE_MIN_VALUES else None
        outlier = getattr(flags, flag) if flag and flags else None
        made[name] = Signal(value, base, _delta(value, base), len(past), outlier)
    return Signals(**made)


def _recovery_sleep(h: HealthData, day: date) -> RecoverySleep | None:
    sleeps = _main_sleeps(h, day - timedelta(days=BASELINE_DAYS), day)
    tonight = sleeps.pop(_iso(day), None)
    if tonight is None:
        return None
    made = {}
    for name, column in SLEEP_SIGNALS.items():
        value: float | None = getattr(tonight, column)
        past = _present(getattr(s, column) for s in sleeps.values())
        base = _median(past) if len(past) >= BASELINE_MIN_VALUES else None
        made[name] = SleepSignal(value, base, _delta(value, base))
    return RecoverySleep(tonight.bed_local, tonight.wake_local, len(sleeps), **made)


def _per_week(total: float, days: int) -> float | None:
    """A typical 7 days: the mean daily value over the days with data, times 7."""
    return round(total / days * LOAD_DAYS, 1) if days else None


def _load_7d(h: HealthData, data: _Data, day: date) -> Load:
    week_start = day - timedelta(days=LOAD_DAYS - 1)
    prev_start, prev_end = week_start - timedelta(days=BASELINE_DAYS), week_start - timedelta(1)
    runs = [r for r in h.runs(end=day) if _training(r) and r.workout.date]
    runs.sort(key=lambda r: (r.workout.date or "", r.workout.start_local or ""))
    week_runs = [r for r in runs if (r.workout.date or "") >= _iso(week_start)]
    prev_runs = [r for r in runs if _iso(prev_start) <= (r.workout.date or "") < _iso(week_start)]
    week_days = [d for d in data.days if _iso(week_start) <= d.date <= _iso(day)]
    prev_days = [d for d in data.days if _iso(prev_start) <= d.date <= _iso(prev_end)]
    week_azm = _present(d.azm_points for d in week_days)
    prev_azm = _present(d.azm_points for d in prev_days)
    last = runs[-1] if runs else None
    return Load(
        run_km_7d=round(math.fsum(r.workout.distance_km or 0.0 for r in week_runs), 3),
        run_km_7d_avg_prev_28d=_per_week(
            math.fsum(r.workout.distance_km or 0.0 for r in prev_runs), len(prev_days)
        ),
        runs_7d=len(week_runs),
        runs_7d_avg_prev_28d=_per_week(len(prev_runs), len(prev_days)),
        azm_points_7d=round(math.fsum(week_azm), 3) if week_azm else None,
        azm_points_7d_avg_prev_28d=_per_week(math.fsum(prev_azm), len(prev_azm)),
        days_with_data_7d=len(week_days),
        days_with_data_prev_28d=len(prev_days),
        last_run=None
        if last is None or last.workout.date is None
        else LastRun(
            last.workout.id,
            last.workout.date,
            last.workout.distance_km,
            (day - _day(last.workout.date)).days,
        ),
    )


def _recovery_caveats(
    row: Day, signals: Signals, sleep: RecoverySleep | None, history: Sequence[Day], load: Load
) -> list[str]:
    caveats = _partial_caveat([row.date] if row.is_partial else [])
    absent = [name for name in SIGNALS if getattr(signals, name).value is None]
    if absent:
        caveats.append(f"No value on {row.date} for {', '.join(absent)}.")
    if sleep is None:
        caveats.append(f"No main sleep ended on {row.date}; sleep is null.")
    if not history:
        caveats.append(f"There is no data in the 28 days before {row.date}; baselines are null.")
    elif len(history) < BASELINE_DAYS:
        caveats.append(
            f"Baselines use {len(history)} days of history "
            f"({history[0].date} to {history[-1].date}), not 28."
        )
    if load.days_with_data_7d < LOAD_DAYS:
        caveats.append(f"The 7-day load window has data on {load.days_with_data_7d} of 7 days.")
    prev = load.days_with_data_prev_28d
    if prev == 0:
        caveats.append(
            "The 28 days before the load window have no data; the load averages are null."
        )
    elif prev < BASELINE_DAYS:
        days = "1 day" if prev == 1 else f"{prev} days"
        caveats.append(f"The 28 days before the load window have data on {days} only.")
    return caveats


def recovery(h: HealthData, day: date | None = None) -> Recovery:
    """One morning's recovery signals against the user's own baseline, with load and notes.

    ``day`` None means the latest day with resting heart rate or HRV.
    """
    data = _load(h)
    row, defaulted = _recovery_day(data, day)
    when = _day(row.date)
    history = _history(data, row)
    signals = _signals(data, row, history)
    sleep = _recovery_sleep(h, when)
    load = _load_7d(h, data, when)
    flags = data.quality.get(row.date)
    missing = flags.missing_metrics if flags and flags.missing_metrics else ""
    return Recovery(
        date=row.date,
        date_was_defaulted=defaulted,
        is_partial=bool(row.is_partial),
        signals=signals,
        sleep=sleep,
        load=load,
        notes=tuple(h.notes(when - timedelta(days=1), when)),
        missing_metrics=tuple(missing.split(";")) if missing else (),
        data_freshness=data.freshness,
        caveats=(
            *_recovery_caveats(row, signals, sleep, history, load),
            *_notes_caveat(h),
            *data.caveats,
        ),
    )


# -- compare_weeks -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WeekChange:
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


@dataclass(frozen=True, slots=True)
class WeekRow:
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
    change_vs_previous: WeekChange | None


@dataclass(frozen=True, slots=True)
class OutlierDay:
    date: str
    signals: Mapping[str, Signal]  # only the flagged signals, as check_recovery gives them


@dataclass(frozen=True, slots=True)
class WeekComparison:
    weeks: tuple[WeekRow, ...]  # oldest first
    missing_days: tuple[str, ...]
    partial_days: tuple[str, ...]
    hrv_outlier_days: tuple[str, ...]
    outlier_days: tuple[OutlierDay, ...]  # oldest first
    data_freshness: DataFreshness
    caveats: tuple[str, ...]


def _pct(share: float | None) -> float | None:
    return None if share is None else round(share * 100, 1)


def _week_row(week: Week, before: WeekRow | None) -> WeekRow:
    row = WeekRow(
        week.week_start,
        week.week_end,
        week.is_complete,
        week.days_with_data,
        week.runs,
        week.run_km,
        week.long_run_km,
        week.run_duration_min,
        week.run_avg_hr_bpm,
        _pct(week.run_hard_share),
        week.azm_points,
        week.sleep_h_avg,
        week.resting_hr_avg_bpm,
        week.hrv_avg_ms,
        week.hrv_avg_ex_outliers_ms,
        week.weight_kg_avg,
        None,
    )
    if before is None or _iso(_day(before.week_start) + timedelta(7)) != week.week_start:
        return row  # the first week shown, or the week before has no data
    return dataclasses.replace(row, change_vs_previous=_change(row, before))


def _change(row: WeekRow, before: WeekRow) -> WeekChange:
    """Each field minus the week before's; None when either is None."""

    def minus(field: str) -> float | None:
        return _delta(getattr(row, field), getattr(before, field))

    runs = None if row.runs is None or before.runs is None else row.runs - before.runs
    return WeekChange(
        runs=runs,
        run_km=minus("run_km"),
        long_run_km=minus("long_run_km"),
        run_duration_min=minus("run_duration_min"),
        run_avg_hr_bpm=minus("run_avg_hr_bpm"),
        run_hard_share_pct=minus("run_hard_share_pct"),
        azm_points=minus("azm_points"),
        sleep_h_avg=minus("sleep_h_avg"),
        resting_hr_avg_bpm=minus("resting_hr_avg_bpm"),
        hrv_avg_ms=minus("hrv_avg_ms"),
        hrv_avg_ex_outliers_ms=minus("hrv_avg_ex_outliers_ms"),
        weight_kg_avg=minus("weight_kg_avg"),
    )


def _incomplete_caveat(data: _Data, row: WeekRow) -> str:
    end = row.week_end or _iso(_day(row.week_start) + timedelta(6))
    missing = _missing_between(data, row.week_start, end)
    partial = [q.date for q in data.quality.values() if row.week_start <= q.date <= end]
    partial = [day for day in partial if data.quality[day].is_partial]
    n = row.days_with_data or 0
    have = f"{n} of 7 days {'has' if n == 1 else 'have'} data"
    parts = [have + (f" ({', '.join(missing)} missing)" if missing else "")]
    if partial:
        parts.append(f"{_span(partial)} partial")
    last = data.freshness.last_day
    if last is not None and end > last:
        parts.append(f"the data ends on {last}")
    return (
        f"Week {row.week_start} is incomplete: {_join(parts)}. "
        "Compare its totals (runs, run_km, azm_points) with care."
    )


def _hrv_caveat(days: Sequence[str]) -> list[str]:
    if not days:
        return []
    if len(days) == 1:
        return [
            f"hrv_avg_ms includes {days[0]}, flagged as an HRV outlier; "
            "hrv_avg_ex_outliers_ms leaves it out."
        ]
    return [
        f"hrv_avg_ms includes {_join(days)}, flagged as HRV outliers; "
        "hrv_avg_ex_outliers_ms leaves them out."
    ]


def _outlier_days(data: _Data, flagged: Sequence[DayQuality]) -> tuple[OutlierDay, ...]:
    """Each day with an outlier flag: its flagged signals against their 28-day baseline."""
    rows = {d.date: d for d in data.days}
    found = []
    for q in sorted(flagged, key=lambda q: q.date):
        names = [name for name, flag in SIGNALS.items() if flag and getattr(q, flag)]
        row = rows.get(q.date)
        if not names or row is None:
            continue
        signals = _signals(data, row, _history(data, row))
        found.append(OutlierDay(q.date, {name: getattr(signals, name) for name in names}))
    return tuple(found)


def _absent_week_caveats(data: _Data, mondays: Sequence[str], shown: set[str]) -> list[str]:
    """Weeks asked for that have no row: before or after the data, or a gap inside it."""
    first, last = data.first_day or "", data.freshness.last_day or ""
    caveats = []
    if mondays[0] < first:
        caveats.append(f"The data starts on {first}; earlier days are unknown, not zero.")
    gaps = [m for m in mondays if m not in shown and first <= m <= last]
    caveats += [f"Week {m} has no data at all and is left out." for m in gaps]
    if any(m > last for m in mondays):
        caveats.append(f"The data ends on {last}; later days are unknown, not zero.")
    return caveats


def compare_weeks(h: HealthData, week_of: date | None = None, weeks: int = 2) -> WeekComparison:
    """``weeks`` Monday-to-Sunday weeks ending with the week of ``week_of``, oldest first."""
    data = _load(h)
    last = data.freshness.last_day
    if week_of is None and last is None:
        raise QueryError(NO_DATA)
    anchor = week_of or _day(last or "")
    last_monday = anchor - timedelta(days=anchor.weekday())
    mondays = [_iso(last_monday - timedelta(weeks=weeks - 1 - i)) for i in range(weeks)]
    sunday = _iso(last_monday + timedelta(days=6))
    by_start = {w.week_start: w for w in h.weekly(_day(mondays[0]), last_monday)}
    rows: list[WeekRow] = []
    for monday in mondays:
        if monday in by_start:
            rows.append(_week_row(by_start[monday], rows[-1] if rows else None))
    if not rows:
        caveats = _range_caveats(data, mondays[0], sunday, 0)
    else:
        caveats = _absent_week_caveats(data, mondays, set(by_start))
        caveats += [_incomplete_caveat(data, r) for r in rows if not r.is_complete]
    spans = [(r.week_start, r.week_end or sunday) for r in rows]
    in_weeks = [q for q in data.quality.values() if any(s <= q.date <= e for s, e in spans)]
    outliers = [q.date for q in in_weeks if q.hrv_outlier]
    return WeekComparison(
        weeks=tuple(rows),
        missing_days=tuple(day for s, e in spans for day in _missing_between(data, s, e)),
        partial_days=tuple(q.date for q in in_weeks if q.is_partial),
        hrv_outlier_days=tuple(outliers),
        outlier_days=_outlier_days(data, in_weeks),
        data_freshness=data.freshness,
        caveats=(*caveats, *_hrv_caveat(outliers), *data.caveats),
    )


# -- runs ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RunEntry:
    run: Run
    notes: tuple[Note, ...]


@dataclass(frozen=True, slots=True)
class RunSelection:
    runs: tuple[RunEntry, ...]  # oldest first
    runs_matched: int
    runs_returned: int
    total_km: float | None  # over every match, not only the returned runs; None: no data
    longest_km: float | None
    longest_date: str | None  # of the longest match; the most recent one on a tie
    personal_bests_all_time: tuple[PersonalBest, ...]
    data_freshness: DataFreshness
    caveats: tuple[str, ...]


def _bounds(data: _Data, start: date | None, end: date | None) -> tuple[str, str]:
    """The range as ISO dates; an open end is the first or last day in the data."""
    first, last = data.first_day or "", data.freshness.last_day or ""
    return (_iso(start) if start else first, _iso(end) if end else last)


def _left_out_caveat(left_out: int, limit: int, by_splits: bool) -> list[str]:
    if left_out <= 0:
        return []
    why = (
        f"include_splits returns at most {MAX_RUNS_WITH_SPLITS} runs"
        if by_splits
        else f"limit is {limit}"
    )
    if left_out == 1:
        what, them = "the older matching run was", "it"
    else:
        what, them = f"{left_out} older matching runs were", "them"
    return [f"{why}: {what} left out; narrow start_date and end_date to get {them}."]


def runs(
    h: HealthData,
    start: date | None = None,
    end: date | None = None,
    min_distance_km: float | None = None,
    include_auto_detected: bool = False,
    limit: int = 20,
    include_splits: bool = False,
) -> RunSelection:
    """Runs in the range, oldest first, keeping the most recent ``limit`` matches."""
    data = _load(h)
    first, last = _bounds(data, start, end)
    matched = [
        r
        for r in h.runs(start, end)
        if (include_auto_detected or _training(r))
        and (min_distance_km is None or (r.workout.distance_km or 0.0) >= min_distance_km)
    ]
    matched.sort(key=lambda r: (r.workout.date or "", r.workout.start_local or ""))
    cap = min(limit, MAX_RUNS_WITH_SPLITS) if include_splits else limit
    kept = matched[-cap:] if cap > 0 else []
    days = sum(1 for d in data.days if first <= d.date <= last)
    distances = _present(r.workout.distance_km for r in matched)
    longest = max(
        (r for r in reversed(matched) if r.workout.distance_km is not None),  # newest wins
        key=lambda r: r.workout.distance_km or 0.0,
        default=None,
    )
    notes = h.notes(start, end)
    caveats = _range_caveats(data, first, last, days)
    caveats += _left_out_caveat(len(matched) - len(kept), limit, include_splits and limit > cap)
    caveats += [
        f"{r.workout.id} is on a partial day ({r.workout.date}); its values can still change."
        for r in kept
        if r.is_partial
    ]
    return RunSelection(
        runs=tuple(RunEntry(r, tuple(n for n in notes if n.date == r.workout.date)) for r in kept),
        runs_matched=len(matched),
        runs_returned=len(kept),
        total_km=round(math.fsum(distances), 3) if days else None,
        longest_km=max(distances) if distances else None,
        longest_date=longest.workout.date if longest else None,
        personal_bests_all_time=tuple(h.personal_bests()),
        data_freshness=data.freshness,
        caveats=(*caveats, *_notes_caveat(h), *data.caveats),
    )


# -- trend ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrendDay:
    date: str
    is_partial: bool
    values: Mapping[str, float | None]  # metric -> value, in the order asked


@dataclass(frozen=True, slots=True)
class TrendWeek:
    week_start: str
    days_with_data: int
    has_partial_days: bool
    means: Mapping[str, float | None]  # metric -> mean of the days with a value
    counts: Mapping[str, int]  # metric -> days with a value


@dataclass(frozen=True, slots=True)
class Stats:
    n: int
    mean: float | None
    median: float | None
    min: float | None
    min_date: str | None
    max: float | None
    max_date: str | None


@dataclass(frozen=True, slots=True)
class Trend:
    group_by: str
    start_date: str
    end_date: str
    days: tuple[TrendDay, ...]  # group_by "day"
    weeks: tuple[TrendWeek, ...]  # group_by "week"
    stats: Mapping[str, Stats]
    missing_days: tuple[str, ...]
    data_freshness: DataFreshness
    caveats: tuple[str, ...]


def _stats(points: Sequence[tuple[str, float]]) -> Stats:
    """Count, mean, median, and the first day of the minimum and the maximum."""
    if not points:
        return Stats(0, None, None, None, None, None, None)
    values = [v for _, v in points]
    low = min(points, key=lambda p: p[1])
    high = max(points, key=lambda p: p[1])
    return Stats(len(points), _mean(values), _median(values), low[1], low[0], high[1], high[0])


def _metric_reader(h: HealthData, start: date, end: date) -> Callable[[Day, str], float | None]:
    sleeps = _main_sleeps(h, start, end)

    def value(day: Day, metric: str) -> float | None:
        if metric in SLEEP_METRICS:
            sleep = sleeps.get(day.date)
            return None if sleep is None else getattr(sleep, SLEEP_METRICS[metric])
        number: float | None = getattr(day, metric)  # steps stay int
        return number

    return value


def _trend_weeks(rows: Sequence[TrendDay], metrics: Sequence[str]) -> tuple[TrendWeek, ...]:
    grouped: dict[str, list[TrendDay]] = {}
    for row in rows:
        when = _day(row.date)
        grouped.setdefault(_iso(when - timedelta(days=when.weekday())), []).append(row)
    weeks = []
    for monday, days in grouped.items():
        per_metric = {m: _present(d.values[m] for d in days) for m in metrics}
        weeks.append(
            TrendWeek(
                week_start=monday,
                days_with_data=len(days),
                has_partial_days=any(d.is_partial for d in days),
                means={m: _mean(v) for m, v in per_metric.items()},
                counts={m: len(v) for m, v in per_metric.items()},
            )
        )
    return tuple(weeks)


def trend(
    h: HealthData,
    metrics: Sequence[str],
    start: date | None = None,
    end: date | None = None,
    group_by: str = "day",
) -> Trend:
    """Daily metrics over a range, by day or by Monday-to-Sunday week, with their stats.

    An open end is the last day in the data; an open start is the 28 days up to the end.
    """
    unknown = [m for m in metrics if m not in METRICS]
    if unknown or not metrics or group_by not in ("day", "week"):
        raise ValueError(f"unknown metrics {unknown} or group_by {group_by!r}")
    data = _load(h)
    end_is_last_day = end is None
    if end is None:
        if data.freshness.last_day is None:
            raise QueryError(NO_DATA)
        end = _day(data.freshness.last_day)
    start = start or end - timedelta(days=BASELINE_DAYS - 1)
    if start > end and end_is_last_day:
        raise QueryError(
            f"start_date {start} is after the last day in the data, {end}. Use an earlier "
            "start_date, or tell the user the data has not been fetched yet."
        )
    if start > end:
        raise ValueError(f"start {start} is after end {end}")  # the server checks this first
    in_range = [d for d in data.days if _iso(start) <= d.date <= _iso(end)]
    if group_by == "day" and len(in_range) > MAX_TREND_DAYS:
        raise QueryError(
            f"This range has {len(in_range)} days with data; group_by='day' returns at most "
            f"{MAX_TREND_DAYS}. Use group_by='week', or narrow the range."
        )
    value = _metric_reader(h, start, end)
    rows = tuple(
        TrendDay(d.date, bool(d.is_partial), {m: _r3(value(d, m)) for m in metrics})
        for d in in_range
    )
    stats = {
        m: _stats([(r.date, v) for r in rows if (v := r.values[m]) is not None]) for m in metrics
    }
    caveats = _range_caveats(data, _iso(start), _iso(end), len(rows))
    caveats += _partial_caveat([r.date for r in rows if r.is_partial])
    return Trend(
        group_by=group_by,
        start_date=_iso(start),
        end_date=_iso(end),
        days=rows if group_by == "day" else (),
        weeks=_trend_weeks(rows, metrics) if group_by == "week" else (),
        stats=stats,
        missing_days=tuple(_missing_between(data, _iso(start), _iso(end))),
        data_freshness=data.freshness,
        caveats=(*caveats, *data.caveats),
    )
