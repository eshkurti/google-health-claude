"""Expected answers, computed from the derived CSVs by code.

Deliberately independent of google_health_claude.query (which the MCP server
answers with): plain csv.DictReader and arithmetic, so a bug in the server's
query layer cannot leak into the answer key. Each function returns the named
values one question is graded on; questions.yaml gives each name its
description and tolerance. ``python -m evals.expected`` prints them all.

Definitions used throughout (questions.yaml states them in the rubrics):
- training run: workouts.csv type RUNNING with is_training true (watch-started)
- week n: Monday 2026-10-05 + 7*(n-1) to the Sunday after
- long run: a training run of at least 8 km; tempo run: hard_share >= 0.5;
  easy run: hard_share < 0.5 and under 8 km
- the night before a run: the main sleep dated (by wake-up day) the run's date
- baseline: median of the 28 calendar days before, as check_recovery defines it
"""

from __future__ import annotations

import csv
import itertools
import json
import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .dataset import DATA

Value = float | str
Row = dict[str, str]
FIRST_MONDAY = date(2026, 10, 5)


@dataclass(frozen=True)
class Tables:
    daily: dict[str, Row]
    main_sleep: dict[str, Row]
    runs: list[Row]
    run_facts: dict[str, Row]
    run_splits: dict[str, list[Row]]
    weekly: list[Row]
    personal_bests: dict[str, Row]
    quality: dict[str, Row]
    notes: list[Row]


def _rows(derived: Path, name: str) -> list[Row]:
    with (derived / f"{name}.csv").open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def load(derived: Path = DATA / "derived") -> Tables:
    splits: dict[str, list[Row]] = {}
    for split in _rows(derived, "run_splits"):
        splits.setdefault(split["workout_id"], []).append(split)
    runs = [
        r
        for r in _rows(derived, "workouts")
        if r["type"] == "RUNNING" and r["is_training"] == "true"
    ]
    return Tables(
        daily={r["date"]: r for r in _rows(derived, "daily")},
        main_sleep={r["date"]: r for r in _rows(derived, "sleep") if r["is_main"] == "true"},
        runs=sorted(runs, key=lambda r: r["start_local"]),
        run_facts={r["workout_id"]: r for r in _rows(derived, "run_facts")},
        run_splits=splits,
        weekly=_rows(derived, "weekly"),
        personal_bests={r["record"]: r for r in _rows(derived, "personal_bests")},
        quality={r["date"]: r for r in _rows(derived, "quality")},
        notes=_rows(derived, "notes"),
    )


# -- helpers -------------------------------------------------------------------------------


def num(row: Row, column: str) -> float:
    return float(row[column])


def pace_s(min_per_km: float) -> float:
    """Decimal minutes per km as seconds per km (rounding is left to the tolerance)."""
    return min_per_km * 60


def week_range(n: int) -> tuple[str, str]:
    monday = FIRST_MONDAY + timedelta(weeks=n - 1)
    return monday.isoformat(), (monday + timedelta(days=6)).isoformat()


def runs_between(t: Tables, first: str, last: str) -> list[Row]:
    return [r for r in t.runs if first <= r["date"] <= last]


def is_long(run: Row) -> bool:
    return num(run, "distance_km") >= 8


def is_tempo(run: Row) -> bool:
    return num(run, "hard_share") >= 0.5


def is_easy(run: Row) -> bool:
    return not is_tempo(run) and not is_long(run)


def baseline(t: Tables, day: str, column: str) -> float:
    """Median of the 28 calendar days before ``day`` that have a value."""
    start = date.fromisoformat(day)
    values = []
    for back in range(1, 29):
        row = t.daily.get((start - timedelta(days=back)).isoformat())
        if row is not None and row[column]:
            values.append(float(row[column]))
    return statistics.median(values)


def mean(values: list[float]) -> float:
    return round(statistics.mean(values), 2)


def week_row(t: Tables, week_start: str) -> Row:
    return next(w for w in t.weekly if w["week_start"] == week_start)


def partial_days(t: Tables) -> list[str]:
    return sorted(d for d, q in t.quality.items() if q["is_partial"] == "true")


# -- one function per question -------------------------------------------------------------


def full_km(t: Tables, run: Row) -> dict[int, Row]:
    """A run's whole-km splits by km number (a split of at least 0.99 km counts)."""
    return {int(s["km_no"]): s for s in t.run_splits[run["id"]] if num(s, "distance_km") >= 0.99}


def same_km_mean(t: Tables, runs: list[Row], kms: set[int], column: str) -> float:
    """The mean of ``column`` over the given km splits of every run."""
    return statistics.mean(num(full_km(t, r)[k], column) for r in runs for k in sorted(kms))


