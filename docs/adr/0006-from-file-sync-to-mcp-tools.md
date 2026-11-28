# 0006: From syncing files into a claude.ai Project to MCP tools that return computed answers

Date: 2026-11-28. Status: accepted.

## Context

The first setup synced `derive`'s CSV tables, `schema.md` and `_meta.json` from the data repo
into a claude.ai Project, with instructions that told the model how to read them. In use it
showed three limits:

- **Manual sync.** The Project's copy was only as new as the last time I synced it by hand.
- **The model did the arithmetic.** Baselines, week-on-week changes and comparisons were
  computed from raw rows in every answer, following rules written in the instructions.
- **Retrieval.** As the history grew, answers depended on which rows the model got to see,
  and became less reliable.

## Decision

Replace the file sync with a Model Context Protocol server whose tools return computed
answers. There are five tools, one per question rather than one per table:
`get_data_status`, `check_recovery`, `compare_weeks`, `get_runs` and `get_trend`. The
arithmetic is in `query/insights.py` ([0003](0003-rules-in-code-not-prompts.md)). The
server's instructions cover behaviour: state the date an answer is about, name partial days,
never name an illness, and suggest `git pull` when the data looks stale.

## Consequences

Better answers, measured. `evals/` asks 15 questions about an invented dataset, once through
the server and once with read access to the same CSV files and `schema.md` only, which
stands in for the Project (Claude Code with `Read`, `Glob` and `Grep`, not the claude.ai
Project itself). After tuning ([results](../../evals/results/2026-11-28-after.md)):

| | MCP server | Files only |
|---|---|---|
| Correct answers | 15/15 | 12/15 |
| Numbers within tolerance | 59/59 | 58/58 |
| Behaviour criteria met (without the word limit) | 51/51 | 33/42 |
| Tool calls per question | 2.4 | 7.3 |
| Input tokens per question | 32.4k | 62.5k |

Both get the numbers right. The difference is behaviour: the file-only answers named
illnesses in 3 of 15 answers and never told the user how to refresh stale data (0 of 5).
With 15 questions and one run each, a difference of one or two answers is close to noise;
the method and limits are in [evals/README.md](../../evals/README.md).

Also:

- Freshness is the data repo's: the server reads the files again on every call, and opt-in
  auto-pull runs `git pull --ff-only` before a tool reads them.
- The server runs locally over stdio today ([0007](0007-local-stdio-mcp-before-hosting.md))
  and is built so it can be hosted: `build_server` takes its data source and the transport is
  chosen only in the entry point; it keeps no data between calls; every tool is read-only and
  none takes a file path; error messages contain no file paths and no cell values.
- A question the five tools do not cover needs a new tool, or the CSV files.
