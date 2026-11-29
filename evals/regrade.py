"""Re-grade stored answers after a rubric fix, without running any answer again.

    python -m evals.regrade evals/results/<run>.json [...] --questions q01_easy_hr --reason "..."

For each stored answer of the chosen questions: the numbers are checked again by code
against the current questions.yaml, from the values the extractor read at the time (so
a fix must leave the quantity descriptions unchanged), and the rubric grader is called
again for the facts and criteria. Answers, tool calls and usage stay as they were. The
results file records each re-grade under "regraded"; its .md summary is rewritten.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import grade, questions, report, run


def regrade_record(
    record: dict[str, Any], q: questions.Question, opts: argparse.Namespace
) -> dict[str, Any]:
    stored = record["grade"]
    if record["error"] is not None:
        return record  # no answer to grade
    extracted = {n["name"]: n["stated"] for n in stored["numbers"]}
    if set(extracted) != {n.name for n in q.numbers}:
        raise SystemExit(f"{q.id}: the quantities changed; re-run the extractor instead")
    rubric = run.grader_call(grade.grade_prompt(q, record["answer"]), grade.grade_schema(q), opts)
    if rubric.error is not None:
        # Stop before anything is written: a failed call must not replace a stored grade.
        raise SystemExit(
            f"{record['setup']}/{q.id}: the grader call failed ({rubric.error}); "
            "nothing was rewritten"
        )
    graded = grade.assemble(q, record["answer"], extracted, rubric.structured)
    print(f"  regraded {record['setup']}/{q.id}: correct={graded.correct}", file=sys.stderr)
    return {
        **record,
        "grade": graded.to_json(),
        "grader_cost_usd": round(record["grader_cost_usd"] + rubric.cost_usd, 4),
    }


def regrade_file(path: Path, chosen: list[questions.Question], opts: argparse.Namespace) -> None:
    results = json.loads(path.read_text(encoding="utf-8"))
    opts.grader_model, opts.grader_effort = results["grader_model"], results["grader_effort"]
    by_id = {q.id: q for q in chosen}
    jobs = [(i, r) for i, r in enumerate(results["records"]) if r["id"] in by_id]
    with ThreadPoolExecutor(max_workers=4) as pool:
        done = list(pool.map(lambda job: regrade_record(job[1], by_id[job[1]["id"]], opts), jobs))
    for (i, _), record in zip(jobs, done, strict=True):
        results["records"][i] = record
    results.setdefault("regraded", []).append(
        {
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "questions": sorted(by_id),
            "code": run.git_state(),
            "reason": opts.reason,
        }
    )
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    path.with_suffix(".md").write_text(report.summary(results), encoding="utf-8")
    print(f"rewrote {path.name} and {path.with_suffix('.md').name}", file=sys.stderr)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", nargs="+", type=Path)
    parser.add_argument("--questions", required=True, help="comma-separated question ids")
    parser.add_argument("--reason", required=True, help="why, recorded in the results file")
    opts = parser.parse_args(argv)
    chosen = questions.select(questions.load(), opts.questions)
    for path in opts.results:
        regrade_file(path, chosen, opts)


if __name__ == "__main__":
    main()
