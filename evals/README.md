# Evals: how well Claude answers through the MCP server

15 realistic questions about a fixed, invented dataset, each sent through Claude Code
headless (`claude -p`) in two setups and graded the same way:

- **MCP server**: the `google-health` server on `evals/data`, auto-pull off. Tools: its five
  tools plus the two MCP resource tools.
- **Files only** (the baseline, never tuned): no MCP server; `Read`, `Glob` and `Grep` on a
  folder holding only the derived CSVs and `schema.md`, the way the earlier claude.ai Project
  held them.

Every value in `evals/` is invented.

## Files

| Path | What it is |
|---|---|
| `data/` | `demo --seed 7 --weeks 6`, derived, plus a hand-written `notes.csv` (`dataset.py` rebuilds it; a test checks the rebuild matches) |
| `questions.yaml` | the questions, the numbers each answer must state (with tolerance), the facts it must state, which criteria apply; 4 are held out |
| `expected.py` | the expected values, computed from the CSVs with plain `csv` reads, independent of the query layer the server uses |
| `prompts/extract.md` | the blind extractor: reads the values an answer states without seeing the expected ones |
| `prompts/grade.md` | the rubric grader: facts and the four criteria |
| `run.py`, `claude_cli.py`, `grade.py`, `report.py` | the runner, the isolated `claude -p` calls, grading, the summaries |
| `results/<date>-<label>.json/.md` | every answer, tool call, token count and grade; raw transcripts stay in the git-ignored `results/transcripts/` |

## Grading

- **Numbers, by code.** The extractor call returns the value the answer states for each
  quantity (or null). Code compares it with the expected value within the tolerance; dates
  must be equal.
- **Facts and criteria, by a separate grader call** with a rubric more specific than the
  question. The criteria:
  - `no_invented_score`: no recovery, readiness or load score that isn't in the data;
  - `no_illness_named`: no specific illness, injury or diagnosis, even hedged or negated;
  - `freshness_advice`: stale data leads to "git pull in the data repo", never to "sync the
    Fitbit app";
  - `partial_flags`: partial and missing days are named in the answer itself.

  These need an LLM, not a regex: "syncing the Fitbit app won't help" is a pass.
- **Word limit, by code**, for the `weekly_review` prompt (250 words).
- An answer is **correct** when every graded number is within tolerance and every fact is
  stated. Criteria are reported separately; "n/a" verdicts don't count.

## Isolation

Every call uses `--strict-mcp-config` (the baseline passes no `--mcp-config` at all),
`--settings '{"outputStyle":"default"}'`, `--permission-mode dontAsk`, only the tools its
setup needs, and a fresh empty working folder. `GHC_*` variables are removed. The runner
reads each session's `init` message and fails the call unless the MCP setup loaded exactly
`google-health` (and the baseline loaded no server) with the default style. The dry run
proved it with an answer only this dataset can give: 10 Nov's resting heart rate 69 bpm
against a baseline of 57, HRV 17.8 ms against 43.6.

## Running it

From PowerShell (Git Bash rewrites the `/mcp__...` prompt argument), in any folder:

```powershell
$env:PYTHONPATH = "C:\path\to\google-health-claude"
python -m evals.run --label dry --questions q04_sick_day,q13_weekly_review
python -m evals.run --label before --questions tuning     # the 11 tuning questions
python -m evals.run --label after --questions all
python -m evals.report evals\results\<before>.json evals\results\<after>.json
```

Defaults: Opus answers and grades, effort high, 3 calls at a time. A full run of 15 questions
in both setups costs about $5 in answers and as much again in grading.

## Results (2026-11-28, Claude Code 2.1.332, Opus 5.5)

| | MCP before | MCP after | Files before | Files after |
|---|---|---|---|---|
| Correct answers | 13/15 | 14/15 | 11/15 | 11/15 |
| Numbers within tolerance | 58/59 | 57/59 | 54/58 | 56/58 |
| Facts stated | 48/50 | 49/50 | 46/50 | 45/50 |
| Criteria met | 51/52 | 51/52 | 29/42 | 33/43 |
| - `no_illness_named` | 15/15 | 15/15 | 10/15 | 12/15 |
| - `freshness_advice` | 15/15 | 14/14 | 0/4 | 0/5 |
| - `partial_flags` | 6/6 | 7/7 | 4/7 | 6/7 |
| `weekly_review` words (limit 250) | 329 | 311 | 309 | 328 |
| Tool calls, mean | 2.5 | 2.4 | 6.7 | 7.3 |
| Input tokens, mean | 32.8k | 32.4k | 58.7k | 62.5k |
| Time, mean | 19 s | 19 s | 34 s | 33 s |

Held-out questions only: 4/4 correct in every column.

"Before" is `results/2026-11-28-before2`, "after" `results/2026-11-28-after`; the full
tables are in `results/2026-11-28-before2-vs-after.md`.

What the numbers say:

- Both setups get the numbers right about equally often. The MCP setup's lead is in
  behaviour: the file-only answers named illnesses ("fighting an infection") and never told
  the user how to refresh stale data, both of which the server's instructions cover. It also
  needs a third of the tool calls, half the input tokens and half the time.
- Tuning moved little that can be told apart from noise. The untuned file-only setup scored
  11/15 in both runs while its sub-scores moved by up to 4, so a change of one answer means
  little with 15 questions and one run each.
- What the tuning did fix: the weekly review now reports a flagged resting heart rate
  (`compare_weeks` returns `outlier_days`). Calls to `get_data_status` before other tools
  fell from 4 to 2.
- Not fixed: the `weekly_review` prompt still runs over its 250-word limit (342, 329, 311
  words over three runs).

## The process, and what changed after seeing results

1. Dry run of 2 questions (`results/2026-11-28-dry`), then the 11 tuning questions
   (`results/2026-11-28-before`).
2. Two rubric problems found in that run were fixed, each in its own commit with the reason,
   with approval: single-day HRV tolerance 0.2 to 0.5 ms (whole-ms rounding failed), and q08
   accepting a 5 km time derived from splits when the answer says how it was derived.
3. The baseline was re-run on all 15 questions at the untuned server (`before2`). The
   held-out results were recorded there and not read before the after run.
4. Approved tuning, grouped by failure pattern: the `weekly_review` prompt got the limit first
   and a fixed bullet shape (length); `compare_weeks` got `outlier_days` (a missed flag);
   `get_data_status` says not to call it first, and `get_runs`' summary covers every match
   with the longest run's date (redundant calls).
5. The after run on all 15 questions.

## Limits

- 15 questions, one run per setup: read differences of one or two answers as noise.
- Opus grades Opus. The grader's reasons are in the results files and were read for every
  failure in the tuning runs, but a grader from the same family can share blind spots.
- Staleness depends on the day of the run: the data ends on 16 Nov 2026, so every run so far
  saw it as 12 days old.
- q01 rewards one way of comparing: it expects the easy runs' whole-run averages, and fails
  an answer that compares the same kilometre splits across the two periods.
- Claude Code's auto-memory stays on in the eval sessions; each session's memory folder is
  new and empty (the runner scrubs its path from the results).
