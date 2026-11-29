"""Run the eval: each question through `claude -p`, with the MCP server and file-only.

    python -m evals.run --label before --questions tuning
    python -m evals.run --label dry --questions q04_sick_day,q13_weekly_review

Setups:
  mcp    the google-health server on evals/data (auto-pull off), its five tools and the
         two MCP resource tools; nothing else.
  files  no MCP server; Read, Glob and Grep on a folder holding only the derived CSVs
         and schema.md (the earlier claude.ai Project setup). Never tuned.

Writes evals/results/<date>-<label>.json (answers, tool calls, usage, grades) and
<date>-<label>.md (summary). Raw transcripts go to evals/results/transcripts/, which
git ignores: they also hold session metadata. Run from PowerShell, not Git Bash,
which rewrites "/mcp__..." arguments.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import claude_cli, grade, questions, report
from .claude_cli import CallResult
from .dataset import DATA, copy_derived
from .questions import Question

RESULTS = Path(__file__).parent / "results"
SETUPS = ("mcp", "files")
EXPECTED_SERVERS = {"mcp": [claude_cli.MCP_SERVER], "files": []}


def scrub(text: str, *folders: Path) -> str:
    """Local paths out of stored text: the run's folders, then the home folder."""
    for folder, label in [*((f, "<workdir>") for f in folders), (Path.home(), "~")]:
        spellings = {
            str(folder),
            folder.as_posix(),
            str(folder).replace("\\", "\\\\"),
            dashed(folder),  # how ~/.claude/projects names a folder (memory paths)
        }
        for spelling in sorted(spellings, key=len, reverse=True):
            # Any case: Windows paths are case-insensitive and tools print either.
            text = re.compile(re.escape(spelling), re.IGNORECASE).sub(label, text)
    return text


def scrub_call(call: CallResult, workdir: Path) -> CallResult:
    """The answer, the error and every tool input without local paths."""
    call.answer = scrub(call.answer, workdir)
    if call.error is not None:
        call.error = scrub(call.error, workdir)
    for i, tool in enumerate(call.tool_calls):
        clean = json.loads(scrub(json.dumps(tool.input), workdir))
        call.tool_calls[i] = claude_cli.ToolCall(tool.name, clean, tool.result_chars, tool.is_error)
    return call


