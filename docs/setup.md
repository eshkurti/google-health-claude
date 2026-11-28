# Running it on your own data

The [README](../README.md) shows the pipeline on invented data. This page covers your own
Fitbit account, the files the pipeline writes, and connecting Claude.

## Google Cloud and sign-in

You need your own Google Cloud project with the Google Health API enabled and an OAuth
client of type *Desktop app*.

While the OAuth app's publishing status is *Testing*, Google expires its refresh tokens after
7 days, so a scheduled job would need a new `auth` every week. For an unattended job, move
the app to *In production*. Check Google's current rules for whether the health scopes then
require app verification.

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

`auth` saves the refresh token in `~/.config/google-health-claude/token.json` unless you
pass `--token-file`. In CI the credentials come from the environment variables
`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GOOGLE_REFRESH_TOKEN` instead.

## The scheduled job

My data repo's workflow (`.github/workflows/fetch.yml` there) runs at 04:17 and 12:43 UTC.
It checks out a pinned tag of this repo ([ADR 0005](adr/0005-tag-pinned-consumer-repo.md)),
installs `requirements.txt`, runs `fetch --data-dir data --days 3` with the three secrets
above, then `derive --data-dir data --out derived`, and commits `data/` and `derived/` when
anything changed. A manual run takes `days` and `core_ref` as inputs.

## What gets stored

One JSON file per day and category, holding the raw API objects, plus one TCX file per
recorded workout:

```
daily/YYYY-MM-DD.json        steps, distance, heart rate, resting HR, HRV, SpO2, heart-rate
                             zones, run VO2 max, weight (by weigh-in date), ...
sleep/YYYY-MM-DD.json        sleep sessions, keyed by the day you woke up
workouts/YYYY-MM-DD.json     exercise sessions
tcx/YYYY-MM-DD/<id>.tcx.gz   TCX export of a workout (track, heart rate), gzipped
_meta.json                   last fetch time and range, any data types the API refused,
                             days to retry, TCX counts (fetched/skipped/empty/failed)
```

Re-fetching is idempotent: data files are rewritten only when their content changes, and new
results are merged into what is already stored, so nothing fetched before is ever erased.
`_meta.json` records the time of every run, so it changes on each fetch. The job re-fetches
the last three days because the phone may sync late. `backfill` skips days already stored,
except days where a request failed for a temporary reason (timeout, rate limit, server
error); those are listed in `_meta.json` and retried.

Weigh-ins are sparse, so every run lists the last 180 days of weight in one call and merges
each weigh-in into its day by timestamp.

After the workouts are stored, a TCX file is downloaded (with `partialData=true`) for each
Fitbit workout that was started on the band, and for auto-detected workouts other than
walks. Health Connect copies and passive walks are skipped. A reply without trackpoints is
not stored and is tried again on the next run; a stored file is downloaded again only if the
workout's end time changed. The gzip header has a fixed timestamp, so the same reply gives
the same bytes as long as the Python and zlib build stay the same.

API handling: retries with backoff on 429/5xx and network timeouts, a token refresh on 401,
pagination, and per-data-type error isolation, so one failing data type is reported but does
not fail the run. A reply without the expected shape is reported (key names only) instead of
being stored as "no data". Google's docs spell filter fields two ways (snake_case and
camelCase), so each query tries both and remembers which one the API accepts.

## Derived tables

`derive` writes `workouts`, `run_splits`, `run_facts`, `personal_bests`, `daily`, `weight`,
`sleep`, `sleep_stages`, `weekly` and `quality` as CSV, plus a `schema.md` describing every
column. With `--sqlite` it also builds all tables in one SQLite file with foreign keys
enforced, plus `exercise_points` (TCX points without coordinates). An empty `notes.csv`
template is created once for hand-written notes and never overwritten.

- **Deduplicated workouts.** Only Fitbit records become rows. Health Connect copies are
  counted on the session they overlap, and same-type Fitbit records whose intervals overlap
  are merged into one.
