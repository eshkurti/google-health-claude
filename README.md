# google-health-claude

Fetches my own Fitbit data from the Google Health API into a private git repo twice a day, turns it into tested tables, and lets Claude answer questions about it through a local, read-only MCP server.

[![CI](https://github.com/eshkurti/google-health-claude/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/eshkurti/google-health-claude/actions/workflows/ci.yml)
[![Branch coverage floor 91%, enforced in CI](https://img.shields.io/badge/branch%20coverage-%E2%89%A591%25%20enforced-brightgreen)](pyproject.toml)
[![Python 3.10 to 3.15](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue)](.github/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**Highlights**

- An end-to-end pipeline from a wearable to an LLM: scheduled ingestion with retries, then deduplication and time-series cleaning (time-weighted heart rate, GPS gaps, timezone and DST handling) into [derived tables](docs/setup.md#derived-tables).
- A read-only MCP server whose tools return computed answers, measured with an [eval](#how-well-it-answers): 15/15 correct vs 12/15 with file access only.
- 450+ tests, including byte-for-byte golden tests, plus strict mypy and CI on Python 3.10 to 3.15 and Windows ([testing](#testing-and-quality)).
- [Privacy by design](#privacy-by-design): two repos, read-only scopes, no coordinates in any output, and real-data checks that print no values.

In use on my own data since November 2026, while I train for my first marathon (Rome, 14 March 2027). Changes are in the [changelog](CHANGELOG.md).

## How it fits together

```mermaid
flowchart LR
    W[Fitbit Air] --> API[Google Health API]
    API --> F
    subgraph GA["GitHub Actions in the private data repo, 04:17 and 12:43 UTC"]
        F[fetch] --> R[("raw JSON + TCX")]
        R --> D[derive]
        D --> T[("derived tables<br/>CSV + schema.md")]
    end
    T -->|git pull| Q[query layer]
    Q --> M["MCP server<br/>local, stdio, read-only"]
    Q --> C["CLI<br/>query ... as JSON"]
    M --> CL[Claude Code / Claude Desktop]
```

The private repo's workflow checks out a pinned tag of this repo, fetches the last three days, rebuilds the derived tables and commits whatever changed. No machine of mine has to be on. The derived tables are the interface: the query layer, the CLI and the MCP server read only them, never the raw files. Being plain CSV with a `schema.md`, they also work with any tool that reads files.

| Repository | Visibility | Contains |
|---|---|---|
| `google-health-claude` (this repo) | public | the code, tests, docs and invented demo data |
| `google-health-claude-data` | private | the fetched raw data, the derived tables, the scheduled workflow and its secrets |

## Quickstart on demo data

`demo` writes invented data in exactly the layout `fetch` produces: six weeks of a beginner's marathon build from Monday 5 October 2026, with every awkward case `derive` handles (Health Connect copies, a run recorded twice, a GPS gap, a run after midnight, the switch from summer time, a day without data, a sick day, partial last days). No account, no token, no network beyond installing the package.

Windows (PowerShell):

```powershell
git clone https://github.com/eshkurti/google-health-claude.git
cd google-health-claude
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[mcp]"
python -m google_health_claude demo --out demo-data
python -m google_health_claude derive --data-dir demo-data --out demo-derived
python -m google_health_claude query weekly --derived demo-derived --start 2026-11-09
python -m google_health_claude query freshness --derived demo-derived --meta demo-data\_meta.json
```

macOS and Linux:

```bash
git clone https://github.com/eshkurti/google-health-claude.git
cd google-health-claude
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[mcp]"
python -m google_health_claude demo --out demo-data
python -m google_health_claude derive --data-dir demo-data --out demo-derived
python -m google_health_claude query weekly --derived demo-derived --start 2026-11-09
python -m google_health_claude query freshness --derived demo-derived --meta demo-data/_meta.json
```

To ask Claude about the demo data, register the server with [Claude Code](https://docs.claude.com/en/docs/claude-code) from the same folder, then start it there:

```powershell
# Windows (PowerShell)
claude mcp add google-health-demo -- "$((Get-Command python).Source)" -m google_health_claude mcp --derived "$PWD\demo-derived" --meta "$PWD\demo-data\_meta.json"
```

```bash
# macOS and Linux
claude mcp add google-health-demo -- "$(command -v python)" -m google_health_claude mcp --derived "$PWD/demo-derived" --meta "$PWD/demo-data/_meta.json"
```

Then `claude "How did my long runs develop, and was I recovered after the last one?"`. `claude mcp remove google-health-demo` removes it again. The demo data ends on 16 November 2026, and every tool answer includes when the data was last fetched.

Your own data needs a Google Cloud project and a one-time browser sign-in: see [docs/setup.md](docs/setup.md), which also covers Claude Desktop and auto-pull.

## Sample output

From the golden test data (`demo --seed 1 --weeks 3`, derived), which the tests pin. A week with a flagged HRV day and a day without data:

<!-- output: query weekly --derived tests/golden/expected --start 2026-10-19 --end 2026-10-25 -->
```json
[
  {
    "week_start": "2026-10-19",
    "week_end": "2026-10-25",
    "runs": 2,
    "run_km": 17.01,
    "long_run_km": 13.124,
    "run_duration_min": 118.633,
    "run_avg_hr_bpm": 141.448,
    "run_hard_share": 0.073,
    "azm_points": 140.0,
    "sleep_h_avg": 7.586,
    "resting_hr_avg_bpm": 57.833,
    "hrv_avg_ms": 41.467,
    "hrv_avg_ex_outliers_ms": 45.52,
    "weight_kg_avg": 78.524,
    "days_with_data": 6,
    "is_complete": false
  }
]
```

The MCP tool `check_recovery` for the flagged day, shortened (the full answer is in [docs/mcp-spec.md](docs/mcp-spec.md#52-check_recovery)):

<!-- excerpt: check_recovery {"date": "2026-10-20"} -->
```json
{
  "date": "2026-10-20",
  "signals": {
    "resting_hr_bpm": {"value": 70, "baseline_median_28d": 57, "delta": 13, "baseline_days": 15, "outlier": true},
    "hrv_ms": {"value": 21.2, "baseline_median_28d": 41.8, "delta": -20.6, "baseline_days": 15, "outlier": true},
    ...
  },
  "load": {
    "run_km_7d": 21.823,
    "run_km_7d_avg_prev_28d": 19.6,
    ...
    "last_run": {"workout_id": "run-20261018", "date": "2026-10-18", "distance_km": 10.972, "days_before": 2}
  },
  ...
  "caveats": [
    "Baselines use 15 days of history (2026-10-05 to 2026-10-19), not 28.",
    "The 28 days before the load window have data on 9 days only."
  ]
}
```

The server computes the baselines and deltas, and says what they rest on. It gives evidence, not a recovery score: the data has none, and the tools do not invent one.

## Privacy by design

- **Two repos.** This one holds code and invented data only. The fetched data lives in a private repo, because raw record names contain the Google user ID and raw TCX files hold the GPS track.
- **Read-only scopes.** `auth` requests exactly the nine read-only scopes Google documents for the Google Health API ([config.py](src/google_health_claude/config.py)) and no write scope.
- **No coordinates in any output.** `derive` only checks whether a trackpoint has a position; latitude and longitude are never read, and a test checks that invented coordinates appear in no derived file ([ADR 0004](docs/adr/0004-no-coordinates-in-derived-output.md)).
- **Secrets stay out of git.** The browser sign-in runs once, locally, and saves the refresh token outside the repo. In CI the token is a GitHub Actions secret, and the job only ever refreshes access tokens. `client_secret*.json`, `token.json`, `.env` and probe samples are git-ignored.
- **Logs without values.** `fetch` reports a malformed reply by its key names only, and neither it nor `probe-tcx` prints coordinates or full record names. The MCP server logs to stderr only and never logs a data value, and its error messages name no file path and no cell value. `scripts/compare_real.py` compares two versions on real data and prints only file names, row counts and how many lines differ.
- **Local by default.** The MCP server reads local files and opens no network port. With auto-pull on, it runs `git pull --ff-only` against the data repo's own remote and nothing else. What Claude reads through it becomes part of that chat, like anything else shared with Claude.
- **Tests without real data.** Every fixture, the golden data and the eval dataset are invented, and `tests/conftest.py` makes any network connection fail.

The [privacy policy](https://eshkurti.github.io/google-health-claude/privacy) is the one Google's OAuth verification points to.

## The MCP server

`python -m google_health_claude mcp` serves five tools, one per question rather than one per table. The server does the arithmetic (baselines, deltas, weekly changes) so the model does not have to:

| Tool | Answers |
|---|---|
| `get_data_status` | Is the data current? Which days are final, partial or missing? |
| `check_recovery` | Am I recovered today? Resting HR, HRV, SpO2, breathing rate, skin temperature and last night's sleep against my own 28-day baseline, plus 7-day load, the last run and my notes. |
| `compare_weeks` | This week against last week, or a whole training block, with the flagged days. |
| `get_runs` | How my long runs develop, how Sunday's run went (with per-km splits), personal bests. |
| `get_trend` | How resting HR, HRV, sleep or any of 21 daily metrics moved over a range, by day or by week. |

Paces come as `"6:46"` plus whole seconds, missing values as `null` (never 0), and every answer states how current the data is. It also offers a `weekly_review` prompt and two resources (`health://schema`, `health://status`). It reads the files again on every call, so after a `git pull` the next answer uses the new data. The design, with an example answer of every tool checked by a test, is in [docs/mcp-spec.md](docs/mcp-spec.md).

### How well it answers

[`evals/`](evals/README.md) asks Claude (Opus 5.5 in Claude Code) 15 realistic questions about an invented 6-week dataset in two ways: through this server, and with read access to the same derived CSV files and `schema.md` only, which stands in for the earlier setup that synced those files into a claude.ai Project. Code checks the numbers against values computed from the CSV files. A separate grader checks the facts each answer must state and four behaviours: no invented recovery score, no named illness, stale data leads to `git pull` rather than "sync the app", and partial or missing days are named.

| After tuning ([2026-11-28](evals/results/2026-11-28-after.md)) | MCP server | Files only |
|---|---|---|
| Correct answers | 15/15 | 12/15 |
| Numbers within tolerance | 59/59 | 58/58 |
| Facts stated | 50/50 | 46/50 |
| Behaviour criteria met | 51/51 | 33/42 |
| - no named illness | 15/15 | 12/15 |
| - `git pull` for stale data | 14/14 | 0/5 |
| Weekly review within its 250 words | no (311) | no (328) |
| Tool calls per question | 2.4 | 7.3 |
| Input tokens per question | 32.4k | 62.5k |
| Time per question | 19 s | 33 s |

Both get the numbers right. The server's lead is in behaviour, which its instructions cover, and it gets there with a third of the tool calls. Tuning the tools after a first run took the server from 13/15 to 15/15, but with 15 questions and one run each, a change of one or two answers is close to run-to-run noise. One finding holds in every run: a word limit stated only in the prompt was not kept (311 to 342 words against 250 over three runs). Method, isolation, the before/after table and the limits are in [evals/README.md](evals/README.md).

## Testing and quality

- **Golden tests.** `tests/golden/raw` is `demo --seed 1 --weeks 3`, and `tests/golden/expected` is what `derive` makes of it. Text files are compared byte for byte, TCX files by their decompressed content, SQLite through queries. They change only with `pytest tests/test_golden.py --update-golden`, in a commit of their own.
- **Pinned examples.** Every tool's example answer in `docs/mcp-spec.md`, and the sample output above, is checked by a test against the golden data.
- **The server end to end.** Tests run the MCP server in memory and as a real subprocess over stdio with an MCP client.
- **Contracts.** `tests/test_cli_contract.py` pins every subcommand and option and the data repo's command lines. `tests/test_architecture.py` checks the import rules between layers from the source: `derive` never imports `api` or `fetch`, `query` imports only `derive/schema.py`, `mcp_server` imports only `query`, and only `mcp_server/autopull.py` starts a process.
- **CI** on every push: `ruff check`, `ruff format --check`, strict `mypy` for every module (no relaxed overrides), and `pytest` on Python 3.10 to 3.15 on Ubuntu plus 3.15 on Windows, with a 91% branch-coverage floor.
- **Real data, without showing it.** Before the data repo moves to a new tag, `scripts/compare_real.py --raw PATH --ref TAG` runs both versions' `derive` on the real data in temporary worktrees and reports only whether the output is identical.

```bash
pip install -e ".[dev]"
ruff check && ruff format --check && mypy && python -m pytest --cov
```

## Design decisions

Each is a short record in [docs/adr/](docs/adr/README.md):

1. [Store raw API objects; derive tables from them offline](docs/adr/0001-raw-and-derived-data.md)
2. [Plain files in a private git repo as the only storage](docs/adr/0002-plain-files-in-git.md)
3. [Deduplication, days and weeks are computed in code, not in prompts](docs/adr/0003-rules-in-code-not-prompts.md)
4. [No coordinates in any derived output](docs/adr/0004-no-coordinates-in-derived-output.md)
5. [The data repo runs a pinned tag of this code](docs/adr/0005-tag-pinned-consumer-repo.md)
6. [From syncing files into a claude.ai Project to MCP tools that return computed answers](docs/adr/0006-from-file-sync-to-mcp-tools.md)
7. [A local stdio MCP server before a hosted one](docs/adr/0007-local-stdio-mcp-before-hosting.md)

## Roadmap

- **Next: a hosted MCP server**, so the same tools work from claude.ai and a phone: an HTTP entry point with authentication around the existing server, with the data updated without a local clone. The server already takes its data source and transport from the entry point ([ADR 0007](docs/adr/0007-local-stdio-mcp-before-hosting.md)).
- Repeated eval runs, to measure run-to-run noise instead of estimating it.
- Under consideration: runs recorded on other devices, for comparison.

## License

[MIT](LICENSE)
