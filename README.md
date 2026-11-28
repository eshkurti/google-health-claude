# google-health-claude

Pulls my own Google Health (Fitbit Air) data every day into a private git repo, so I can chat with Claude about training, sleep and recovery with real numbers behind the answers.

**Status:** runs every day against live data. First use case: training for my first marathon (Rome, 14 March 2027). Changes are listed in the [changelog](CHANGELOG.md).

## How it works

```mermaid
flowchart LR
    A[Fitbit Air] --> B[Google Health app]
    B --> C[Google Health API]
    C --> D["GitHub Actions<br/>daily fetch (this code)"]
    D --> E[(Private data repo)]
    E --> M["MCP server<br/>(local, read-only)"]
    M --> F[Claude]
```

| Repository | Visibility | Contains |
|---|---|---|
| `google-health-claude` (this repo) | public | the code and docs, no personal data |
| `google-health-claude-data` | private | the fetched data, the scheduled workflow and the secrets |

The private repo's workflow checks out this repo, runs `fetch` and `derive` on GitHub's servers every morning and commits the new files. No machine of mine has to be on. On my laptop, a `git pull` is all it takes before Claude can answer from the new data through the [MCP server](#ask-claude-through-mcp), and with auto-pull on the server does that pull itself.

## What gets stored

One JSON file per day and category, holding the raw API objects, plus one TCX file per recorded workout:

```
daily/YYYY-MM-DD.json        steps, distance, heart rate, resting HR, HRV, SpO2, heart-rate
                             zones, run VO2 max, weight (by weigh-in date), ...
sleep/YYYY-MM-DD.json        sleep sessions, keyed by the day you woke up
workouts/YYYY-MM-DD.json     exercise sessions
tcx/YYYY-MM-DD/<id>.tcx.gz   TCX export of a workout (track, heart rate), gzipped
_meta.json                   last fetch time and range, any data types the API refused,
                             days to retry, TCX counts (fetched/skipped/empty/failed)
```

Re-fetching is idempotent: data files are rewritten only when their content changes, and new results are merged into what is already stored, so nothing fetched before is ever erased. `_meta.json` records the time of every run, so it changes on each fetch. The daily job re-fetches the last three days because the phone may sync late. `backfill` skips days already stored, except days where a request failed for a temporary reason (timeout, rate limit, server error); those are listed in `_meta.json` and retried.

Weigh-ins are sparse, so every run lists the last 180 days of weight in one call and merges each weigh-in into its day by timestamp.

After the workouts are stored, a TCX file is downloaded (with `partialData=true`) for each Fitbit workout that was started on the band, and for auto-detected workouts other than walks. Health Connect copies and passive walks are skipped. A reply without trackpoints is not stored and is tried again on the next run; a stored file is downloaded again only if the workout's end time changed. The gzip header has a fixed timestamp, so the same reply gives the same bytes and no git diff as long as the Python and zlib build stay the same (other builds compress the same content into different bytes).

## Derived tables

`derive` turns the raw files into analysis-ready CSV tables, offline. It writes `workouts`, `run_splits`, `run_facts`, `personal_bests`, `daily`, `weight`, `sleep`, `sleep_stages`, `weekly` and `quality`, plus a `schema.md` describing every column. With `--sqlite` it also builds all tables in one SQLite file with foreign keys enforced, plus `exercise_points` (TCX points without coordinates). An empty `notes.csv` template is created once for hand-written notes and never overwritten.

- **Deduplicated workouts.** Only Fitbit records become rows. Health Connect copies are counted on the session they overlap, and same-type Fitbit records whose intervals overlap are merged into one.
- **No coordinates.** TCX positions are only checked for presence (`has_gps`). Latitude and longitude are never read into any output.
- **Time-based, not count-based.** Sampling is irregular (1–3 s steps in passive sessions, gaps in GPS runs), so heart rate is time-weighted and speeds and durations come from timestamps. GPS segments break at gaps, so speed, walking time and smoothed altitude never bridge one.
- **Honest blanks.** Numbers stored as strings and `"123s"` durations become numbers, and units go into column names. Times are in Europe/Berlin. A missing value stays empty and is never written as 0. The last three days are flagged as partial.
- **Weigh-ins in their own table.** `weight` lists every weigh-in, including the 180-day lookback, with same-day duplicates merged. Days and weeks that only have a weigh-in get no rows in `daily`, `quality` or `weekly`.
- **Byte-stable.** Unchanged input gives identical CSV files.

`query` reads those tables back as JSON, filtered by date, without touching the raw data: `daily`, `sleep` (with stages), `runs` (with splits and run facts), `weekly`, `pbs` and `freshness` (which days are still partial and, with `--meta`, when the last fetch ran). From Python, `google_health_claude.query.HealthData` gives the same answers as typed, frozen dataclasses.

## Architecture

```mermaid
flowchart LR
    API[Google Health API] --> F[fetch/]
    F --> R[("data folder<br/>raw JSON + TCX")]
    R --> L[derive/load.py]
    L --> B["derive/ workouts, days, points<br/>(no I/O)"]
    B --> O[derive/output.py]
    O --> D[("derived folder<br/>CSV + SQLite")]
    D --> Q["query/<br/>health, insights"]
    Q --> M["mcp_server/<br/>(stdio)"]
```

| Package | Job |
|---|---|
| `cli.py` | parses arguments and dispatches through a command table |
| `api/` | HTTP client (token refresh, retries, pagination), credentials, the one-time sign-in |
| `fetch/` | what to fetch, the filter-spelling fallback, TCX downloads; the only writer of the data folder |
| `derive/` | `load.py` reads the data folder, the table code is pure, `output.py` writes CSV and SQLite |
| `query/` | typed, date-filtered reads of the derived CSVs, and `insights.py`: the baselines, deltas and weekly changes the MCP tools report |
| `mcp_server/` | the local MCP server: tool schemas, descriptions, response shapes and error messages; the answers come from `query` |
| `demo/` | invented raw data in fetch's layout |
| `devtools/` | `probe`, `probe-tcx` and `probe-more`: live API exploration |
| `records.py`, `config.py` | pure record helpers and constants shared by every layer |

Dependencies point one way, and `tests/test_architecture.py` checks it from the source: `derive` never imports `api` or `fetch`, `query` imports nothing from the package but `derive/schema.py`, only `cli` imports `devtools`, `demo` and `mcp_server`, `mcp_server` imports only `query`, only `mcp_server/autopull.py` starts a process (`git`), and `records` and `config` import nothing from the package. Every module is checked with strict mypy, and `tests/test_cli_contract.py` pins every existing subcommand and option, because the data repo's daily workflow depends on them.

## Design notes

- **Plain files in git.** Easy for Claude (or any tool) to read, with full history for free.
- **Refresh token as a GitHub secret.** The browser sign-in (`auth`) runs once on a local machine. CI only ever refreshes access tokens.
- **Defensive API handling.** Retries with backoff on 429/5xx and network timeouts, a re-auth on 401, pagination, and per-data-type error isolation: one failing data type is reported but does not fail the run. A reply that does not have the expected shape is reported (key names only) instead of being stored as "no data".
- **Google's docs spell filter fields two ways** (snake_case and camelCase), so each query tries both and remembers which one the API accepts.
- **Read-only scopes only.** Google documents nine read-only scopes, and those are all that is requested.

## Try it without a Fitbit

`demo` writes invented data in exactly the layout `fetch` produces: six weeks of a beginner's marathon build (3-4 runs a week with a growing long run, weekly strength, passive walks, daily heart rate, HRV, SpO2, sleep and a few weigh-ins). The GPS track is an invented lake loop with a short climb. The same seed gives the same content on every platform, and the same bytes on the same Python and zlib build. No account, no token, no network:

```powershell
pip install -e .
python -m google_health_claude demo --out demo-data              # --seed N, --weeks 3-26
python -m google_health_claude derive --data-dir demo-data --out demo-derived --sqlite demo.sqlite
```

The demo deliberately includes every awkward case `derive` handles: Health Connect copies and a run recorded twice, a GPS gap, a run after midnight that falls on another UTC date, the switch from summer time, a day without data, a sick day with resting-HR and HRV outliers, partial last days, an empty TCX export, and numbers stored as strings.

## Run it yourself

You need your own Google Cloud project with the Google Health API enabled and an OAuth client of type *Desktop app*.

While the OAuth app's publishing status is *Testing*, Google expires its refresh tokens after 7 days, so the daily job would need a new `auth` every week. For an unattended daily job, move the app to *In production*. Check Google's current rules for whether the health scopes then require app verification.

```powershell
# from the repo root: installs the package plus google-auth-oauthlib for `auth`
pip install -e ".[auth]"

# 1. one-time sign-in in your browser; saves a refresh token outside the repo
python -m google_health_claude auth --client-secret path\to\client_secret.json

# 2. check which data types your device supports (prints one line per type)
python -m google_health_claude probe --client-secret path\to\client_secret.json

# optional: export a stored GPS run, strength session and passive walk as TCX and
# describe the files (structure only; raw replies go to the git-ignored samples\tcx)
python -m google_health_claude probe-tcx --client-secret path\to\client_secret.json --data-dir path\to\data

# optional: try heart-rate samples of the latest run, heart-rate zones, body metrics
# and every other readable data type (terminal output only, no values)
python -m google_health_claude probe-more --client-secret path\to\client_secret.json --data-dir path\to\data

# 3. fetch the last 3 days, or a longer history
python -m google_health_claude fetch --client-secret path\to\client_secret.json --data-dir path\to\data
python -m google_health_claude backfill --client-secret path\to\client_secret.json --data-dir path\to\data --since 2026-09-01

# 4. build the derived tables (no network; keep the output out of public repos)
python -m google_health_claude derive --data-dir path\to\data --out path\to\derived --sqlite path\to\health.sqlite

# 5. read them back as JSON (also sleep, runs, weekly, pbs, and freshness --meta path\to\data\_meta.json)
python -m google_health_claude query daily --derived path\to\derived --start 2026-11-01 --end 2026-11-07
```

In CI the credentials come from the environment variables `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GOOGLE_REFRESH_TOKEN`.

Run the tests with `pip install -e ".[dev]"` and `pytest`. A golden test pins the whole pipeline: `tests/golden/raw` is `demo --seed 1 --weeks 3`, and `tests/golden/expected` is what `derive` makes of it. Text files are compared byte for byte, TCX files by their decompressed content (the gzip bytes vary between Python builds), SQLite through queries. After an intended change, regenerate with `pytest tests/test_golden.py --update-golden` and commit the golden files on their own.

`scripts/compare_real.py --raw PATH --ref TAG [--ref2 TAG_OR_FOLDER]` runs `derive` from two code versions on the same data in temporary git worktrees. It prints only file names, row counts and how many lines differ, never a value, so it is safe on real data.

## Ask Claude through MCP

`python -m google_health_claude mcp` is a local, read-only [Model Context Protocol](https://modelcontextprotocol.io) server over the derived tables, for Claude Code and Claude Desktop. It runs on your machine over stdio, reads only the CSV files `derive` wrote (and `last_fetch_utc` from `_meta.json`), and never touches the network or writes a file unless you turn on auto-pull (below). It reads the files again on every call, so after a `git pull` in the data repo the next answer uses the new data without a restart.

Five tools, one per question rather than one per table. The server does the arithmetic (baselines, deltas, weekly changes), so the model does not:

| Tool | Answers |
|---|---|
| `get_data_status` | Is the data current? Which days are final, partial or missing? |
| `check_recovery` | Am I recovered today? Resting HR, HRV, SpO2, breathing rate, skin temperature and last night's sleep against my own 28-day baseline, plus 7-day load, the last run and my notes. Evidence, no score. |
| `compare_weeks` | This week against last week, or a whole training block. |
| `get_runs` | How my long runs develop, how Sunday's run went (with per-km splits), personal bests. |
| `get_trend` | How resting HR, HRV, sleep or any of 21 daily metrics moved over a range, by day or by week. |

Paces come as `"6:46"` plus whole seconds, missing values as `null` (never 0), and every answer states how current the data is. A `weekly_review` prompt and two resources (`health://schema`, `health://status`) are included. The full design, with an example answer of every tool pinned by a test, is in [docs/mcp-spec.md](docs/mcp-spec.md).

Install the optional dependencies (Windows, PowerShell):

```powershell
cd C:\path\to\google-health-claude
python -m pip install -e ".[mcp]"
python -c "import sys; print(sys.executable)"   # the full python.exe path for the configs below
```

**Claude Code.** Use user scope: the config holds machine-specific paths, so it belongs in neither repo's `.mcp.json`. `--transport stdio` sits between the last `--env` and the name, because `--env` would otherwise read the name as another `KEY=value` pair.

```powershell
claude mcp add --scope user `
  --env GHC_DERIVED_DIR=C:\path\to\google-health-claude-data\derived `
  --env GHC_META_PATH=C:\path\to\google-health-claude-data\data\_meta.json `
  --env GHC_AUTO_PULL=1 `
  --transport stdio google-health `
  -- C:\path\to\python.exe -m google_health_claude mcp
claude mcp list        # google-health should show as connected
```

**Claude Desktop.** Add the server to `%APPDATA%\Claude\claude_desktop_config.json`, then quit Claude Desktop from the system tray (not just its window) so it reloads the config:

```json
{
  "mcpServers": {
    "google-health": {
      "command": "C:\\path\\to\\python.exe",
      "args": ["-m", "google_health_claude", "mcp"],
      "env": {
        "GHC_DERIVED_DIR": "C:\\path\\to\\google-health-claude-data\\derived",
        "GHC_META_PATH": "C:\\path\\to\\google-health-claude-data\\data\\_meta.json",
        "GHC_AUTO_PULL": "1"
      }
    }
  }
}
```

Use the full path to `python.exe`: Claude Desktop does not activate virtual environments, and its `PATH` may differ from your shell's. Backslashes are doubled in JSON. The server logs to stderr only (Claude Desktop keeps it in `%APPDATA%\Claude\logs\mcp-server-google-health.log`) and never logs a data value. `--derived` and `--meta` work in place of the two environment variables.

**Auto-pull (opt-in).** With `GHC_AUTO_PULL=1` (or `--auto-pull`), a tool call first runs `git pull --ff-only` in the data repo's clone, at most once every 30 minutes (`GHC_PULL_INTERVAL_MIN` or `--pull-interval`), so answers use the daily job's data without a manual pull. It never pulls over uncommitted changes (such as `notes.csv` edits), never prompts for credentials, gives up after 10 seconds, and never fails a question: when it cannot pull, the answer comes from the local files with a caveat saying so, and `data_freshness` reports `last_pull_utc` and `pull_status`. Leave the variable out to keep pulling by hand. Details: [docs/mcp-spec.md](docs/mcp-spec.md) section 13.

**Microsoft Store install of Claude Desktop.** The app keeps its data outside `%APPDATA%`: the config is `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude_desktop_config.json` (`<id>` is the app package's suffix) and the logs are in `%LOCALAPPDATA%\Claude\Logs\`. Settings > Developer > Edit Config opens the file the app really reads. The app keeps its own preferences in that file and can rewrite it while it runs, so check that the `google-health` entry is still there before restarting (`Select-String -Path <config> -Pattern google-health`); if it is gone, quit the app from the tray, add it again, then start the app.

Try it on invented data first: point `GHC_DERIVED_DIR` at `tests\golden\expected` and `GHC_META_PATH` at `tests\golden\raw\_meta.json` in this repo, and ask "Was I recovered on 20 October?". Leave `GHC_AUTO_PULL` out for that: the golden folder is inside this repo, so auto-pull would pull this repo instead of the data repo.

### How well it answers

[`evals/`](evals/README.md) asks Claude (Opus 5.5 in Claude Code) 15 realistic questions about an invented 6-week dataset in two ways. One goes through this server. The other gets read access to the same derived CSVs and `schema.md` only, which is how the earlier claude.ai Project setup worked. Code checks the numbers against values computed from the CSVs. A separate grader checks the facts each answer must state and four behaviours: no invented recovery score, no named illness, stale data leads to `git pull` rather than "sync the app", and partial or missing days are said in the answer.

| After tuning (2026-11-28) | MCP server | Files only |
|---|---|---|
| Correct answers | 15/15 | 12/15 |
| Numbers within tolerance | 59/59 | 58/58 |
| Behaviour criteria met | 51/51 | 33/42 |
| Weekly review within its 250 words | no (311) | no (328) |
| Tool calls per question | 2.4 | 7.3 |
| Input tokens per question | 32k | 63k |
| Time per question | 19 s | 33 s |

Both get the numbers right. The server's lead is in behaviour: the file-only answers named illnesses and never said how to refresh stale data. The server's instructions cover both, and it gets there with a third of the tool calls. Tuning the tools after a first run took the server from 13/15 to 15/15, but with 15 questions and one run each, a change of one or two answers is close to run-to-run noise. One finding holds in every run: a word limit stated only in the prompt was not kept. The `weekly_review` prompt asks for under 250 words and got 311 to 342 over three runs. Method, isolation, the before/after table and the limits are in [evals/README.md](evals/README.md).

## Privacy

Personal use only. The MCP server runs locally and sends nothing anywhere itself (with auto-pull on, it only fetches from the data repo's own git remote); what Claude reads through it becomes part of that chat, like anything else you share with Claude. See the [privacy policy](https://eshkurti.github.io/google-health-claude/privacy).

## License

MIT
