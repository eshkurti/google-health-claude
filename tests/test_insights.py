"""query.insights on tests/golden (demo seed 1, 2026-10-05 .. 2026-10-26, invented values).

Variations (notes, an auto-detected run, long ranges) are written into a tmp_path
copy of the golden folder or built from invented rows; golden files are never edited.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import shutil
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from google_health_claude.derive.output import csv_text
from google_health_claude.derive.schema import DAILY, QUALITY, TABLES
from google_health_claude.query import HealthData
from google_health_claude.query import insights as ins
from google_health_claude.query.insights import QueryError

GOLDEN = Path(__file__).parent / "golden"
EXPECTED, META = GOLDEN / "expected", GOLDEN / "raw" / "_meta.json"
FRESH = ins.DataFreshness("2026-10-26", "2026-10-23", "2026-10-26T04:10:00Z")


def d(text: str) -> date:
    return date.fromisoformat(text)


@pytest.fixture
def h() -> HealthData:
    return HealthData(EXPECTED, META)


def copy_golden(tmp_path: Path) -> Path:
    return Path(shutil.copytree(EXPECTED, tmp_path / "derived"))


def write_notes(folder: Path, lines: list[str]) -> None:
    text = "date,rpe_1_10,feeling,pain,shoes,other\n" + "".join(f"{x}\n" for x in lines)
    (folder / "notes.csv").write_text(text, encoding="utf-8", newline="")


def edit_rows(path: Path, change: Any) -> None:
    """Rewrite a CSV copy row by row: change(row) returns the rows to write instead."""
    rows = list(csv.DictReader(path.open(encoding="utf-8", newline="")))
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerows(change(row))
    path.write_text(out.getvalue(), encoding="utf-8", newline="")


def invented(tmp_path: Path, days: list[str], missing: str | None = None) -> HealthData:
    """A folder of header-only tables plus daily and quality rows for ``days``."""
    folder = tmp_path / "invented"
    folder.mkdir()
    for table in TABLES:
        if table.csv:
            (folder / f"{table.name}.csv").write_text(csv_text(table, []), encoding="utf-8")
    daily = [{"date": x, "steps": 5000, "resting_hr_bpm": 55.0, "is_partial": False} for x in days]
    quality = [{"date": x, "missing_metrics": missing, "is_partial": False} for x in days]
    (folder / "daily.csv").write_text(csv_text(DAILY, daily), encoding="utf-8")
    (folder / "quality.csv").write_text(csv_text(QUALITY, quality), encoding="utf-8")
    return HealthData(folder)


# -- data_status ---------------------------------------------------------------------------


def test_data_status_on_the_golden_data(h: HealthData) -> None:
    status = ins.data_status(h)
    assert (status.first_day, status.last_day, status.complete_through) == (
        "2026-10-05",
        "2026-10-26",
        "2026-10-23",
    )
    assert status.partial_days == ("2026-10-24", "2026-10-25", "2026-10-26")
    assert status.missing_days == ("2026-10-21",)
    assert status.days_with_data == 21 and status.last_fetch_utc == "2026-10-26T04:10:00Z"
    assert [(m.date, len(m.missing)) for m in status.days_missing_metrics] == [
        ("2026-10-08", 1),
        ("2026-10-14", 1),
        ("2026-10-26", 7),
    ]
    assert status.counts == ins.Counts(9, 0, 20, 1, 0)
    assert status.caveats == ()


def test_data_status_without_meta_or_notes(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    (folder / "notes.csv").unlink()
    for meta in (None, tmp_path / "absent.json", folder / "daily.csv"):  # none, missing, not JSON
        status = ins.data_status(HealthData(folder, meta))
        assert status.last_fetch_utc is None and status.counts.notes == 0
        assert status.caveats == (ins.NOTES_CAVEAT, ins.META_CAVEAT)


def test_data_status_lists_the_31_most_recent_and_says_how_many(tmp_path: Path) -> None:
    first = d("2026-01-01")
    days = [(first + timedelta(i)).isoformat() for i in range(40)] + ["2026-03-15"]
    status = ins.data_status(invented(tmp_path, days, missing="sleep"))
    assert len(status.missing_days) == 31 and status.missing_days[-1] == "2026-03-14"
    assert len(status.days_missing_metrics) == 31
    assert status.days_missing_metrics[-1].date == "2026-03-15"
    assert status.caveats[:2] == (
        "33 days have no data at all; missing_days lists the 31 most recent.",
        "41 days miss some metrics; days_missing_metrics lists the 31 most recent.",
    )


def test_data_status_of_an_empty_folder(tmp_path: Path) -> None:
    status = ins.data_status(invented(tmp_path, []))
    assert (status.first_day, status.last_day, status.missing_days) == (None, None, ())


# -- recovery ------------------------------------------------------------------------------


def test_recovery_the_day_after_the_long_run(h: HealthData) -> None:
    r = ins.recovery(h, d("2026-10-20"))
    assert (r.date, r.date_was_defaulted, r.is_partial) == ("2026-10-20", False, False)
    s = r.signals
    assert s.resting_hr_bpm == ins.Signal(70, 57, 13, 15, True)
    assert s.hrv_ms == ins.Signal(21.2, 41.8, -20.6, 15, True)
    assert s.spo2_avg_pct == ins.Signal(96.5, 96.1, 0.4, 14, False)  # 2026-10-08 has none
    assert s.resp_rate_brpm.outlier is None and s.sleep_temp_vs_baseline_c.outlier is None
    assert r.sleep is not None and r.sleep.baseline_days == 15
    assert r.sleep.asleep_h == ins.SleepSignal(8.083, 7.0, 1.083)
    assert r.load == ins.Load(
        run_km_7d=21.823,
        run_km_7d_avg_prev_28d=19.6,  # 25.228 km / 9 days x 7
        runs_7d=3,
        runs_7d_avg_prev_28d=3.1,  # 4 runs / 9 days x 7
        azm_points_7d=205,
        azm_points_7d_avg_prev_28d=182.8,
        days_with_data_7d=7,
        days_with_data_prev_28d=9,
        last_run=ins.LastRun("run-20261018", "2026-10-18", 10.972, 2),
    )
    assert r.notes == () and r.missing_metrics == () and r.data_freshness == FRESH
    assert r.caveats == (
        "Baselines use 15 days of history (2026-10-05 to 2026-10-19), not 28.",
        "The 28 days before the load window have data on 9 days only.",
    )


def test_recovery_without_data_before_the_load_window_gives_null_averages(
    h: HealthData,
) -> None:
    r = ins.recovery(h, d("2026-10-11"))
    load = r.load
    assert load.days_with_data_prev_28d == 0
    assert (
        load.run_km_7d_avg_prev_28d,
        load.runs_7d_avg_prev_28d,
        load.azm_points_7d_avg_prev_28d,
    ) == (None, None, None)
    assert (load.run_km_7d, load.runs_7d) == (20.276, 3)
    assert (
        "The 28 days before the load window have no data; the load averages are null." in r.caveats
    )
    first = ins.recovery(h, d("2026-10-05"))
    assert first.signals.resting_hr_bpm == ins.Signal(57, None, None, 0, None)
    assert first.load.last_run is None and first.load.run_km_7d == 0
    assert "There is no data in the 28 days before 2026-10-05; baselines are null." in (
        first.caveats
    )


def test_recovery_baseline_needs_14_values(h: HealthData) -> None:
    r = ins.recovery(h, d("2026-10-18"))  # 13 days of history
    assert r.signals.hrv_ms.baseline_days == 13
    assert r.signals.hrv_ms.baseline_median_28d is None and r.signals.hrv_ms.delta is None
    assert r.sleep is not None and r.sleep.asleep_h.baseline_median_28d is None
    one_day = ins.recovery(h, d("2026-10-12"))  # 1 day with data before the load window
    assert "The 28 days before the load window have data on 1 day only." in one_day.caveats


def test_recovery_defaults_to_the_latest_day_with_resting_hr_or_hrv(h: HealthData) -> None:
    r = ins.recovery(h)
    assert (r.date, r.date_was_defaulted, r.is_partial) == ("2026-10-25", True, True)
    assert r.caveats[0] == "2026-10-25 is partial; its values can still change."
    assert "The 7-day load window has data on 6 of 7 days." in r.caveats  # 2026-10-21


def test_recovery_on_a_day_without_resting_hr_hrv_or_main_sleep(h: HealthData) -> None:
    r = ins.recovery(h, d("2026-10-26"))
    assert r.signals.resting_hr_bpm.value is None and r.signals.resting_hr_bpm.delta is None
    assert r.signals.resting_hr_bpm.baseline_median_28d == 57  # the baseline still exists
    assert r.sleep is None and len(r.missing_metrics) == 7
    assert r.caveats[:3] == (
        "2026-10-26 is partial; its values can still change.",
        "No value on 2026-10-26 for resting_hr_bpm, hrv_ms, spo2_avg_pct, resp_rate_brpm, "
        "sleep_temp_vs_baseline_c.",
        "No main sleep ended on 2026-10-26; sleep is null.",
    )


def test_recovery_attaches_notes_of_the_day_and_the_day_before(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    write_notes(folder, ["2026-10-18,8,,,,", "2026-10-19,6,tired,,,", "2026-10-20,,,knee,,"])
    r = ins.recovery(HealthData(folder, META), d("2026-10-20"))
    assert [(n.date, n.rpe_1_10, n.pain) for n in r.notes] == [
        ("2026-10-19", "6", None),
        ("2026-10-20", None, "knee"),
    ]
    (folder / "notes.csv").unlink()
    r = ins.recovery(HealthData(folder, META), d("2026-10-20"))
    assert r.notes == () and r.caveats[-1] == ins.NOTES_CAVEAT


@pytest.mark.parametrize(
    ("day", "message"),
    [
        (
            "2026-10-21",
            "No data for 2026-10-21 (a day with no data at all). "
            "Nearest days with data: 2026-10-20 and 2026-10-22.",
        ),
        (
            "2026-11-02",
            "No data for 2026-11-02: the data ends on 2026-10-26 (final through 2026-10-23). "
            "Call check_recovery without a date for the latest day, or tell the user the data "
            "has not been fetched yet.",
        ),
        (
            "2026-09-01",
            "No data for 2026-09-01: the data starts on 2026-10-05. "
            "Call check_recovery with a date from 2026-10-05 on.",
        ),
    ],
)
def test_recovery_on_a_day_without_data_is_an_error(h: HealthData, day: str, message: str) -> None:
    with pytest.raises(QueryError) as caught:
        ins.recovery(h, d(day))
    assert str(caught.value) == message


def test_recovery_without_any_usable_day(tmp_path: Path) -> None:
    empty = invented(tmp_path, [])
    with pytest.raises(QueryError, match=r"^There is no data yet"):
        ins.recovery(empty, d("2026-10-20"))
    with pytest.raises(QueryError, match=r"^No day in the data has resting heart rate or HRV"):
        ins.recovery(empty)


# -- compare_weeks -------------------------------------------------------------------------


def test_compare_weeks_shows_changes_and_flags(h: HealthData) -> None:
    c = ins.compare_weeks(h, d("2026-10-19"), 2)
    first, second = c.weeks
    assert (first.week_start, first.change_vs_previous) == ("2026-10-12", None)
    assert (first.run_hard_share_pct, second.run_hard_share_pct) == (27.0, 7.3)
    change = second.change_vs_previous
    assert change is not None
    assert (change.runs, change.run_km, change.long_run_km) == (-2, -9.764, 2.152)
    assert (change.run_hard_share_pct, change.hrv_avg_ex_outliers_ms) == (-19.7, 0.949)
    assert type(change.runs) is int
    assert (c.missing_days, c.partial_days, c.hrv_outlier_days) == (
        ("2026-10-21",),
        ("2026-10-24", "2026-10-25"),
        ("2026-10-20",),
    )
    assert c.caveats == (
        "Week 2026-10-19 is incomplete: 6 of 7 days have data (2026-10-21 missing) and "
        "2026-10-24 to 2026-10-25 are partial. Compare its totals (runs, run_km, azm_points) "
        "with care.",
        "hrv_avg_ms includes 2026-10-20, flagged as an HRV outlier; "
        "hrv_avg_ex_outliers_ms leaves it out.",
    )


def test_compare_weeks_gives_each_outlier_day_with_its_flagged_signals(h: HealthData) -> None:
    c = ins.compare_weeks(h, d("2026-10-19"), 2)
    (day,) = c.outlier_days
    assert day.date == "2026-10-20" and list(day.signals) == ["resting_hr_bpm", "hrv_ms"]
    recovery = ins.recovery(h, d("2026-10-20")).signals
    assert day.signals["resting_hr_bpm"] == recovery.resting_hr_bpm  # same baseline
    assert day.signals["hrv_ms"] == recovery.hrv_ms
    assert ins.compare_weeks(h, d("2026-10-12"), 2).outlier_days == ()


def test_an_spo2_outlier_day_lists_only_spo2(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)

    def flag(row: dict[str, str]) -> list[dict[str, str]]:
        return [{**row, "spo2_outlier": "true"} if row["date"] == "2026-10-22" else row]

    edit_rows(folder / "quality.csv", flag)
    c = ins.compare_weeks(HealthData(folder, META), d("2026-10-19"), 2)
    assert [(o.date, list(o.signals)) for o in c.outlier_days] == [
        ("2026-10-20", ["resting_hr_bpm", "hrv_ms"]),
        ("2026-10-22", ["spo2_avg_pct"]),
    ]
    assert c.hrv_outlier_days == ("2026-10-20",)


def test_compare_weeks_defaults_to_the_latest_week_and_propagates_null(h: HealthData) -> None:
    c = ins.compare_weeks(h)
    assert [w.week_start for w in c.weeks] == ["2026-10-19", "2026-10-26"]
    change = c.weeks[1].change_vs_previous
    assert change is not None
    assert (change.runs, change.run_km) == (-2, -17.01)  # real zeros: data but no runs
    assert (change.long_run_km, change.run_avg_hr_bpm, change.sleep_h_avg) == (None, None, None)
    assert c.caveats[1] == (
        "Week 2026-10-26 is incomplete: 1 of 7 days has data, 2026-10-26 is partial and the "
        "data ends on 2026-10-26. Compare its totals (runs, run_km, azm_points) with care."
    )


def test_compare_weeks_before_after_and_outside_the_data(h: HealthData) -> None:
    early = ins.compare_weeks(h, d("2026-10-12"), 4)
    assert [w.week_start for w in early.weeks] == ["2026-10-05", "2026-10-12"]
    assert early.weeks[0].change_vs_previous is None and early.weeks[1].change_vs_previous
    assert early.caveats == ("The data starts on 2026-10-05; earlier days are unknown, not zero.",)
    late = ins.compare_weeks(h, d("2026-11-02"), 2)
    assert [w.week_start for w in late.weeks] == ["2026-10-26"]
    assert late.caveats[0] == "The data ends on 2026-10-26; later days are unknown, not zero."
    outside = ins.compare_weeks(h, d("2026-12-07"), 2)
    assert outside.weeks == () and outside.missing_days == ()
    assert outside.caveats == (
        "No data between 2026-11-30 and 2026-12-13; the data covers 2026-10-05 to 2026-10-26.",
    )


def test_compare_weeks_with_a_gap_week(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    edit_rows(folder / "weekly.csv", lambda r: [] if r["week_start"] == "2026-10-12" else [r])
    c = ins.compare_weeks(HealthData(folder, META), d("2026-10-19"), 3)
    assert [w.week_start for w in c.weeks] == ["2026-10-05", "2026-10-19"]
    assert c.weeks[1].change_vs_previous is None  # the week before it has no row
    assert c.caveats[0] == "Week 2026-10-12 has no data at all and is left out."


def test_compare_weeks_names_several_hrv_outliers(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)

    def flag(row: dict[str, str]) -> list[dict[str, str]]:
        return [{**row, "hrv_outlier": "true"} if row["date"] == "2026-10-22" else row]

    edit_rows(folder / "quality.csv", flag)
    c = ins.compare_weeks(HealthData(folder, META), d("2026-10-19"), 2)
    assert c.caveats[-1] == (
        "hrv_avg_ms includes 2026-10-20 and 2026-10-22, flagged as HRV outliers; "
        "hrv_avg_ex_outliers_ms leaves them out."
    )


def test_compare_weeks_without_data(tmp_path: Path) -> None:
    empty = invented(tmp_path, [])
    with pytest.raises(QueryError, match=r"^There is no data yet"):
        ins.compare_weeks(empty)
    assert ins.compare_weeks(empty, d("2026-10-19")).caveats == (
        "There is no data yet.",
        ins.META_CAVEAT,
    )


# -- runs ----------------------------------------------------------------------------------


def test_runs_long_runs(h: HealthData) -> None:
    s = ins.runs(h, d("2026-10-01"), d("2026-10-25"), min_distance_km=9)
    assert [e.run.workout.id for e in s.runs] == ["run-20261011", "run-20261018", "run-20261025"]
    assert (s.runs_matched, s.runs_returned, s.total_km, s.longest_km) == (3, 3, 33.202, 13.124)
    assert [b.record for b in s.personal_bests_all_time] == [
        "best_1km_split",
        "best_run_5k",
        "best_run_10k",
    ]
    assert s.caveats == (
        "The data starts on 2026-10-05; earlier days are unknown, not zero.",
        "run-20261025 is on a partial day (2026-10-25); its values can still change.",
    )


def test_runs_the_0030_run_and_the_dst_day(h: HealthData) -> None:
    (night,) = ins.runs(h, d("2026-10-12"), d("2026-10-12")).runs
    assert night.run.workout.start_local == "2026-10-12T00:30:00+02:00"
    (dst,) = ins.runs(h, d("2026-10-25"), d("2026-10-25")).runs
    assert dst.run.workout.start_local == "2026-10-25T09:00:00+01:00" and dst.run.is_partial


def test_runs_truncation_keeps_the_most_recent(h: HealthData) -> None:
    s = ins.runs(h, limit=2)
    assert [e.run.workout.date for e in s.runs] == ["2026-10-22", "2026-10-25"]
    # summary covers every match (docs/mcp-spec.md 5.4), not only the 2 returned runs
    assert (s.runs_matched, s.runs_returned, s.total_km) == (9, 2, 64.06)
    assert (s.longest_km, s.longest_date) == (13.124, "2026-10-25")
    assert s.caveats[0] == (
        "limit is 2: 7 older matching runs were left out; narrow start_date and end_date to "
        "get them."
    )
    one = ins.runs(h, limit=8)
    assert one.caveats[0] == (
        "limit is 8: the older matching run was left out; narrow start_date and end_date to get it."
    )
    assert ins.runs(h, include_splits=True).runs_returned == 9  # 9 <= 10: no cut
    older = ins.runs(h, end=d("2026-10-24"), limit=1)
    assert [e.run.workout.date for e in older.runs] == ["2026-10-22"]
    assert (older.longest_km, older.longest_date) == (10.972, "2026-10-18")  # not returned


def test_runs_longest_date_takes_the_most_recent_on_a_tie(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)

    def same(row: dict[str, str]) -> list[dict[str, str]]:
        return [{**row, "distance_km": "13.124"} if row["id"] == "run-20261018" else row]

    edit_rows(folder / "workouts.csv", same)
    s = ins.runs(HealthData(folder, META))
    assert (s.longest_km, s.longest_date) == (13.124, "2026-10-25")


def test_runs_with_splits_return_at_most_10(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)

    def twice(row: dict[str, str]) -> list[dict[str, str]]:
        if row["type"] != "RUNNING":
            return [row]
        return [row, {**row, "id": row["id"] + "-b", "start_local": row["start_local"] + "x"}]

    edit_rows(folder / "workouts.csv", twice)
    s = ins.runs(HealthData(folder, META), include_splits=True)
    assert (s.runs_matched, s.runs_returned) == (18, 10)
    assert s.caveats[0] == (
        "include_splits returns at most 10 runs: 8 older matching runs were left out; "
        "narrow start_date and end_date to get them."
    )


def test_runs_auto_detected_only_on_request(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)

    def passive(row: dict[str, str]) -> list[dict[str, str]]:
        if row["id"] != "run-20261022":
            return [row]
        return [{**row, "recording_method": "PASSIVELY_MEASURED", "is_training": "false"}]

    edit_rows(folder / "workouts.csv", passive)
    data = HealthData(folder, META)
    week = (d("2026-10-19"), d("2026-10-25"))
    assert [e.run.workout.id for e in ins.runs(data, *week).runs] == ["run-20261025"]
    both = ins.runs(data, *week, include_auto_detected=True)
    assert [e.run.workout.id for e in both.runs] == ["run-20261022", "run-20261025"]
    assert ins.data_status(data).counts.auto_detected_runs == 1


def test_runs_over_ranges_without_runs_or_without_data(h: HealthData) -> None:
    quiet = ins.runs(h, d("2026-10-19"), d("2026-10-21"))
    assert (quiet.runs_matched, quiet.total_km, quiet.longest_km) == (0, 0, None)
    empty = ins.runs(h, d("2026-11-01"), d("2026-11-07"))
    assert (empty.runs_matched, empty.total_km, empty.longest_km) == (0, None, None)
    assert empty.caveats == (
        "No data between 2026-11-01 and 2026-11-07; the data covers 2026-10-05 to 2026-10-26.",
    )
    later = ins.runs(h, d("2026-10-25"), d("2026-11-07"))
    assert later.caveats[0] == "The data ends on 2026-10-26; later days are unknown, not zero."


def test_runs_carry_the_notes_of_their_day(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    write_notes(folder, ["2026-10-25,7,strong,,Shoe B,", "2026-10-24,3,,,,"])
    (run,) = ins.runs(HealthData(folder, META), d("2026-10-24"), d("2026-10-25")).runs
    assert [(n.date, n.shoes) for n in run.notes] == [("2026-10-25", "Shoe B")]


def test_runs_of_an_empty_folder(tmp_path: Path) -> None:
    s = ins.runs(invented(tmp_path, []))
    assert (s.runs, s.total_km) == ((), None)
    assert s.caveats[0] == "There is no data yet."


# -- trend ---------------------------------------------------------------------------------


def test_trend_by_day(h: HealthData) -> None:
    t = ins.trend(h, ["resting_hr_bpm", "hrv_ms", "asleep_h"], d("2026-10-15"), d("2026-10-25"))
    assert [r.date for r in t.days] == [
        "2026-10-15",
        "2026-10-16",
        "2026-10-17",
        "2026-10-18",
        "2026-10-19",
        "2026-10-20",
        "2026-10-22",
        "2026-10-23",
        "2026-10-24",
        "2026-10-25",
    ]
    assert t.days[5].values == {"resting_hr_bpm": 70, "hrv_ms": 21.2, "asleep_h": 8.083}
    assert [r.is_partial for r in t.days][-3:] == [False, True, True]
    assert t.stats["hrv_ms"] == ins.Stats(10, 43.38, 47.1, 21.2, "2026-10-20", 49.8, "2026-10-23")
    assert t.stats["asleep_h"].mean == 7.318 and t.weeks == ()
    assert t.missing_days == ("2026-10-21",)
    assert t.caveats == ("2026-10-24 to 2026-10-25 are partial; their values can still change.",)


def test_trend_by_week_matches_weekly_csv(h: HealthData) -> None:
    t = ins.trend(h, ["resting_hr_bpm", "hrv_ms"], d("2026-10-05"), d("2026-10-26"), "week")
    weekly = {w.week_start: w for w in h.weekly()}
    for week in t.weeks:
        csv_row = weekly[week.week_start]
        assert week.means["resting_hr_bpm"] == csv_row.resting_hr_avg_bpm
        assert week.means["hrv_ms"] == csv_row.hrv_avg_ms
    assert [(w.days_with_data, w.has_partial_days) for w in t.weeks] == [
        (7, False),
        (7, False),
        (6, True),
        (1, True),
    ]
    assert t.weeks[-1].counts == {"resting_hr_bpm": 0, "hrv_ms": 0} and t.days == ()
    assert t.stats["resting_hr_bpm"] == ins.Stats(20, 57.35, 57, 54, "2026-10-25", 70, "2026-10-20")


def test_trend_defaults_and_kinds(h: HealthData) -> None:
    t = ins.trend(h, ["steps", "sleep_efficiency_pct"])
    assert (t.start_date, t.end_date) == ("2026-09-29", "2026-10-26")  # 28 days to the last day
    assert t.caveats[0] == "The data starts on 2026-10-05; earlier days are unknown, not zero."
    assert type(t.days[0].values["steps"]) is int
    assert t.days[-1].values["sleep_efficiency_pct"] is None  # no main sleep ended 2026-10-26
    assert ins.trend(h, ["vo2max"], end=d("2026-10-10")).start_date == "2026-09-13"


def test_trend_over_a_range_without_data(h: HealthData) -> None:
    t = ins.trend(h, ["hrv_ms"], d("2026-11-01"), d("2026-11-07"))
    assert t.days == () and t.missing_days == ()
    assert t.stats["hrv_ms"] == ins.Stats(0, None, None, None, None, None, None)
    assert t.caveats == (
        "No data between 2026-11-01 and 2026-11-07; the data covers 2026-10-05 to 2026-10-26.",
    )


def test_trend_by_day_returns_at_most_120_rows(tmp_path: Path) -> None:
    first = d("2026-01-01")
    data = invented(tmp_path, [(first + timedelta(i)).isoformat() for i in range(121)])
    with pytest.raises(QueryError) as caught:
        ins.trend(data, ["steps"], first, first + timedelta(200))
    assert str(caught.value) == (
        "This range has 121 days with data; group_by='day' returns at most 120. "
        "Use group_by='week', or narrow the range."
    )
    assert len(ins.trend(data, ["steps"], first, first + timedelta(119)).days) == 120
    weeks = ins.trend(data, ["steps"], first, first + timedelta(200), "week")
    assert sum(w.days_with_data for w in weeks.weeks) == 121


def test_trend_refuses_what_the_schema_should_have_stopped(h: HealthData, tmp_path: Path) -> None:
    for metrics, group_by in ((["pulse"], "day"), ([], "day"), (["steps"], "month")):
        with pytest.raises(ValueError, match="unknown metrics"):
            ins.trend(h, metrics, group_by=group_by)
    with pytest.raises(ValueError, match="is after end"):
        ins.trend(h, ["steps"], d("2026-10-20"), d("2026-10-10"))
    with pytest.raises(QueryError, match=r"^There is no data yet"):
        ins.trend(invented(tmp_path, []), ["steps"])


def test_every_metric_reads(h: HealthData) -> None:
    t = ins.trend(h, list(ins.METRICS[:6]), d("2026-10-20"), d("2026-10-20"))
    t2 = ins.trend(h, list(ins.METRICS[6:12]), d("2026-10-20"), d("2026-10-20"))
    t3 = ins.trend(h, list(ins.METRICS[12:18]), d("2026-10-20"), d("2026-10-20"))
    t4 = ins.trend(h, list(ins.METRICS[18:]), d("2026-10-20"), d("2026-10-20"))
    values = {**t.days[0].values, **t2.days[0].values, **t3.days[0].values, **t4.days[0].values}
    assert set(values) == set(ins.METRICS) and values["time_in_bed_min"] == 520
    assert dataclasses.is_dataclass(t) and len(ins.METRICS) == 21