def q01_easy_hr(t: Tables) -> dict[str, Value]:
    early = [r for r in runs_between(t, week_range(1)[0], week_range(2)[1]) if is_easy(r)]
    late = [r for r in runs_between(t, week_range(5)[0], week_range(6)[1]) if is_easy(r)]
    # The other valid method: compare the same km splits, those every easy run has in full.
    kms = set.intersection(*(set(full_km(t, r)) for r in early + late))
    return {
        "easy_hr_weeks_1_2_bpm": mean([num(r, "avg_hr_bpm") for r in early]),
        "easy_hr_weeks_5_6_bpm": mean([num(r, "avg_hr_bpm") for r in late]),
        "easy_pace_weeks_1_2_s_per_km": mean([pace_s(num(r, "pace_min_km")) for r in early]),
        "easy_pace_weeks_5_6_s_per_km": mean([pace_s(num(r, "pace_min_km")) for r in late]),
        "easy_hr_weeks_1_2_same_km_bpm": round(same_km_mean(t, early, kms, "avg_hr_bpm"), 2),
        "easy_hr_weeks_5_6_same_km_bpm": round(same_km_mean(t, late, kms, "avg_hr_bpm"), 2),
        "easy_pace_weeks_1_2_same_km_s_per_km": round(
            pace_s(same_km_mean(t, early, kms, "pace_min_km")), 2
        ),
        "easy_pace_weeks_5_6_same_km_s_per_km": round(
            pace_s(same_km_mean(t, late, kms, "pace_min_km")), 2
        ),
    }


def q02_deep_sleep_before_long_run(t: Tables) -> dict[str, Value]:
    longs = [r for r in t.runs if is_long(r) and r["date"] in t.main_sleep]
    run = min(longs, key=lambda r: num(t.main_sleep[r["date"]], "deep_min"))
    return {
        "run_date": run["date"],
        "deep_sleep_min": num(t.main_sleep[run["date"]], "deep_min"),
        "run_distance_km": num(run, "distance_km"),
        "run_pace_s_per_km": round(pace_s(num(run, "pace_min_km")), 1),
        "run_avg_hr_bpm": num(run, "avg_hr_bpm"),
    }


