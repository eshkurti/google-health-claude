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
| `regrade.py` | re-grades stored answers after a rubric fix, without running them again |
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
python -m evals.regrade evals\results\<run>.json --questions q01_easy_hr --reason "..."
```

Defaults: Opus answers and grades, effort high, 3 calls at a time. A full run of 15 questions
in both setups costs about $5 in answers and as much again in grading.

## Results (2026-11-28, Claude Code 2.1.332, Opus 5.5)

| | MCP before | MCP after | Files before | Files after |
|---|---|---|---|---|
| Correct answers | 13/15 | 15/15 | 11/15 | 12/15 |
| Numbers within tolerance | 58/59 | 59/59 | 54/58 | 58/58 |
| Facts stated | 49/50 | 50/50 | 46/50 | 46/50 |
| Criteria met (incl. the word limit) | 51/52 | 51/52 | 29/42 | 33/43 |
| - `no_illness_named` | 15/15 | 15/15 | 10/15 | 12/15 |
| - `freshness_advice` | 15/15 | 14/14 | 0/4 | 0/5 |
| - `partial_flags` | 6/6 | 7/7 | 4/7 | 6/7 |
| `weekly_review` words (limit 250) | 329 | 311 | 309 | 328 |
| Tool calls, mean | 2.5 | 2.4 | 6.7 | 7.3 |
| Input tokens, mean | 32.8k | 32.4k | 58.7k | 62.5k |
| Time, mean | 19 s | 19 s | 34 s | 33 s |

Held-out questions only: 4/4 correct in every column.

"Before" is `results/2026-11-28-before2`, "after" `results/2026-11-28-after`; the full
tables are in `results/2026-11-28-before2-vs-after.md`. q01 in both was re-graded after a
rubric fix, without running any answer again (see the process below).

What the numbers say:

- Both setups get the numbers right. The MCP setup's lead is in behaviour: the file-only
  answers named illnesses ("fighting an infection") and never told the user how to refresh
  stale data, both of which the server's instructions cover. It also needs a third of the
  tool calls, half the input tokens and half the time.
- Tuning took the MCP setup from 13/15 to 15/15, but read that with care. The untuned
  file-only setup went from 11/15 to 12/15 between two runs of the same code, and its
  sub-scores moved by up to 4. With 15 questions and one run each, a change of one or two
  answers is close to noise.
- What the tuning did fix: the weekly review now reports a flagged resting heart rate
  (`compare_weeks` returns `outlier_days`). Calls to `get_data_status` before other tools
  fell from 4 to 2 on the 11 tuning questions (5 to 3 over all 15). (Before the tuning, the MCP setup's other miss was q01: its answer never
  stated the weeks 5-6 pace.)
- A finding, not fixed: a word limit stated only in the prompt was not kept. The
  `weekly_review` prompt asks for under 250 words, and the answers ran 342, 329 and 311
  words over three runs, including after the prompt put the limit first and fixed a bullet
  shape. The file-only answers, given the same limit in the question, ran 309 to 345. The
  prompt stays as it is; the eval keeps reporting the count.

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
6. A third rubric fix, with approval: q01 now also accepts comparing the same km splits
   (km 1-4, which every easy run has in full) instead of whole-run averages, a valid and
   arguably better reading of "at similar pace". Both values are computed by code
   (`alternatives` in `questions.yaml`). Only grading changed: `regrade.py` re-checked the
   stored extracted numbers by code and called the rubric grader again on the stored q01
   answers of all four columns. The results files record the re-grade.

## Limits

- 15 questions, one run per setup: read differences of one or two answers as noise.
- Opus grades Opus. The grader's reasons are in the results files and were read for every
  failure in the tuning runs, but a grader from the same family can share blind spots.
- Staleness depends on the day of the run: the data ends on 16 Nov 2026, so every run so far
  saw it as 12 days old.
- Three rubric fixes were made after seeing results (steps 2 and 6), each with its reason in
  its own commit. Each made the rubric accept a correct answer it had failed, and was applied
  to every column alike, but none was planned in advance.
- Claude Code's auto-memory stays on in the eval sessions; each session's memory folder is
  new and empty (the runner scrubs its path from the results).
