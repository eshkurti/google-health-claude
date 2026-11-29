"""query: typed rows of the derived CSVs (golden files and invented values only)."""

from __future__ import annotations

import dataclasses
import json
import shutil
import typing
from datetime import date
from pathlib import Path

import pytest

from google_health_claude.cli import build_parser, main
from google_health_claude.derive.output import csv_text
from google_health_claude.derive.schema import DAILY, TABLES, WEIGHT
from google_health_claude.query import Freshness, HealthData
from google_health_claude.query.models import MODELS, Day, WeighIn
from google_health_claude.query.reader import read_table

GOLDEN = Path(__file__).parent / "golden"
EXPECTED, META = GOLDEN / "expected", GOLDEN / "raw" / "_meta.json"
KIND_TYPES = {"TEXT": str, "REAL": float, "INTEGER": int, "BOOL": bool}


# -- models ---------------------------------------------------------------------------


def test_there_is_one_model_per_csv_table() -> None:
    assert [table for table, _ in MODELS] == [t for t in TABLES if t.csv]


@pytest.mark.parametrize(("table", "model"), MODELS, ids=lambda x: getattr(x, "name", ""))
def test_model_fields_mirror_the_schema(table, model) -> None:
    assert [f.name for f in dataclasses.fields(model)] == table.names
    hints = typing.get_type_hints(model)
    for column in table.columns:
        expected = KIND_TYPES[column.kind]
        if column.name not in table.primary_key:
            expected = expected | None
        assert hints[column.name] == expected, column.name


@pytest.mark.parametrize(("table", "model"), MODELS, ids=lambda x: getattr(x, "name", ""))
def test_models_are_frozen_and_slotted(table, model) -> None:
    assert "__slots__" in vars(model) and "__dict__" not in dir(model)
    row = model(*([None] * len(table.columns)))
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.__setattr__(table.names[0], "x")


# -- reader ---------------------------------------------------------------------------


@pytest.mark.parametrize(("table", "model"), MODELS, ids=lambda x: getattr(x, "name", ""))
def test_golden_csvs_round_trip_byte_for_byte(table, model) -> None:
    path = EXPECTED / f"{table.name}.csv"
    rows = read_table(path, table, model)
    assert len(rows) == path.read_text(encoding="utf-8").count("\n") - 1
    again = csv_text(table, [dataclasses.asdict(r) for r in rows])
    assert again.encode("utf-8") == path.read_bytes()


def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="")
    return path


def test_cells_decode_by_kind_and_empty_is_none(tmp_path: Path) -> None:
    header = ",".join(DAILY.names)
    cells = {"date": "2026-11-01", "steps": "8165", "hr_avg_bpm": "70.5", "is_partial": "true"}
    line = ",".join(cells.get(name, "") for name in DAILY.names)
    (day,) = read_table(write(tmp_path / "daily.csv", f"{header}\n{line}\n"), DAILY, Day)
    assert (day.date, day.steps, day.hr_avg_bpm, day.is_partial) == ("2026-11-01", 8165, 70.5, True)
    assert day.resting_hr_bpm is None and day.vo2max_level is None
    assert type(day.steps) is int and type(day.hr_avg_bpm) is float


def test_a_header_mismatch_names_the_file_only(tmp_path: Path) -> None:
    path = write(tmp_path / "weight.csv", "timestamp_local,weight_kg,source,secret_77.7\n")
    with pytest.raises(ValueError, match=r"^weight\.csv: header does not match the schema$"):
        read_table(path, WEIGHT, WeighIn)
    first_line_is_data = write(tmp_path / "weight.csv", "2026-11-01T07:00:00+01:00,77.7,FITBIT\n")
    with pytest.raises(ValueError, match=r"^weight\.csv: header does not match the schema$"):
        read_table(first_line_is_data, WEIGHT, WeighIn)
    with pytest.raises(ValueError, match="header does not match"):
        read_table(write(tmp_path / "weight.csv", ""), WEIGHT, WeighIn)


def test_a_byte_order_mark_is_not_part_of_the_header(tmp_path: Path) -> None:
    path = tmp_path / "weight.csv"
    path.write_bytes(b"\xef\xbb\xbf" + b"timestamp_local,weight_kg,source\n2026-11-01,77.7,X\n")
    (weigh_in,) = read_table(path, WEIGHT, WeighIn)
    assert weigh_in.weight_kg == 77.7