def dashed(folder: Path) -> str:
    """A path as Claude Code's project folder name: every non-alphanumeric becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(folder))


def answer(q: Question, setup: str, opts: argparse.Namespace, transcript: Path) -> CallResult:
    with claude_cli.fresh_folder(f"ghc-eval-{setup}-") as workdir:
        if setup == "mcp":
            args = claude_cli.mcp_args(opts.mcp_config, opts.model, opts.effort)
        else:
            copy_derived(workdir)
            args = claude_cli.files_args(opts.model, opts.effort)
        try:
            stdout = claude_cli.run(args, q.prompt_for(setup), workdir, transcript)
            call = claude_cli.parse_stream(stdout)
        except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as err:
            # claude's stderr can name the working folder or the home folder.
            failed = CallResult(answer="", error=f"{type(err).__name__}: {err}")
            return scrub_call(failed, workdir)
    problem = claude_cli.isolation_problem(call, EXPECTED_SERVERS[setup])
    if problem is not None:
        call.error = f"not isolated: {problem}"
    return scrub_call(call, workdir)


def grader_call(prompt: str, schema: dict[str, Any], opts: argparse.Namespace) -> CallResult:
    args = claude_cli.grader_args(opts.grader_model, opts.grader_effort, schema)
    try:
        with claude_cli.fresh_folder("ghc-eval-grader-") as workdir:
            return claude_cli.parse_json(claude_cli.run(args, prompt, workdir))
    except (RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError) as err:
        return CallResult(answer="", error=f"{type(err).__name__}: {err}")


def grade_answer(q: Question, text: str, opts: argparse.Namespace) -> tuple[grade.Grade, float]:
    extract = grader_call(grade.extract_prompt(q, text), grade.extract_schema(q), opts)
    rubric = grader_call(grade.grade_prompt(q, text), grade.grade_schema(q), opts)
    result = grade.assemble(
        q,
        text,
        extract.structured if extract.error is None else None,
        rubric.structured if rubric.error is None else None,
    )
    return result, extract.cost_usd + rubric.cost_usd


def run_one(q: Question, setup: str, opts: argparse.Namespace) -> dict[str, Any]:
    transcript = opts.transcripts / setup / f"{q.id}.jsonl"
    call = answer(q, setup, opts, transcript)
    print(f"  answered {setup}/{q.id} in {call.duration_s}s", file=sys.stderr, flush=True)
    if call.error is None:
        graded, grader_cost = grade_answer(q, call.answer, opts)
    else:
        graded, grader_cost = grade.Grade(error=f"answer failed: {call.error}"), 0.0
    record = {
        "id": q.id,
        "held_out": q.held_out,
        "setup": setup,
        "prompt": q.prompt_for(setup),
        "answer": call.answer,
        "error": call.error,
        "tool_call_count": len(call.tool_calls),
        "tool_calls": [asdict(t) for t in call.tool_calls],
        "input_tokens": call.input_tokens,
        "output_tokens": call.output_tokens,
        "cost_usd": round(call.cost_usd, 4),
        "grader_cost_usd": round(grader_cost, 4),
        "duration_s": call.duration_s,
        "num_turns": call.num_turns,
        "permission_denials": call.permission_denials,
        "grade": graded.to_json(),
    }
    print(f"  graded {setup}/{q.id}: correct={graded.correct}", file=sys.stderr, flush=True)
    return record


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed git arguments, no shell
            ["git", *args],  # noqa: S607 - git from PATH, as every developer tool here
            capture_output=True,
            text=True,
            check=False,
            cwd=Path(__file__).parent,
        )
        return done.stdout.strip()

    return {"commit": git("rev-parse", "--short", "HEAD"), "dirty": bool(git("status", "--short"))}


def claude_version() -> str:
    done = subprocess.run(  # noqa: S603 - fixed executable and argument, no shell
        [claude_cli.claude_executable(), "--version"], capture_output=True, text=True, check=False
    )
    return done.stdout.strip()


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--label", required=True, help="run name, e.g. before or after")
    parser.add_argument("--questions", default="all", help="all | tuning | held_out | id,id")
    parser.add_argument("--setups", default="mcp,files", help="mcp,files | mcp | files")
    parser.add_argument("--model", default="opus")
    parser.add_argument("--effort", default="high")
    parser.add_argument("--grader-model", default="opus")
    parser.add_argument("--grader-effort", default="high")
    parser.add_argument("--workers", type=int, default=3)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    opts = parse_args(argv)
    chosen = questions.select(questions.load(), opts.questions)
    setups = [s for s in opts.setups.split(",") if s]
    if not set(setups) <= set(SETUPS):
        raise SystemExit(f"unknown setup in {opts.setups}")
    started = datetime.now(timezone.utc)
    name = f"{started.date().isoformat()}-{opts.label}"
    opts.transcripts = RESULTS / "transcripts" / name
    with tempfile.TemporaryDirectory(prefix="ghc-eval-config-") as tmp:
        opts.mcp_config = Path(tmp) / "mcp.json"
        config = claude_cli.mcp_config(DATA / "derived", DATA / "_meta.json")
        opts.mcp_config.write_text(json.dumps(config), encoding="utf-8")
        jobs = [(q, s) for q in chosen for s in setups]
        print(f"{name}: {len(jobs)} calls, {opts.workers} at a time", file=sys.stderr)
        with ThreadPoolExecutor(max_workers=opts.workers) as pool:
            records = list(pool.map(lambda job: run_one(job[0], job[1], opts), jobs))
    results = {
        "name": name,
        "started_utc": started.isoformat(timespec="seconds"),
        "finished_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "claude_version": claude_version(),
        "model": opts.model,
        "effort": opts.effort,
        "grader_model": opts.grader_model,
        "grader_effort": opts.grader_effort,
        "git": git_state(),
        "questions": [q.id for q in chosen],
        "setups": setups,
        "records": records,
    }
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"{name}.json"
    out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = report.summary(results)
    out.with_suffix(".md").write_text(summary, encoding="utf-8")
    print(summary)
    print(f"wrote {out} and {out.with_suffix('.md').name}", file=sys.stderr)


if __name__ == "__main__":
    main()