- **No coordinates.** TCX positions are only checked for presence (`has_gps`).
- **Time-based, not count-based.** Sampling is irregular (1-3 s steps in passive sessions,
  gaps in GPS runs), so heart rate is time-weighted and speeds and durations come from
  timestamps. GPS segments break at gaps, so speed, walking time and smoothed altitude never
  bridge one.
- **Honest blanks.** Numbers stored as strings and `"123s"` durations become numbers, and
  units go into column names. Times are in Europe/Berlin. A missing value stays empty and is
  never written as 0. The last three days are flagged as partial.
- **Weigh-ins in their own table.** `weight` lists every weigh-in, with same-day duplicates
  merged. Days and weeks that only have a weigh-in get no rows in `daily`, `quality` or
  `weekly`.
- **Byte-stable.** Unchanged input gives identical CSV files.

## Connecting Claude

Install the optional dependencies (Windows, PowerShell):

```powershell
cd C:\path\to\google-health-claude
python -m pip install -e ".[mcp]"
python -c "import sys; print(sys.executable)"   # the full python.exe path for the configs below
```

**Claude Code.** Use user scope: the config holds machine-specific paths, so it belongs in
neither repo's `.mcp.json`. `--transport stdio` sits between the last `--env` and the name,
because `--env` would otherwise read the name as another `KEY=value` pair.

```powershell
claude mcp add --scope user `
  --env GHC_DERIVED_DIR=C:\path\to\google-health-claude-data\derived `
  --env GHC_META_PATH=C:\path\to\google-health-claude-data\data\_meta.json `
  --env GHC_AUTO_PULL=1 `
  --transport stdio google-health `
  -- C:\path\to\python.exe -m google_health_claude mcp
claude mcp list        # google-health should show as connected
```

**Claude Desktop.** Add the server to `%APPDATA%\Claude\claude_desktop_config.json`, then
quit Claude Desktop from the system tray (not just its window) so it reloads the config:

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

Use the full path to `python.exe`: Claude Desktop does not activate virtual environments, and
its `PATH` may differ from your shell's. Backslashes are doubled in JSON. The server logs to
stderr only (Claude Desktop keeps it in `%APPDATA%\Claude\logs\mcp-server-google-health.log`)
and never logs a data value. `--derived` and `--meta` work in place of the two environment
variables.

**Auto-pull (opt-in).** With `GHC_AUTO_PULL=1` (or `--auto-pull`), a tool call first runs
`git pull --ff-only` in the data repo's clone, at most once every 30 minutes
(`GHC_PULL_INTERVAL_MIN` or `--pull-interval`). It never pulls over uncommitted changes (such
as `notes.csv` edits), never prompts for credentials, gives up after 10 seconds, and never
fails a question: when it cannot pull, the answer comes from the local files with a caveat
saying so, and `data_freshness` reports `last_pull_utc` and `pull_status`. Leave the variable
out to pull by hand. Details: [mcp-spec.md](mcp-spec.md) section 13.

**Microsoft Store install of Claude Desktop.** The app keeps its data outside `%APPDATA%`:
the config is `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude_desktop_config.json` (`<id>` is
the app package's suffix) and the logs are in `%LOCALAPPDATA%\Claude\Logs\`. Settings >
Developer > Edit Config opens the file the app really reads. The app keeps its own
preferences in that file and can rewrite it while it runs, so check that the `google-health`
entry is still there before restarting (`Select-String -Path <config> -Pattern
google-health`); if it is gone, quit the app from the tray, add it again, then start the app.

To try a client on invented data, point `GHC_DERIVED_DIR` at `tests\golden\expected` and
`GHC_META_PATH` at `tests\golden\raw\_meta.json` in this repo, and ask "Was I recovered on 20
October?". Leave `GHC_AUTO_PULL` out for that: the golden folder is inside this repo, so
auto-pull would pull this repo instead of the data repo.