def test_text_that_is_not_utf8_names_the_file_only(tmp_path: Path) -> None:
    path = tmp_path / "weight.csv"
    path.write_bytes("timestamp_local,weight_kg,source\n2026-11-01,77.7,Waage ü\n".encode("cp1252"))
    with pytest.raises(ValueError, match=r"^weight\.csv: not valid UTF-8 text$"):
        read_table(path, WEIGHT, WeighIn)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("2026-11-01T07:00:00+01:00,77.7kg,FITBIT", "row 2: weight_kg is not a valid REAL"),
        (",77.7,FITBIT", "row 2: timestamp_local is empty"),
        ("2026-11-01T07:00:00+01:00,77.7", "row 2 has 2 cells, expected 3"),
    ],
)
def test_bad_rows_raise_without_the_cell(tmp_path: Path, line: str, message: str) -> None:
    path = write(tmp_path / "weight.csv", f"timestamp_local,weight_kg,source\n{line}\n")
    with pytest.raises(ValueError, match=message) as caught:
        read_table(path, WEIGHT, WeighIn)
    assert "77.7" not in str(caught.value)
    error = caught.value  # no chained exception (which would quote the cell) is shown
    assert error.__cause__ is None and (error.__context__ is None or error.__suppress_context__)


def test_a_bad_bool_raises_without_the_cell(tmp_path: Path) -> None:
    header = ",".join(DAILY.names)
    line = ",".join(
        "2026-11-01" if n == "date" else "yes" if n == "is_partial" else "" for n in DAILY.names
    )
    with pytest.raises(ValueError, match="is_partial is not a valid BOOL") as caught:
        read_table(write(tmp_path / "daily.csv", f"{header}\n{line}\n"), DAILY, Day)
    assert "yes" not in str(caught.value)


# -- HealthData: known answers from tests/golden (demo seed 1, 2026-10-05 .. 2026-10-26) -------


@pytest.fixture
def health() -> HealthData:
    return HealthData(EXPECTED)


def d(text: str) -> date:
    return date.fromisoformat(text)


def test_daily_is_inclusive_and_skips_days_without_data(health: HealthData) -> None:
    assert [r.date for r in health.daily(d("2026-10-20"), d("2026-10-23"))] == [
        "2026-10-20",
        "2026-10-22",  # 2026-10-21 has no data
        "2026-10-23",
    ]
    (first,) = health.daily(d("2026-10-05"), d("2026-10-05"))
    assert (first.steps, first.distance_km, first.resting_hr_bpm) == (12064, 8.942, 57.0)
    assert len(health.daily()) == 21 and health.daily(end=d("2026-10-04")) == []
    assert [r.date for r in health.daily(start=d("2026-10-26"))] == ["2026-10-26"]


def test_runs_carry_facts_splits_and_partial_flag(health: HealthData) -> None:
    runs = health.runs()
    assert len(runs) == 9 and all(r.workout.type == "RUNNING" for r in runs)
    (last,) = health.runs(d("2026-10-24"), d("2026-10-26"))
    assert last.workout.id == "run-20261025" and last.is_partial is True
    assert last.facts is not None and last.facts.distance_km == 13.124
    assert [s.km_no for s in last.splits] == list(range(1, 15))
    (first,) = health.runs(d("2026-10-06"), d("2026-10-06"))
    assert first.is_partial is False and len(first.splits) == 6
    assert first.facts is not None and first.facts.first_km_pace_min_km == 6.768


def test_nights_carry_stages_and_partial_flag(health: HealthData) -> None:
    nights = health.sleep(d("2026-10-24"), d("2026-10-26"))  # no sleep ends on 2026-10-26
    assert [(n.sleep.id, n.is_partial) for n in nights] == [
        ("sleep-20261024", True),
        ("sleep-20261025", True),
    ]
    assert len(nights[1].stages) == 26 and {s.sleep_id for s in nights[1].stages} == {
        "sleep-20261025"
    }
    (night,) = health.sleep(d("2026-10-05"), d("2026-10-05"))
    assert (night.sleep.is_main, night.sleep.asleep_h, night.is_partial) == (True, 6.9, False)


def test_weekly_returns_weeks_that_overlap_the_range(health: HealthData) -> None:
    assert [w.week_start for w in health.weekly()] == [
        "2026-10-05",
        "2026-10-12",
        "2026-10-19",
        "2026-10-26",
    ]
    assert [w.week_start for w in health.weekly(d("2026-10-11"), d("2026-10-12"))] == [
        "2026-10-05",
        "2026-10-12",
    ]
    (week,) = health.weekly(d("2026-10-19"), d("2026-10-19"))
    assert (week.runs, week.run_km, week.long_run_km) == (2, 17.01, 13.124)
    (empty,) = health.weekly(start=d("2026-10-26"))
    assert (empty.runs, empty.run_km, empty.long_run_km) == (0, 0.0, None)


def test_personal_bests(health: HealthData) -> None:
    assert [(b.record, b.workout_id, b.pace_min_km) for b in health.personal_bests()] == [
        ("best_1km_split", "run-20261015", 5.584),
        ("best_run_5k", "run-20261015", 6.034),
        ("best_run_10k", "run-20261025", 7.014),
    ]


