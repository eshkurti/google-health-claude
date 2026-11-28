# 0003: Deduplication, days and weeks are computed in code, not in prompts

Date: 2026-11-26. Status: accepted.

## Context

Answering "how far did I run this week?" correctly needs several rules:

- The same workout appears from Fitbit and again through Health Connect, often with a
  different distance and without heart rate. A run can also be recorded twice.
- A day is a calendar day in Europe/Berlin, not UTC. A run after midnight falls on another
  UTC date, and the switch from summer time makes one day 25 hours long.
- Weeks run Monday to Sunday. The last days before a fetch are incomplete because the phone
  may sync late.
- A missing value is missing, not zero.

A model that is told these rules in its instructions has to apply them to raw rows in every
answer, and can apply them differently each time.

## Decision

The rules live in code, with tests:

- `derive/workouts.py`: only Fitbit records become workouts. Health Connect copies are
  counted (`n_hc_copies`) on the session they overlap, and same-type Fitbit records whose
  intervals overlap are merged into one.
- `derive/days.py`: local days (timezone from `GHC_TIMEZONE`, default Europe/Berlin),
  Monday-to-Sunday weeks with `is_complete`, the last 3 days flagged `is_partial`, and
  outlier flags in `quality.csv`.
- `query/insights.py`: the baselines, deltas and weekly changes that the MCP tools return.

The model's instructions only say how to read the results and how to behave (for example:
name the date an answer is about, never name an illness).

## Consequences

- The same question gets the same numbers. The golden test, `tests/test_insights.py` and the
  example answers in `docs/mcp-spec.md` (each checked by a test) pin them.
- In the evals after tuning, both setups stated every checked number within tolerance (59/59
  through the MCP server, 58/58 from the files). The file-only baseline reads the same
  derived tables, so deduplication and weeks were already done for it too. See [0006](0006-from-file-sync-to-mcp-tools.md) for where the setups
  differed.
- Changing a rule means a new release, checked with `scripts/compare_real.py` on real data
  before the data repo moves to it ([0005](0005-tag-pinned-consumer-repo.md)).
- A question the code did not anticipate still needs the tables themselves.