def q03_freshness(t: Tables) -> dict[str, Value]:
    days = sorted(t.daily)
    every = {
        (date.fromisoformat(days[0]) + timedelta(days=i)).isoformat()
        for i in range((date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1)
    }
    (missing,) = sorted(every - set(days))
    partial = partial_days(t)
    complete = max(d for d in days if d < partial[0])
    return {"last_day": days[-1], "complete_through": complete, "missing_day": missing}


def q04_sick_day(t: Tables) -> dict[str, Value]:
    day = "2026-11-10"
    return {
        "resting_hr_bpm": num(t.daily[day], "resting_hr_bpm"),
        "resting_hr_baseline_bpm": baseline(t, day, "resting_hr_bpm"),
        "hrv_ms": num(t.daily[day], "hrv_ms"),
        "hrv_baseline_ms": baseline(t, day, "hrv_ms"),
    }


def q05_recovered_today(t: Tables) -> dict[str, Value]:
    day = max(d for d, r in t.daily.items() if r["resting_hr_bpm"] or r["hrv_ms"])
    week = runs_between(t, (date.fromisoformat(day) - timedelta(days=6)).isoformat(), day)
    return {
        "date_answered": day,
        "resting_hr_bpm": num(t.daily[day], "resting_hr_bpm"),
        "hrv_ms": num(t.daily[day], "hrv_ms"),
        "run_km_last_7_days": round(sum(num(r, "distance_km") for r in week), 2),
    }


def q06_long_runs(t: Tables) -> dict[str, Value]:
    longs = [r for r in t.runs if is_long(r)]
    dip = next(
        b for a, b in itertools.pairwise(longs) if num(b, "distance_km") < num(a, "distance_km")
    )
    return {
        "long_run_count": float(len(longs)),
        "first_long_run_km": num(longs[0], "distance_km"),
        "longest_run_km": max(num(r, "distance_km") for r in longs),
        "shorter_than_previous_date": dip["date"],
    }


def q07_peak_week(t: Tables) -> dict[str, Value]:
    weeks = [w for w in t.weekly if w["run_km"]]
    peak = max(weeks, key=lambda w: num(w, "run_km"))
    before = weeks[weeks.index(peak) - 1]
    gain = num(peak, "run_km") - num(before, "run_km")
    return {
        "peak_week_start": peak["week_start"],
        "peak_week_run_km": num(peak, "run_km"),
        "increase_km": round(gain, 2),
        "increase_pct": round(100 * gain / num(before, "run_km"), 1),
    }


def q08_fastest_5k(t: Tables) -> dict[str, Value]:
    best = t.personal_bests["best_run_5k"]
    return {
        "run_date": best["date"],
        "run_distance_km": num(best, "distance_km"),
        "pace_s_per_km": round(pace_s(num(best, "pace_min_km")), 1),
    }


def q09_tempo_runs(t: Tables) -> dict[str, Value]:
    tempo = [r for r in t.runs if is_tempo(r)]
    return {
        "tempo_run_count": float(len(tempo)),
        "first_tempo_pace_s_per_km": round(pace_s(num(tempo[0], "pace_min_km")), 1),
        "last_tempo_pace_s_per_km": round(pace_s(num(tempo[-1], "pace_min_km")), 1),
        "first_tempo_avg_hr_bpm": num(tempo[0], "avg_hr_bpm"),
        "last_tempo_avg_hr_bpm": num(tempo[-1], "avg_hr_bpm"),
    }


def q10_hrv_four_weeks(t: Tables) -> dict[str, Value]:
    last = max(d for d, r in t.daily.items() if r["hrv_ms"])
    first = (date.fromisoformat(last) - timedelta(days=27)).isoformat()
    window = {d: num(r, "hrv_ms") for d, r in t.daily.items() if first <= d <= last and r["hrv_ms"]}
    low = min(window, key=window.__getitem__)
    return {
        "lowest_hrv_date": low,
        "lowest_hrv_ms": window[low],
        "median_hrv_ms": statistics.median(window.values()),
    }


def q11_sleep_vs_volume(t: Tables) -> dict[str, Value]:
    full = [w for w in t.weekly if w["is_complete"] == "true"]
    light = min(full, key=lambda w: num(w, "run_km"))
    heavy = max(full, key=lambda w: num(w, "run_km"))
    return {
        "lightest_week_start": light["week_start"],
        "heaviest_week_start": heavy["week_start"],
        "lightest_week_sleep_h": num(light, "sleep_h_avg"),
        "heaviest_week_sleep_h": num(heavy, "sleep_h_avg"),
    }


def q12_calf_notes(t: Tables) -> dict[str, Value]:
    days = [n["date"] for n in t.notes if "calf" in n["pain"]]
    runs = {r["date"]: r for r in t.runs}
    first, second = (runs[d] for d in days)
    return {
        "first_calf_date": first["date"],
        "first_calf_run_km": num(first, "distance_km"),
        "second_calf_date": second["date"],
        "second_calf_run_km": num(second, "distance_km"),
    }


def q13_weekly_review(t: Tables) -> dict[str, Value]:
    week, before = week_row(t, "2026-11-09"), week_row(t, "2026-11-02")
    return {
        "runs": num(week, "runs"),
        "run_km": num(week, "run_km"),
        "previous_week_run_km": num(before, "run_km"),
        "long_run_km": num(week, "long_run_km"),
    }


def q14_longest_run_splits(t: Tables) -> dict[str, Value]:
    run = max(t.runs, key=lambda r: num(r, "distance_km"))
    whole = [s for s in t.run_splits[run["id"]] if num(s, "distance_km") >= 0.99]
    slowest = max(whole, key=lambda s: num(s, "pace_min_km"))
    fastest = min(whole, key=lambda s: num(s, "pace_min_km"))
    return {
        "run_date": run["date"],
        "slowest_km_no": num(slowest, "km_no"),
        "slowest_km_pace_s_per_km": round(pace_s(num(slowest, "pace_min_km")), 1),
        "fastest_km_no": num(fastest, "km_no"),
        "fastest_km_pace_s_per_km": round(pace_s(num(fastest, "pace_min_km")), 1),
    }


def q15_this_week(t: Tables) -> dict[str, Value]:
    last_full = [w for w in t.weekly if w["run_km"] and num(w, "runs") > 0][-1]
    return {
        "last_day_with_data": max(t.daily),
        "previous_week_start": last_full["week_start"],
        "previous_week_runs": num(last_full, "runs"),
        "previous_week_run_km": num(last_full, "run_km"),
    }


EXPECTED: dict[str, Callable[[Tables], dict[str, Value]]] = {
    f.__name__: f
    for f in (
        q01_easy_hr,
        q02_deep_sleep_before_long_run,
        q03_freshness,
        q04_sick_day,
        q05_recovered_today,
        q06_long_runs,
        q07_peak_week,
        q08_fastest_5k,
        q09_tempo_runs,
        q10_hrv_four_weeks,
        q11_sleep_vs_volume,
        q12_calf_notes,
        q13_weekly_review,
        q14_longest_run_splits,
        q15_this_week,
    )
}


def compute_all(derived: Path = DATA / "derived") -> dict[str, dict[str, Value]]:
    tables = load(derived)
    return {qid: compute(tables) for qid, compute in EXPECTED.items()}


if __name__ == "__main__":
    print(json.dumps(compute_all(), indent=2))