def test_freshness_with_and_without_meta(health: HealthData) -> None:
    expected = Freshness(
        first_day="2026-10-05",
        last_day="2026-10-26",
        complete_through="2026-10-23",
        partial_days=("2026-10-24", "2026-10-25", "2026-10-26"),
        last_fetch_utc=None,
    )
    assert health.freshness() == expected
    with_meta = HealthData(EXPECTED, META).freshness()
    assert with_meta == dataclasses.replace(expected, last_fetch_utc="2026-10-26T04:10:00Z")


@pytest.mark.parametrize("method", ["daily", "sleep", "runs", "weekly"])
def test_start_after_end_is_refused(health: HealthData, method: str) -> None:
    with pytest.raises(ValueError, match="start 2026-10-06 is after end 2026-10-05"):
        getattr(health, method)(d("2026-10-06"), d("2026-10-05"))
    assert getattr(health, method)(d("2026-10-05"), d("2026-10-05")) is not None  # equal is fine


def test_every_call_reads_the_files_again(tmp_path: Path) -> None:
    folder = shutil.copytree(EXPECTED, tmp_path / "derived")
    health = HealthData(folder)
    assert len(health.daily()) == 21
    daily = folder / "daily.csv"
    lines = daily.read_text(encoding="utf-8").splitlines(keepends=True)
    daily.write_text("".join(lines[:-1]), encoding="utf-8", newline="")
    assert len(health.daily()) == 20
    (folder / "quality.csv").unlink()
    with pytest.raises(FileNotFoundError):
        health.freshness()


def test_meta_without_a_fetch_time_gives_none(tmp_path: Path) -> None:
    for body in ('{"api_errors": {}}', "[1, 2]", '{"last_fetch_utc": 20261026}'):
        (tmp_path / "_meta.json").write_text(body, encoding="utf-8")
        assert HealthData(EXPECTED, tmp_path / "_meta.json").freshness().last_fetch_utc is None


def test_tables_with_only_a_header_give_empty_answers(tmp_path: Path) -> None:
    for table in TABLES:
        if table.csv:
            (tmp_path / f"{table.name}.csv").write_text(csv_text(table, []), encoding="utf-8")
    health = HealthData(tmp_path)
    assert health.daily() == health.sleep() == health.runs() == health.weekly() == []
    assert health.freshness() == Freshness(None, None, None, (), None)


# -- the query command ------------------------------------------------------------------


def query(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, object, str]:
    code = main(["query", *argv])
    out, err = capsys.readouterr()
    return code, json.loads(out) if out else None, err


def test_query_daily_prints_json_rows(capsys: pytest.CaptureFixture[str]) -> None:
    code, rows, _ = query(
        capsys, "daily", "--derived", str(EXPECTED), "--start", "2026-10-05", "--end", "2026-10-06"
    )
    assert code == 0 and [r["date"] for r in rows] == ["2026-10-05", "2026-10-06"]
    assert rows[0]["steps"] == 12064 and rows[0]["is_partial"] is False
    assert list(rows[0]) == DAILY.names


def test_query_runs_sleep_weekly_and_pbs(capsys: pytest.CaptureFixture[str]) -> None:
    derived = ("--derived", str(EXPECTED))
    _, runs, _ = query(capsys, "runs", *derived, "--start", "2026-10-25")
    assert [(r["workout"]["id"], r["is_partial"], len(r["splits"])) for r in runs] == [
        ("run-20261025", True, 14)
    ]
    assert runs[0]["facts"]["distance_km"] == 13.124
    _, nights, _ = query(capsys, "sleep", *derived, "--end", "2026-10-05")
    assert [n["sleep"]["id"] for n in nights] == ["sleep-20261005"]
    _, weeks, _ = query(capsys, "weekly", *derived)
    assert len(weeks) == 4
    _, bests, _ = query(capsys, "pbs", *derived)
    assert [b["record"] for b in bests] == ["best_1km_split", "best_run_5k", "best_run_10k"]


def test_query_freshness_with_meta(capsys: pytest.CaptureFixture[str]) -> None:
    _, without, _ = query(capsys, "freshness", "--derived", str(EXPECTED))
    _, with_meta, _ = query(capsys, "freshness", "--derived", str(EXPECTED), "--meta", str(META))
    assert without["last_fetch_utc"] is None
    assert with_meta == {**without, "last_fetch_utc": "2026-10-26T04:10:00Z"}
    assert with_meta["partial_days"] == ["2026-10-24", "2026-10-25", "2026-10-26"]


