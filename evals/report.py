"""Markdown from results files: a run's summary, and a before/after comparison.

python -m evals.report evals/results/<run>.json                 # summary
python -m evals.report evals/results/<before>.json <after>.json # before/after
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

from .grade import CRITERIA

Results = dict[str, Any]
Record = dict[str, Any]
LABELS = {"mcp": "MCP server", "files": "Files only"}


def _records(results: Results, setup: str, part: str = "all") -> list[Record]:
    out = [r for r in results["records"] if r["setup"] == setup]
    if part == "tuning":
        return [r for r in out if not r["held_out"]]
    if part == "held_out":
        return [r for r in out if r["held_out"]]
    return out


def _ratio(hit: int, total: int) -> str:
    return f"{hit}/{total}" if total else "-"


def criterion_counts(records: list[Record], criterion: str) -> tuple[int, int]:
    """(passes, applicable): n/a verdicts do not count; an ungraded answer counts as a fail."""
    passes = applicable = 0
    for r in records:
        verdict = r["grade"]["criteria"].get(criterion, {}).get("verdict", "fail")
        if verdict != "n/a":
            applicable += 1
            passes += verdict == "pass"
    return passes, applicable


def metrics(records: list[Record]) -> dict[str, str]:
    """One column of the summary table."""
    if not records:
        return {}
    grades = [r["grade"] for r in records]
    rows = {
        "Correct answers": _ratio(sum(g["correct"] for g in grades), len(grades)),
        "Numbers within tolerance": _ratio(
            sum(g["numbers_passed"] for g in grades), sum(g["numbers_graded"] for g in grades)
        ),
        "Facts stated": _ratio(
            sum(g["facts_met"] for g in grades), sum(g["facts_total"] for g in grades)
        ),
    }
    met = total = 0
    for criterion in CRITERIA:
        passes, applicable = criterion_counts(records, criterion)
        met, total = met + passes, total + applicable
        rows[f"- {criterion}"] = _ratio(passes, applicable)
    limited = [g for g in grades if g["word_limit"] is not None]
    for g in limited:
        met, total = met + bool(g["within_word_limit"]), total + 1
    rows["- word limit"] = (
        ", ".join(f"{g['word_count']}/{g['word_limit']} words" for g in limited) or "-"
    )
    rows = _insert_after(rows, "Facts stated", "Criteria met", _ratio(met, total))
    calls = [r["tool_call_count"] for r in records]
    rows["Tool calls (mean / max)"] = f"{statistics.mean(calls):.1f} / {max(calls)}"
    rows["Tool errors"] = str(sum(t["is_error"] for r in records for t in r["tool_calls"]))
    rows["Input tokens, mean (incl. cache)"] = (
        f"{statistics.mean(r['input_tokens'] for r in records):,.0f}"
    )
    rows["Output tokens, mean"] = f"{statistics.mean(r['output_tokens'] for r in records):,.0f}"
    rows["Time, mean (s)"] = f"{statistics.mean(r['duration_s'] for r in records):.0f}"
    rows["Cost, total (USD)"] = f"{sum(r['cost_usd'] for r in records):.2f}"
    rows["Failed calls"] = str(sum(r["error"] is not None for r in records))
    return rows


def _insert_after(rows: dict[str, str], after: str, key: str, value: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in rows.items():
        out[k] = v
        if k == after:
            out[key] = value
    return out


def _table(columns: dict[str, dict[str, str]]) -> list[str]:
    names = list(columns)
    keys = list(next(iter(columns.values())))
    lines = ["| | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
    for key in keys:
        lines.append(f"| {key} | " + " | ".join(columns[n].get(key, "-") for n in names) + " |")
    return lines


def _per_question(results: Results) -> list[str]:
    setups = results["setups"]
    head = "| question | " + " | ".join(LABELS.get(s, s) for s in setups) + " |"
    lines = [head, "|---" * (len(setups) + 1) + "|"]
    by_key = {(r["id"], r["setup"]): r for r in results["records"]}
    for qid in results["questions"]:
        cells = []
        for setup in setups:
            r = by_key.get((qid, setup))
            if r is None:
                cells.append("-")
                continue
            g = r["grade"]
            fails = [
                c for c in CRITERIA if g["criteria"].get(c, {}).get("verdict", "fail") == "fail"
            ]
            if g["within_word_limit"] is False:
                fails.append(f"words {g['word_count']}")
            cell = (
                f"{'yes' if g['correct'] else 'no'}; nums {g['numbers_passed']}/"
                f"{g['numbers_graded']}, facts {g['facts_met']}/{g['facts_total']}; "
                f"{r['tool_call_count']} calls, {r['duration_s']:.0f}s"
            )
            if fails:
                cell += "; fails: " + ", ".join(fails)
            if r["error"]:
                cell += "; ERROR"
            cells.append(cell)
        held = " (held out)" if by_key[(qid, setups[0])]["held_out"] else ""
        lines.append(f"| {qid}{held} | " + " | ".join(cells) + " |")
    return lines


def summary(results: Results) -> str:
    lines = [
        f"# Eval {results['name']}",
        "",
        f"{results['claude_version']}; answers by {results['model']} (effort "
        f"{results['effort']}), graded by {results['grader_model']}; code at "
        f"{results['git']['commit']}{' (uncommitted changes)' if results['git']['dirty'] else ''}.",
        "",
    ]
    for again in results.get("regraded", []):
        lines += [
            f"Re-graded {', '.join(again['questions'])} on {again['utc'][:10]} with the rubric "
            f"at {again['code']['commit']}; the answers were not run again: {again['reason']}",
            "",
        ]
    columns = {LABELS.get(s, s): metrics(_records(results, s)) for s in results["setups"]}
    lines += _table(columns)
    held_out = [r for r in results["records"] if r["held_out"]]
    if held_out and len(held_out) < len(results["records"]):
        lines += ["", "Tuning and held-out questions separately (correct answers):", ""]
        split = {
            f"{LABELS.get(s, s)}, {part.replace('_', '-')}": metrics(_records(results, s, part))
            for s in results["setups"]
            for part in ("tuning", "held_out")
        }
        lines += _table({k: {"Correct answers": v["Correct answers"]} for k, v in split.items()})
    lines += ["", "## Per question", "", *_per_question(results)]
    return "\n".join(lines) + "\n"


def compare(before: Results, after: Results) -> str:
    """Before/after for every setup present in both, all questions and held-out alone."""
    lines = [f"# {before['name']} vs {after['name']}", ""]
    for part, title in (("all", "All questions"), ("held_out", "Held-out questions only")):
        columns: dict[str, dict[str, str]] = {}
        for setup in before["setups"]:
            if setup not in after["setups"]:
                continue
            columns[f"{LABELS.get(setup, setup)}, before"] = metrics(_records(before, setup, part))
            columns[f"{LABELS.get(setup, setup)}, after"] = metrics(_records(after, setup, part))
        if all(columns.values()):
            lines += [f"## {title}", "", *_table(columns), ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("results", nargs="+", type=Path, help="one file, or before and after")
    args = parser.parse_args()
    loaded = [json.loads(p.read_text(encoding="utf-8")) for p in args.results]
    print(summary(loaded[0]) if len(loaded) == 1 else compare(loaded[0], loaded[1]))


if __name__ == "__main__":
    main()
