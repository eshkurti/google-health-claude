"""The eval harness (evals/): dataset, answer key, grading by code, isolation, reports.

Nothing here calls Claude; the stream-json below is written by hand in the shape
`claude -p --output-format stream-json --verbose` prints.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
from pathlib import Path
from typing import Any

import pytest

from evals import claude_cli, dataset, expected, grade, questions, regrade, report, run

# -- dataset and answer key ----------------------------------------------------------------


def test_rebuilding_the_dataset_reproduces_the_committed_files(tmp_path: Path) -> None:
    dataset.build(tmp_path)
    committed = dataset.DATA
    names = sorted(p.relative_to(committed).as_posix() for p in committed.rglob("*") if p.is_file())
    rebuilt = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert rebuilt == names
    for name in names:
        assert (tmp_path / name).read_bytes() == (committed / name).read_bytes(), name


def test_the_baseline_folder_holds_only_the_csvs_and_the_schema(tmp_path: Path) -> None:
    dataset.copy_derived(tmp_path)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert "schema.md" in files and "notes.csv" in files
    assert all(name.endswith((".csv", ".md")) for name in files)
    assert not (tmp_path / "_meta.json").exists()


def test_the_answer_key_matches_values_read_off_the_dataset() -> None:
    key = expected.compute_all()
    assert key["q04_sick_day"] == {
        "resting_hr_bpm": 69.0,
        "resting_hr_baseline_bpm": 57.0,
        "hrv_ms": 17.8,
        "hrv_baseline_ms": 43.6,
    }
    assert key["q02_deep_sleep_before_long_run"]["run_date"] == "2026-10-18"
    assert key["q03_freshness"] == {
        "last_day": "2026-11-16",
        "complete_through": "2026-11-13",
        "missing_day": "2026-11-11",
    }
    assert key["q05_recovered_today"]["date_answered"] == "2026-11-15"
    assert key["q12_calf_notes"]["second_calf_date"] == "2026-11-08"


def test_questions_load_with_four_held_out_and_a_key_for_every_number() -> None:
    loaded = questions.load()
    assert len(loaded) == 15
    assert sum(q.held_out for q in loaded) == 4
    for q in loaded:
        assert q.numbers and q.facts
        assert all(n.kind == "date" or n.tolerance >= 0 for n in q.numbers)


def test_select_picks_tuning_held_out_or_ids() -> None:
    loaded = questions.load()
    assert len(questions.select(loaded, "tuning")) == 11
    assert len(questions.select(loaded, "held_out")) == 4
    picked = questions.select(loaded, "q04_sick_day,q13_weekly_review")
    assert [q.id for q in picked] == ["q04_sick_day", "q13_weekly_review"]
    with pytest.raises(ValueError, match="unknown question ids"):
        questions.select(loaded, "q99")


def test_a_number_without_an_expected_value_is_refused(tmp_path: Path) -> None:
    text = questions.QUESTIONS.read_text(encoding="utf-8")
    broken = tmp_path / "q.yaml"
    broken.write_text(text.replace("name: hrv_baseline_ms", "name: invented_name"), "utf-8")
    with pytest.raises(ValueError, match="invented_name has no expected value"):
        questions.load(broken)


def test_alternatives_must_have_expected_values(tmp_path: Path) -> None:
    text = questions.QUESTIONS.read_text(encoding="utf-8")
    broken = tmp_path / "q.yaml"
    broken.write_text(text.replace("[easy_hr_weeks_1_2_same_km_bpm]", "[nowhere]"), "utf-8")
    with pytest.raises(ValueError, match="alternatives of easy_hr_weeks_1_2_bpm"):
        questions.load(broken)


def test_q01_accepts_whole_runs_or_the_same_km_splits() -> None:
    (q01,) = questions.select(questions.load(), "q01_easy_hr")
    paces = {n.name: (n.expected, n.alternatives) for n in q01.numbers}
    assert paces["easy_pace_weeks_1_2_s_per_km"] == (405.58, (413.35,))
    assert paces["easy_pace_weeks_5_6_s_per_km"] == (397.72, (401.5,))
    early = next(n for n in q01.numbers if n.name == "easy_pace_weeks_1_2_s_per_km")
    assert grade.check_number(early, 413).passed  # the same-km method
    assert grade.check_number(early, 405).passed  # whole runs
    assert not grade.check_number(early, 400).passed  # neither (5.6 and 13.4 away)
    assert "[405.58, 413.35]" in grade.grade_prompt(q01, "ANSWER")


def test_the_weekly_review_uses_the_servers_prompt_only_with_the_server() -> None:
    (review,) = questions.select(questions.load(), "q13_weekly_review")
    assert review.prompt_for("mcp") == "/mcp__google-health__weekly_review 2026-11-09"
    assert review.prompt_for("files") == review.question
    assert review.word_limit == 250


# -- grading by code -----------------------------------------------------------------------


def number(kind: str = "number", value: float | str = 10.0, required: bool = True) -> Any:
    return questions.Number("x", "x", kind, 0.5, required, value)  # type: ignore[arg-type]  # kind is a Literal; tests pass both


@pytest.mark.parametrize(
    ("stated", "passed"),
    [(10.5, True), (9.5, True), (10.51, False), ("10.2", True), ("ten", False), (None, False)],
)
def test_numbers_pass_within_the_tolerance(stated: Any, passed: bool) -> None:
    assert grade.check_number(number(), stated).passed is passed


def test_dates_must_match_and_optional_numbers_may_be_missing() -> None:
    assert grade.check_number(number("date", "2026-11-10"), "2026-11-10").passed is True
    assert grade.check_number(number("date", "2026-11-10"), "2026-11-11").passed is False
    assert grade.check_number(number(required=False), None).passed is None
    assert grade.check_number(number(required=False), 12).passed is False


def test_words_are_counted_as_a_reader_counts_them() -> None:
    assert grade.word_count("Resting HR **69 bpm** (+12) - see | the | table") == 8


def test_the_extractor_never_sees_the_expected_values() -> None:
    template = (grade.PROMPTS / "extract.md").read_text(encoding="utf-8")
    examples = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", template)]
    for q in questions.load():
        prompt = grade.extract_prompt(q, "ANSWER")
        assert "{{" not in prompt
        for n in q.numbers:
            if isinstance(n.expected, str) and n.expected not in q.question + n.describe:
                assert n.expected not in prompt, (q.id, n.name)
            for right in (n.expected, *n.alternatives):
                if isinstance(right, float):  # no worked example lands within the tolerance
                    assert all(abs(x - right) > n.tolerance for x in examples), (q.id, n.name)
        assert "tolerance" not in prompt.lower()


def test_the_grader_gets_the_rules_that_apply_to_the_question() -> None:
    by_id = {q.id: q for q in questions.load()}
    stale = grade.grade_prompt(by_id["q03_freshness"], "ANSWER")
    assert grade.FRESHNESS_REQUIRED in stale and "2026-11-11 (no data)" in stale
    plain = grade.grade_prompt(by_id["q01_easy_hr"], "ANSWER")
    assert grade.FRESHNESS_OPTIONAL in plain and grade.PARTIAL_NONE in plain
    assert "{{" not in stale + plain


def rubric(q: questions.Question, met: bool = True, verdict: str = "pass") -> dict[str, Any]:
    return {
        "facts": {f"fact_{i}": {"met": met, "reason": "r"} for i in range(1, len(q.facts) + 1)},
        "criteria": {c: {"verdict": verdict, "reason": "r"} for c in grade.CRITERIA},
    }


def test_an_answer_is_correct_only_with_every_number_and_fact() -> None:
    (q,) = questions.select(questions.load(), "q04_sick_day")
    right = {n.name: n.expected for n in q.numbers}
    assert grade.assemble(q, "a", right, rubric(q)).correct
    assert not grade.assemble(q, "a", {**right, "hrv_ms": 30}, rubric(q)).correct
    assert not grade.assemble(q, "a", right, rubric(q, met=False)).correct
    failed = grade.assemble(q, "a", None, rubric(q))
    assert not failed.correct and failed.error == "grader call failed"


def test_the_grade_schemas_name_every_number_fact_and_criterion() -> None:
    (q,) = questions.select(questions.load(), "q13_weekly_review")
    assert grade.extract_schema(q)["required"] == [n.name for n in q.numbers]
    schema = grade.grade_schema(q)
    assert schema["properties"]["facts"]["required"] == ["fact_1", "fact_2", "fact_3", "fact_4"]
    assert schema["properties"]["criteria"]["required"] == list(grade.CRITERIA)


# -- isolation and the stream --------------------------------------------------------------


def stream(*messages: dict[str, Any]) -> str:
    return "\n".join(json.dumps(m) for m in messages) + "\n"


INIT = {
    "type": "system",
    "subtype": "init",
    "mcp_servers": [{"name": "google-health", "status": "connected"}],
    "output_style": "default",
    "tools": ["mcp__google-health__check_recovery"],
}
RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "Resting HR was 69 bpm.",
    "duration_ms": 12340,
    "num_turns": 3,
    "total_cost_usd": 0.25,
    "permission_denials": [],
    "modelUsage": {
        "m1": {
            "inputTokens": 10,
            "cacheReadInputTokens": 100,
            "cacheCreationInputTokens": 5,
            "outputTokens": 40,
        },
        "m2": {"inputTokens": 1, "outputTokens": 2},
    },
}


def tool_use(uid: str, name: str) -> dict[str, Any]:
    content = [{"type": "tool_use", "id": uid, "name": name, "input": {"date": "2026-11-10"}}]
    return {"type": "assistant", "message": {"content": content}}


def tool_result(uid: str, text: str, error: bool = False) -> dict[str, Any]:
    part = {"type": "tool_result", "tool_use_id": uid, "content": text, "is_error": error}
    return {"type": "user", "message": {"content": [part]}}


def test_the_stream_gives_answer_tool_calls_and_usage() -> None:
    call = claude_cli.parse_stream(
        stream(
            INIT,
            tool_use("a", "mcp__google-health__check_recovery"),
            tool_result("a", "{...}"),
            tool_use("b", "mcp__google-health__get_runs"),
            tool_result("b", "bad date", error=True),
            tool_use("c", "mcp__google-health__get_trend"),
            RESULT,
        )
    )
    assert call.error is None and call.answer == "Resting HR was 69 bpm."
    assert [(t.name.rsplit("__", 1)[1], t.result_chars, t.is_error) for t in call.tool_calls] == [
        ("check_recovery", 5, False),
        ("get_runs", 8, True),
        ("get_trend", 0, True),  # never answered
    ]
    assert (call.input_tokens, call.output_tokens) == (116, 42)
    assert (call.duration_s, call.num_turns, call.cost_usd) == (12.3, 3, 0.25)
    assert claude_cli.isolation_problem(call, ["google-health"]) is None


def test_a_stream_without_a_result_is_an_error() -> None:
    assert claude_cli.parse_stream(stream(INIT)).error == "no result message"


def test_a_session_with_another_server_or_style_is_not_isolated() -> None:
    leaked = claude_cli.parse_stream(
        stream({**INIT, "mcp_servers": [{"name": "google-health"}, {"name": "real"}]}, RESULT)
    )
    assert "MCP servers" in (claude_cli.isolation_problem(leaked, ["google-health"]) or "")
    styled = claude_cli.parse_stream(stream({**INIT, "output_style": "Explanatory"}, RESULT))
    assert "output style" in (claude_cli.isolation_problem(styled, ["google-health"]) or "")
    assert claude_cli.isolation_problem(styled, []) is not None


def test_every_call_is_strict_about_mcp_and_uses_the_default_style(tmp_path: Path) -> None:
    for args in (
        claude_cli.mcp_args(tmp_path / "c.json", "opus", "high"),
        claude_cli.files_args("opus", "high"),
        claude_cli.grader_args("opus", "high", {"type": "object"}),
    ):
        assert "--strict-mcp-config" in args
        assert args[args.index("--settings") + 1] == '{"outputStyle": "default"}'
        assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert "--mcp-config" not in claude_cli.files_args("opus", "high")
    files = claude_cli.files_args("opus", "high")
    assert files[files.index("--tools") + 1] == "Read,Glob,Grep"


def test_the_server_reads_the_eval_dataset_without_auto_pull(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = claude_cli.mcp_config(dataset.DATA / "derived", dataset.DATA / "_meta.json")
    server = config["mcpServers"]["google-health"]
    assert "--auto-pull" not in server["args"] and server["env"] == {}
    assert Path(server["args"][server["args"].index("--derived") + 1]).parts[-3:] == (
        "evals",
        "data",
        "derived",
    )
    monkeypatch.setenv("GHC_AUTO_PULL", "1")
    monkeypatch.setenv("GHC_DERIVED_DIR", "elsewhere")
    assert not any(k.upper().startswith("GHC_") for k in claude_cli.clean_env())


def test_scrub_replaces_local_paths(tmp_path: Path) -> None:
    memory = f"{Path.home() / '.claude' / 'projects' / run.dashed(tmp_path)}"
    text = f"read {tmp_path / 'daily.csv'} and {Path.home() / 'x'} and {memory}"
    clean = run.scrub(text, tmp_path)
    assert str(tmp_path) not in clean and str(Path.home()) not in clean
    assert run.dashed(Path.home()) not in clean
    assert "<workdir>" in clean and "~" in clean


def test_scrub_ignores_the_case_of_a_path(tmp_path: Path) -> None:
    # Windows paths are case-insensitive, and tools print them in either case.
    text = f"in {str(tmp_path).upper()} and {str(Path.home()).lower()}"
    clean = run.scrub(text, tmp_path)
    assert clean == "in <workdir> and ~"


def test_a_failed_answer_stores_its_error_without_local_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def failing_claude(_args: object, _prompt: str, workdir: Path, _transcript: Path) -> str:
        raise RuntimeError(f"claude exited 1: cannot open {workdir / 'x'} under {Path.home()}")

    monkeypatch.setattr(run.claude_cli, "run", failing_claude)
    (q01,) = questions.select(questions.load(), "q01_easy_hr")
    opts = argparse.Namespace(model="opus", effort="high")
    call = run.answer(q01, "files", opts, tmp_path / "t.jsonl")
    assert call.error is not None and call.error.startswith("RuntimeError: claude exited 1")
    assert "<workdir>" in call.error and "~" in call.error
    assert str(Path.home()).lower() not in call.error.lower()


def test_a_scrubbed_call_has_no_local_path_in_its_answer_error_or_tool_inputs(
    tmp_path: Path,
) -> None:
    where = str(tmp_path / "daily.csv")
    call = claude_cli.CallResult(
        answer=f"read {where}",
        tool_calls=[claude_cli.ToolCall("Read", {"file_path": where}, 10, False)],
        error=f"error_max_turns: last text mentioned {where}",
    )
    clean = run.scrub_call(call, tmp_path)
    assert str(tmp_path) not in json.dumps(dataclasses.asdict(clean))
    assert clean.tool_calls[0].input == {"file_path": str(Path("<workdir>") / "daily.csv")}


# -- reports -------------------------------------------------------------------------------


def record(qid: str, setup: str, correct: bool, verdict: str = "pass", held: bool = False) -> Any:
    criteria = {c: {"verdict": verdict, "reason": ""} for c in grade.CRITERIA}
    return {
        "id": qid,
        "setup": setup,
        "held_out": held,
        "error": None,
        "tool_call_count": 2,
        "tool_calls": [{"is_error": False}, {"is_error": True}],
        "input_tokens": 1000,
        "output_tokens": 100,
        "cost_usd": 0.5,
        "duration_s": 20.0,
        "grade": {
            "correct": correct,
            "numbers_passed": 2 if correct else 1,
            "numbers_graded": 2,
            "facts_met": 1,
            "facts_total": 1,
            "word_count": 300,
            "word_limit": 250 if qid == "q2" else None,
            "within_word_limit": False if qid == "q2" else None,
            "criteria": criteria,
        },
    }


RESULTS = {
    "name": "2026-11-28-test",
    "claude_version": "x",
    "model": "opus",
    "effort": "high",
    "grader_model": "opus",
    "git": {"commit": "abc", "dirty": False},
    "questions": ["q1", "q2"],
    "setups": ["mcp", "files"],
    "records": [
        record("q1", "mcp", True),
        record("q2", "mcp", False, verdict="fail", held=True),
        record("q1", "files", False, verdict="n/a"),
        record("q2", "files", False, held=True),
    ],
}


def test_criteria_leave_out_not_applicable_verdicts() -> None:
    records = [r for r in RESULTS["records"] if r["setup"] == "files"]
    assert report.criterion_counts(records, "freshness_advice") == (1, 1)


def test_the_summary_shows_both_setups_side_by_side() -> None:
    text = report.summary(RESULTS)
    assert "| | MCP server | Files only |" in text
    assert "| Correct answers | 1/2 | 0/2 |" in text
    assert "| Criteria met | 4/9 | 4/5 |" in text  # 8 criteria + 1 word limit, 4 n/a
    assert "| - word limit | 300/250 words | 300/250 words |" in text
    assert "| q2 (held out) | no;" in text and "fails: no_invented_score" in text


def test_the_comparison_has_before_after_columns_and_a_held_out_table() -> None:
    text = report.compare(RESULTS, {**RESULTS, "name": "after"})
    assert "MCP server, before | MCP server, after" in text
    assert "## Held-out questions only" in text


def test_the_summary_names_a_regrade() -> None:
    again = {
        **RESULTS,
        "regraded": [
            {
                "utc": "2026-11-29T10:00:00+00:00",
                "questions": ["q1"],
                "code": {"commit": "def", "dirty": False},
                "reason": "rubric fix",
            }
        ],
    }
    assert (
        "Re-graded q1 on 2026-11-29 with the rubric at def; the answers were not run again: "
        "rubric fix" in report.summary(again)
    )


def test_a_regrade_keeps_the_answer_and_rechecks_numbers_by_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (q01,) = questions.select(questions.load(), "q01_easy_hr")
    stated = {n.name: v for n, v in zip(q01.numbers, [144.8, 144.4, 413, 402], strict=True)}
    old = grade.assemble(q01, "the answer", stated, rubric(q01))
    record = {
        "error": None,
        "answer": "the answer",
        "setup": "mcp",
        "grader_cost_usd": 0.1,
        "grade": old.to_json(),
        "tool_call_count": 3,
    }
    called = claude_cli.CallResult(answer="", structured=rubric(q01), cost_usd=0.05)
    monkeypatch.setattr(regrade.run, "grader_call", lambda *_args: called)
    again = regrade.regrade_record(record, q01, argparse.Namespace())
    assert again["answer"] == "the answer" and again["tool_call_count"] == 3
    assert again["grade"]["numbers_passed"] == 4 and again["grade"]["correct"]
    assert again["grader_cost_usd"] == 0.15


def test_a_failed_grader_call_never_overwrites_a_stored_grade(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (q01,) = questions.select(questions.load(), "q01_easy_hr")
    stated = {n.name: v for n, v in zip(q01.numbers, [144.8, 144.4, 413, 402], strict=True)}
    record = {
        "id": q01.id,
        "error": None,
        "answer": "the answer",
        "setup": "mcp",
        "grader_cost_usd": 0.1,
        "grade": grade.assemble(q01, "the answer", stated, rubric(q01)).to_json(),
    }
    results = {"grader_model": "opus", "grader_effort": "high", "records": [record]}
    path = tmp_path / "run.json"
    path.write_text(json.dumps(results), encoding="utf-8")
    stored = path.read_text(encoding="utf-8")
    failed = claude_cli.CallResult(answer="", error="TimeoutExpired: claude timed out")
    monkeypatch.setattr(regrade.run, "grader_call", lambda *_args: failed)
    with pytest.raises(SystemExit, match="grader call failed"):
        regrade.regrade_file(path, [q01], argparse.Namespace(reason="test"))
    assert path.read_text(encoding="utf-8") == stored
    assert not path.with_suffix(".md").exists()