def test_query_errors_are_one_line(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code, out, err = query(
        capsys, "weekly", "--derived", str(EXPECTED), "--start", "2026-10-06", "--end", "2026-10-05"
    )
    assert (code, out, err) == (1, None, "error: start 2026-10-06 is after end 2026-10-05\n")
    code, out, err = query(capsys, "daily", "--derived", str(tmp_path / "missing"))
    assert code == 1 and out is None and err.startswith("error: ")


def test_query_options_per_table() -> None:
    parser = build_parser()
    for table in ("daily", "sleep", "runs", "weekly"):
        args = parser.parse_args(["query", table, "--derived", "d", "--start", "2026-10-05"])
        assert (args.derived, args.start, args.end) == (Path("d"), d("2026-10-05"), None)
    assert vars(parser.parse_args(["query", "pbs", "--derived", "d"])) == {
        "command": "query",
        "table": "pbs",
        "derived": Path("d"),
    }
    args = parser.parse_args(["query", "freshness", "--derived", "d", "--meta", "m.json"])
    assert args.meta == Path("m.json")
    for argv in (["query", "pbs", "--derived", "d", "--start", "2026-10-05"], ["query", "daily"]):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)


# -- notes, quality and the schema re-export ----------------------------------------------


def test_the_note_model_mirrors_the_notes_table() -> None:
    from google_health_claude.derive.schema import NOTES
    from google_health_claude.query.models import Note

    assert [f.name for f in dataclasses.fields(Note)] == NOTES.names
    assert set(typing.get_type_hints(Note).values()) == {str | None}
    assert all(column.kind == "TEXT" for column in NOTES.columns)


def golden_copy_with_notes(tmp_path: Path, lines: list[str]) -> Path:
    """The golden folder with an invented notes.csv; the golden files stay untouched."""
    folder = shutil.copytree(EXPECTED, tmp_path / "derived")
    header = "date,rpe_1_10,feeling,pain,shoes,other\n"
    write(folder / "notes.csv", header + "".join(f"{line}\n" for line in lines))
    return folder


def test_notes_are_filtered_by_date_and_dateless_notes_skipped(tmp_path: Path) -> None:
    folder = golden_copy_with_notes(
        tmp_path,
        [
            "2026-10-18,7,heavy legs,,Shoe A,",
            ",4,no date,,,",
            "18.10.2026,4,not ISO,,,",
            "20261018,4,basic ISO form (fromisoformat takes it on 3.11+),,,",
            "2026-02-30,4,not a real day,,,",
            "2026-10-19,3,fine,left calf,,",
            "2026-10-19,,,,,second note that day",
        ],
    )
    health = HealthData(folder)
    assert health.has_notes()
    assert [(n.date, n.rpe_1_10, n.feeling) for n in health.notes()] == [
        ("2026-10-18", "7", "heavy legs"),
        ("2026-10-19", "3", "fine"),
        ("2026-10-19", None, None),
    ]
    (note,) = health.notes(d("2026-10-18"), d("2026-10-18"))
    assert (note.pain, note.shoes, note.other) == (None, "Shoe A", None)
    assert [n.other for n in health.notes(start=d("2026-10-19"))] == [None, "second note that day"]
    with pytest.raises(ValueError, match="start 2026-10-19 is after end 2026-10-18"):
        health.notes(d("2026-10-19"), d("2026-10-18"))


def test_golden_notes_are_empty_and_a_missing_file_is_not_an_error(
    tmp_path: Path, health: HealthData
) -> None:
    assert health.has_notes() and health.notes() == []
    folder = shutil.copytree(EXPECTED, tmp_path / "derived")
    (folder / "notes.csv").unlink()
    assert not HealthData(folder).has_notes() and HealthData(folder).notes() == []


def test_quality_rows_by_date(health: HealthData) -> None:
    rows = health.quality(d("2026-10-19"), d("2026-10-22"))
    assert [(q.date, q.hrv_outlier, q.resting_hr_outlier, q.spo2_outlier) for q in rows] == [
        ("2026-10-19", False, False, None),
        ("2026-10-20", True, True, False),
        ("2026-10-22", False, False, False),  # 2026-10-21 has no data
    ]
    assert len(health.quality()) == 21
    (last,) = health.quality(start=d("2026-10-26"))
    assert last.is_partial is True and last.missing_metrics is not None
    assert last.missing_metrics.split(";")[:2] == [
        "daily-resting-heart-rate",
        "daily-heart-rate-variability",
    ]
    with pytest.raises(ValueError, match="is after end"):
        health.quality(d("2026-10-06"), d("2026-10-05"))


def test_schema_markdown_is_re_exported_from_query() -> None:
    from google_health_claude import query
    from google_health_claude.derive import schema

    assert query.schema_markdown is schema.schema_markdown
    assert "## notes (CSV and SQLite)" in query.schema_markdown()
