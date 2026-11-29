# MCP server: specification

Status: implemented 2026-11-28 (approved the same day) and released in 1.0.0. The examples
are pinned to the code by `tests/test_mcp_server.py`. Opt-in auto-pull (section 13) added
2026-11-28, also in 1.0.0.
Built against: MCP spec revision 2026-07-28, Python SDK `mcp` 2.3.0 (2 Oct 2026).

## 1. Purpose

A local, read-only [Model Context Protocol](https://modelcontextprotocol.io) server that lets
Claude Desktop and Claude Code answer questions about my training, sleep and recovery from the
tables `derive` writes. It runs on my machine over stdio, reads nothing but the derived CSV
files (through the `query` layer), and never touches the network, except for the opt-in
`git pull` of section 13.

The tools map to the questions I actually ask, not to tables:

| Question | Tool |
|---|---|
| "Is the data current? What does 'today' mean right now?" | `get_data_status` |
| "Am I recovered today?" | `check_recovery` |
| "This week vs last week", "how did my block go" | `compare_weeks` |
| "How are my long runs developing?", "how did Sunday's run go?" | `get_runs` |
| "How has my resting HR / HRV / sleep moved since September?" | `get_trend` |

### Out of scope (v1)

- Hosting: HTTP transport, authentication, multiple users. The design must not block it (see
  section 9), but nothing is built for it.
- Any write: no tool changes a file, and notes are read, never written. The one exception
  is opt-in auto-pull (section 13), which fast-forwards the data repo's clone to its remote
  and never touches uncommitted changes.
- Running `fetch`, `backfill` or `derive`, and reading raw API files.
- Per-second heart rate (`exercise_points`, SQLite only) and GPS tracks. Per-km heart rate is
  available through splits.
- A readiness or recovery score, and medical advice. The server returns evidence; the model
  interprets it.
- An MCPB bundle (section 8.4), sampling and elicitation.
- Other data sources (Strava, Amazfit).

## 2. Decisions

Agreed in the design interview on 2026-11-28.

| Topic | Decision | Why |
|---|---|---|
| Tool set | 5 tools, one per real question | The server does the arithmetic (baselines, deltas), so the model does not; fewer tokens and fewer maths errors. |
| Recovery | Evidence only, no verdict | The Google Health API has no readiness score; inventing weights would be easy to over-trust. |
| Recovery load | Run kilometres first, runs and Active Zone Minutes points beside them, each against a typical 7 days of the 4 weeks before | Run km is the measure I train by; AZM is a second signal that also counts other sessions. |
| Where the logic lives | A new pure module in the query layer (`query/insights.py`) | Tested on golden data on every Python version; the MCP package stays a thin adapter (schemas, descriptions, errors). |
| Keeping data current | The data repo's daily workflow runs `derive` and commits the CSVs | Locally a `git pull` is the only step; the server never derives. |
| Notes | Read `notes.csv` and attach notes by date to runs and recovery | Effort and pain notes matter for "am I recovered" and "how did that run feel". |
| Pace | `"6:46"` text plus whole seconds | Models misread decimal minutes (6.772) as "6:77". |
| Default "today" | The latest day in the data | Deterministic, testable, and the same when hosted; every response states the date it is about. |
| MCPB | No; documented config instead | Single user, personal data path, and MCPB's Python support is still settling. |
| Detail switch | Only `include_splits` on `get_runs` | Splits are the one large, often unneeded block; everything else is compact already. |
| Auto-pull (added later the same day) | Opt-in: before a tool reads the files, `git pull --ff-only` the data repo's clone, at most once per interval (default 30 minutes), never over uncommitted changes, never raising | Answers use the scheduled job's data without a manual `git pull`. It lives in the adapter (`mcp_server/autopull.py`), so `query` stays pure; it is off by default so the server still never touches the network unless asked. |

## 3. Architecture

```
Claude Desktop / Claude Code
        │  stdio (JSON-RPC)
        ▼
google_health_claude/mcp_server/      thin adapter: tool schemas, descriptions,
   server.py   build_server(data)     response shaping, error messages
   responses.py TypedDicts, pace text
   autopull.py  opt-in git pull       (section 13; the only module that starts a process)
        │  imports only
        ▼
google_health_claude/query/           pure, no mcp dependency
   health.py   HealthData (+ notes(), quality())
   insights.py data_status, recovery, compare_weeks, runs, trend
        │  reads
        ▼
<data repo>/derived/*.csv             written by the daily GitHub Actions workflow
<data repo>/data/_meta.json           last_fetch_utc only
```

- Package name `mcp_server`, not `mcp`, so it is never confused with the SDK package.
- Import rules (checked in `tests/test_architecture.py`): `mcp_server` imports only `query`;
  only `cli` imports `mcp_server`; `query` still imports only `derive.schema`. The schema text
  for the resource comes through a `query` re-export of `derive.schema.schema_markdown`.
- `HealthData` re-reads the CSV files on every call (no cache), so after a `git pull` the next
  answer uses the new data without restarting the server.
- `build_server(data: HealthData) -> MCPServer` builds the server; the transport is chosen only
  in the entry point (`server.run("stdio")`). Tests pass a `HealthData` over the golden data.
- Dependencies: a new extra `mcp = ["mcp>=2.3,<3"]`, also added to `dev`. The core install stays
  `requests` + `tzdata`. On 2026-11-28 `mcp` 2.3.0 declared `Requires-Python >=3.10`, and
  pydantic-core, cryptography and pywin32 had wheels for 3.10 to 3.15 (Linux and Windows), so
  the CI matrix does not change.

### Query-layer additions

Each one comes with its own tests in `tests/test_query.py` or a new `tests/test_insights.py`.

1. `models.Note` (date, rpe_1_10, feeling, pain, shoes, other; all text, as in the schema) and
   `HealthData.notes(start, end)`. A missing `notes.csv` returns `[]`. Notes without a date are
   skipped.
2. `HealthData.quality(start, end)` returns `DayQuality` rows (outlier flags, missing metrics).
3. `query/insights.py`, pure functions over a `HealthData`, each returning a frozen dataclass:
   - `data_status(h)`: freshness, plus missing days (calendar days between the first and last
     day with no row), days missing metrics, and counts.
   - `recovery(h, day | None)`: signals against the median of the 28 days before (at least
     14 values, else no baseline; the same window as `quality.csv`), main sleep against main
     sleeps, 7-day load (run km, runs, AZM points) against the 28 days before, last run,
     notes.
   - `compare_weeks(h, week_of | None, weeks)`: weekly rows and the change from each week to
     the one before, plus the partial, missing and HRV-outlier days inside those weeks.
   - `runs(h, start, end, min_distance_km, include_auto_detected, limit)`: the selection,
     truncation and summary rules of `get_runs`.
   - `trend(h, metrics, start, end, group_by)`: series, weekly means and stats.
4. `query.schema_markdown`: a re-export, so `mcp_server` needs nothing from `derive`.

Pace text and seconds are presentation and belong in `mcp_server/responses.py`.

## 4. Conventions for every tool

- Read-only. Every tool is registered with
  `ToolAnnotations(read_only_hint=True, open_world_hint=False)`.
- Dates are local calendar dates (Europe/Berlin, the timezone of the data) as `YYYY-MM-DD`.
  Date parameters are strings with the JSON Schema pattern `^\d{4}-\d{2}-\d{2}$`; ranges are
  inclusive at both ends; an omitted end means "to the first or last day in the data".
- Units are in field names (`_km`, `_bpm`, `_ms`, `_min`, `_h`, `_pct`, `_s`). Ratios from the
  CSVs (`hard_share`, 0..1) are returned as percentages (`hard_share_pct`).
- Every pace appears twice: `<x>_pace_per_km` as `"m:ss"` for reading, and
  `<x>_pace_s_per_km` as whole seconds for arithmetic. Decimal-minute paces are never returned.
- Missing is `null`, never `0`. A day without any data is listed in `missing_days`, never shown
  as a row of zeros. A summary over a range with no data is `null`, not `0`.
- Partial days (the last 3 days before the last fetch; their values can still change) carry
  `is_partial: true` and are named in `caveats`.
- Every response except `get_data_status` ends with the same `data_freshness` block and a
  `caveats` list of plain sentences (empty when nothing needs saying):

  ```json
  "data_freshness": {
    "last_day": "2026-10-26",
    "complete_through": "2026-10-23",
    "last_fetch_utc": "2026-10-26T04:10:00Z",
    "last_pull_utc": null,
    "pull_status": "disabled"
  }
  ```

  `last_pull_utc` and `pull_status` report auto-pull (section 13); `get_data_status` has the
  same two fields at its top level.
- Size: responses stay well below Claude Code's output limit (25,000 tokens by default
  according to its docs). `get_runs` returns at most 50 runs, or 10 with splits; `get_trend`
  returns at most 120 day rows.
- Output: each tool's return type is a TypedDict, so the SDK publishes an `outputSchema` and
  returns `structuredContent` together with the same JSON as text (indented by 2; confirmed
  with `mcp` 2.3.0). The SDK also checks every answer against that schema. The TypedDicts
  come from `typing_extensions`, because pydantic refuses `typing.TypedDict` before Python
  3.12.
- Server `instructions` (sent at initialize):

  > Read-only access to one person's Fitbit data (runs, sleep, recovery), derived daily from
  > the Google Health API. Dates are local (Europe/Berlin), YYYY-MM-DD. null means missing,
  > never zero. The last 3 days before the last fetch are partial and can still change; say so
  > when an answer depends on them, and state the date your answer is about. Active Zone
  > Minutes count double in the vigorous and peak zones; they are points, not clock minutes.
  > New data arrives through a scheduled job; if it looks stale, tell the user to run git pull in
  > the data repo, not to sync the Fitbit app. Do not name possible illnesses or diagnoses. Say
  > which signals differ from the user's baseline and from what training load explains,
  > suggest the user note how they feel, and suggest seeing a doctor if they feel unwell. The
  > schema of every field is in the resource health://schema.

The examples below come from `tests/golden` (invented data, seed 1, 3 weeks from Monday
2026-10-05, last fetch 2026-10-26). They are pinned by a test (section 10.2): each block marked
`<!-- example: ... -->` must equal the tool's output for those arguments. Integers that the
CSVs store as reals (e.g. `141`) compare equal to `141.0`.

## 5. Tools

### 5.1 `get_data_status`

Signature: `get_data_status() -> DataStatus`

Description:

> Reports how far the health data reaches and how far it can be trusted: the first and last
> day, the last day whose values are final (complete_through), partial days that can still
> change, calendar days with no data at all, days missing individual metrics, record counts,
> when the data was last fetched (UTC), and whether the server's automatic git pull is on and
> worked (last_pull_utc, pull_status). Call it when the user asks whether the data is
> current, when "today" or "this week" is ambiguous, or when another tool, such as
> check_recovery, reports no data for a date. Every other tool already ends with a short
> data_freshness block and lists the missing and partial days it touches, so do not call this
> first or before other tools; call it only in the cases above. It takes no parameters.

Example:

<!-- example: get_data_status {} -->
```json
{
  "first_day": "2026-10-05",
  "last_day": "2026-10-26",
  "complete_through": "2026-10-23",
  "partial_days": ["2026-10-24", "2026-10-25", "2026-10-26"],
  "missing_days": ["2026-10-21"],
  "last_fetch_utc": "2026-10-26T04:10:00Z",
  "last_pull_utc": null,
  "pull_status": "disabled",
  "days_with_data": 21,
  "days_missing_metrics": [
    {"date": "2026-10-08", "missing": ["daily-oxygen-saturation"]},
    {"date": "2026-10-14", "missing": ["time-in-heart-rate-zone"]},
    {"date": "2026-10-26", "missing": ["daily-resting-heart-rate", "daily-heart-rate-variability",
      "daily-oxygen-saturation", "daily-respiratory-rate",
      "daily-sleep-temperature-derivations", "daily-vo2-max", "sleep"]}
  ],
  "counts": {"training_runs": 9, "auto_detected_runs": 0, "main_sleeps": 20, "naps": 1, "notes": 0},
  "caveats": []
}
```

`missing_days` and `days_missing_metrics` list at most the 31 most recent entries; a caveat
gives the total when there are more.

### 5.2 `check_recovery`

Signature: `check_recovery(date: str | None = None) -> Recovery`

| Parameter | Schema | Description |
|---|---|---|
| `date` | string, pattern `YYYY-MM-DD`, optional | "The morning to check, as YYYY-MM-DD. Omit it for the latest day that has resting heart rate or HRV." |

Description:

> Answers "am I recovered?" for one day by comparing that morning's recovery signals with the
> user's own baseline: resting heart rate, HRV, SpO2, breathing rate and skin temperature, and
> the main sleep that ended that morning. Each signal has its value, the median of the 28 days
> before (needs at least 14 values, otherwise null), the difference, and an outlier flag where
> the data defines one (resting heart rate, HRV, SpO2; more than 3 spreads from that median).
> It also gives the training load of the last 7 days (run kilometres, runs and Active Zone
> Minutes points) against a typical 7 days of the 4 weeks before, the last run, and the
> user's own notes for the day and the day before (effort, feeling, pain). It
> returns evidence, not a verdict: this data has no readiness score, so weigh the signals
> yourself and say which ones drive your answer. Use get_trend for how these signals move over
> weeks, and compare_weeks for weekly totals.

Example, the day after the 18 Oct long run, with both main signals flagged:

<!-- example: check_recovery {"date": "2026-10-20"} -->
```json
{
  "date": "2026-10-20",
  "date_was_defaulted": false,
  "is_partial": false,
  "signals": {
    "resting_hr_bpm": {"value": 70, "baseline_median_28d": 57, "delta": 13, "baseline_days": 15, "outlier": true},
    "hrv_ms": {"value": 21.2, "baseline_median_28d": 41.8, "delta": -20.6, "baseline_days": 15, "outlier": true},
    "spo2_avg_pct": {"value": 96.5, "baseline_median_28d": 96.1, "delta": 0.4, "baseline_days": 14, "outlier": false},
    "resp_rate_brpm": {"value": 16.8, "baseline_median_28d": 14.9, "delta": 1.9, "baseline_days": 15, "outlier": null},
    "sleep_temp_vs_baseline_c": {"value": 0.84, "baseline_median_28d": 0, "delta": 0.84, "baseline_days": 15, "outlier": null}
  },
  "sleep": {
    "bed_local": "2026-10-19T23:04:00+02:00",
    "wake_local": "2026-10-20T07:44:00+02:00",
    "baseline_days": 15,
    "asleep_h": {"value": 8.083, "baseline_median_28d": 7.0, "delta": 1.083},
    "sleep_efficiency_pct": {"value": 93.269, "baseline_median_28d": 93.682, "delta": -0.413},
    "sleep_deep_min": {"value": 117, "baseline_median_28d": 111, "delta": 6},
    "sleep_rem_min": {"value": 137, "baseline_median_28d": 97, "delta": 40},
    "sleep_awake_min": {"value": 35, "baseline_median_28d": 29, "delta": 6}
  },
  "load": {
    "run_km_7d": 21.823,
    "run_km_7d_avg_prev_28d": 19.6,
    "runs_7d": 3,
    "runs_7d_avg_prev_28d": 3.1,
    "azm_points_7d": 205,
    "azm_points_7d_avg_prev_28d": 182.8,
    "days_with_data_7d": 7,
    "days_with_data_prev_28d": 9,
    "last_run": {"workout_id": "run-20261018", "date": "2026-10-18", "distance_km": 10.972, "days_before": 2}
  },
  "notes": [],
  "missing_metrics": [],
  "data_freshness": {"last_day": "2026-10-26", "complete_through": "2026-10-23", "last_fetch_utc": "2026-10-26T04:10:00Z", "last_pull_utc": null, "pull_status": "disabled"},
  "caveats": [
    "Baselines use 15 days of history (2026-10-05 to 2026-10-19), not 28.",
    "The 28 days before the load window have data on 9 days only."
  ]
}
```

Rules:

- `outlier` is copied from `quality.csv`. It is `null` where no flag is defined (breathing
  rate, skin temperature) or where the history is too short. The server never computes its
  own flag.
- `sleep` is the main sleep whose wake-up date is `date`; naps are left out. With no main sleep
  that morning, `sleep` is `null` and a caveat says so.
- The 7-day window is `date` and the 6 days before it. Runs are training runs (started on the
  watch), counted on their start date.
- Each `*_7d_avg_prev_28d` is a typical 7 days of the 28 days before that window: the mean
  daily value over the days with data in those 28 days, times 7, rounded to 1 decimal. For
  `run_km` it is the mean daily run km, for `runs` the mean daily number of runs, and for
  `azm_points` the mean daily AZM points. Days without data do not count as zero, and
  `days_with_data_prev_28d` says how many days the averages rest on. With no day of data in
  those 28 days, all three are `null`.
- In the example, the 9 days with data before the window (2026-10-05 to 2026-10-13) hold 4
  runs and 25.228 km: 25.228 / 9 × 7 = 19.6 km and 4 / 9 × 7 = 3.1 runs.
- A note is `{"date", "rpe_1_10", "feeling", "pain", "shoes", "other"}`, text as written. The
  day's notes and those of the day before are included.
- Without `date`, the day is the latest with `resting_hr_bpm` or `hrv_ms` (2026-10-25 in the
  golden data), `date_was_defaulted` is `true`, and when that day is partial a caveat says so.
- Errors: see section 7.

### 5.3 `compare_weeks`

Signature: `compare_weeks(week_of: str | None = None, weeks: int = 2) -> WeekComparison`

| Parameter | Schema | Description |
|---|---|---|
| `week_of` | string, pattern `YYYY-MM-DD`, optional | "Any date in the last week to show, as YYYY-MM-DD; weeks run Monday to Sunday. Omit it for the week of the latest day in the data." |
| `weeks` | integer, 2 to 8, default 2 | "How many weeks to show, ending with the week of week_of. 2 compares this week with last week." |

Description:

> Puts Monday-to-Sunday weeks side by side, with the change from each week to the one before:
> training runs, run distance, longest run, run time, average run heart rate, share of hard
> running, Active Zone Minutes points, average sleep, resting heart rate, HRV and weight. Use
> it for "this week vs last week", "how did my training block go" or a weekly review. Use
> get_runs for individual runs and get_trend for a daily metric over a longer span. Check
> is_complete and days_with_data before comparing totals: the current week is usually
> incomplete, and a week with fewer days of data looks lighter than it was. Runs count only
> runs started on the watch (training runs), not auto-detected ones. outlier_days lists the
> days in these weeks whose resting heart rate, HRV or SpO2 was flagged as an outlier, with
> each flagged value against its 28-day baseline; mention them in a weekly review.

Example:

<!-- example: compare_weeks {"week_of": "2026-10-19", "weeks": 2} -->
```json
{
  "weeks": [
    {
      "week_start": "2026-10-12", "week_end": "2026-10-18",
      "is_complete": true, "days_with_data": 7,
      "runs": 4, "run_km": 26.774, "long_run_km": 10.972, "run_duration_min": 180.2,
      "run_avg_hr_bpm": 144.257, "run_hard_share_pct": 27.0, "azm_points": 239,
      "sleep_h_avg": 7.045, "resting_hr_avg_bpm": 56.429, "hrv_avg_ms": 44.571,
      "hrv_avg_ex_outliers_ms": 44.571, "weight_kg_avg": 78.465,
      "change_vs_previous": null
    },
    {
      "week_start": "2026-10-19", "week_end": "2026-10-25",
      "is_complete": false, "days_with_data": 6,
      "runs": 2, "run_km": 17.01, "long_run_km": 13.124, "run_duration_min": 118.633,
      "run_avg_hr_bpm": 141.448, "run_hard_share_pct": 7.3, "azm_points": 140,
      "sleep_h_avg": 7.586, "resting_hr_avg_bpm": 57.833, "hrv_avg_ms": 41.467,
      "hrv_avg_ex_outliers_ms": 45.52, "weight_kg_avg": 78.524,
      "change_vs_previous": {
        "runs": -2, "run_km": -9.764, "long_run_km": 2.152, "run_duration_min": -61.567,
        "run_avg_hr_bpm": -2.809, "run_hard_share_pct": -19.7, "azm_points": -99,
        "sleep_h_avg": 0.541, "resting_hr_avg_bpm": 1.404, "hrv_avg_ms": -3.104,
        "hrv_avg_ex_outliers_ms": 0.949, "weight_kg_avg": 0.059
      }
    }
  ],
  "missing_days": ["2026-10-21"],
  "partial_days": ["2026-10-24", "2026-10-25"],
  "hrv_outlier_days": ["2026-10-20"],
  "outlier_days": [
    {"date": "2026-10-20", "signals": {
      "resting_hr_bpm": {"value": 70, "baseline_median_28d": 57, "delta": 13, "baseline_days": 15, "outlier": true},
      "hrv_ms": {"value": 21.2, "baseline_median_28d": 41.8, "delta": -20.6, "baseline_days": 15, "outlier": true}
    }}
  ],
  "data_freshness": {"last_day": "2026-10-26", "complete_through": "2026-10-23", "last_fetch_utc": "2026-10-26T04:10:00Z", "last_pull_utc": null, "pull_status": "disabled"},
  "caveats": [
    "Week 2026-10-19 is incomplete: 6 of 7 days have data (2026-10-21 missing) and 2026-10-24 to 2026-10-25 are partial. Compare its totals (runs, run_km, azm_points) with care.",
    "hrv_avg_ms includes 2026-10-20, flagged as an HRV outlier; hrv_avg_ex_outliers_ms leaves it out."
  ]
}
```

Rules: weeks are oldest first. A change is `null` when either value is `null`.
`outlier_days` holds each day of the shown weeks with at least one outlier flag in
`quality.csv`, oldest first, and under `signals` only the flagged signals, in the shape and
with the baseline of `check_recovery` (section 5.2). `hrv_outlier_days` stays: it says which
days `hrv_avg_ex_outliers_ms` leaves out. Weeks before the
first day in the data are left out, with a caveat. In `weekly.csv`, `runs: 0` and `run_km: 0`
are real zeros (a week with data but no runs); a week with no data at all does not appear.

### 5.4 `get_runs`

Signature:

```
get_runs(
    start_date: str | None = None,
    end_date: str | None = None,
    min_distance_km: float | None = None,
    include_auto_detected: bool = False,
    include_splits: bool = False,
    limit: int = 20,
) -> RunList
```

| Parameter | Schema | Description |
|---|---|---|
| `start_date` | string `YYYY-MM-DD`, optional | "First day, inclusive. Omit it to start from the first day in the data." |
| `end_date` | string `YYYY-MM-DD`, optional | "Last day, inclusive. Omit it to end on the last day in the data." |
| `min_distance_km` | number ≥ 0, optional | "Only runs at least this long, e.g. 9 for long runs." |
| `include_auto_detected` | boolean, default false | "Also include runs the watch detected on its own (not started by the user). They often lack GPS and splits." |
| `include_splits` | boolean, default false | "Add per-km splits (pace and heart rate per km). Returns at most 10 runs when true." |
| `limit` | integer 1 to 50, default 20 | "Maximum runs returned; the most recent matches are kept." |

Description:

> Lists runs with the numbers that show how running develops: distance, time, pace, heart rate,
> share of hard effort, cadence, elevation and the run's VO2 max estimate. GPS runs add facts:
> first, fastest and slowest km, pace fade between the halves, heart-rate drift, walking time,
> and heart rate compared with the previous run and the 4 weeks before. Use it for questions
> about runs themselves: "how are my long runs developing" (set min_distance_km), "how did
> Sunday's run go" (set start_date and end_date to that day, include_splits=true), or personal
> bests, which are always included. best_run_<n>k is the fastest whole run of at least n km,
> not a time over exactly n km. It returns training runs started on the watch, oldest first,
> keeping the most recent matches up to limit; add auto-detected runs with
> include_auto_detected=true. summary (runs matched, total km, longest run and its date)
> covers every match, even when limit cuts the list, so limit=1 is enough to find the longest
> run's date. Each run carries the user's notes for that day. Use compare_weeks for weekly
> volume and check_recovery for how a run left the user.

Example, "how are my long runs developing":

<!-- example: get_runs {"start_date": "2026-10-01", "end_date": "2026-10-25", "min_distance_km": 9} -->
```json
{
  "runs": [
    {
      "workout_id": "run-20261011", "date": "2026-10-11", "start_local": "2026-10-11T09:00:00+02:00",
      "is_training": true, "has_gps": true, "is_partial": false,
      "distance_km": 9.106, "duration_min": 65.183, "pace_per_km": "7:09", "pace_s_per_km": 429,
      "avg_hr_bpm": 141, "peak_hr_bpm": 150, "hard_share_pct": 0.9, "azm_points": 64,
      "cadence_spm": 163.861, "elevation_gain_m": 42.243, "run_vo2max": 42.3,
      "facts": {
        "first_km_pace_per_km": "7:05", "first_km_pace_s_per_km": 425,
        "fastest_km_pace_per_km": "6:34", "fastest_km_pace_s_per_km": 394,
        "slowest_km_pace_per_km": "7:50", "slowest_km_pace_s_per_km": 470,
        "pace_fade_s_per_km": -5.536, "slow_km_count": 0,
        "hr_second_half_minus_first_half_bpm": 2.579, "walk_s": 118, "gps_gap_total_s": 0,
        "avg_hr_delta_vs_previous_run_bpm": -12, "avg_hr_delta_vs_4wk_avg_bpm": -7.5
      },
      "splits_count": 10,
      "notes": []
    },
    {
      "workout_id": "run-20261018", "date": "2026-10-18", "start_local": "2026-10-18T09:00:00+02:00",
      "is_training": true, "has_gps": true, "is_partial": false,
      "distance_km": 10.972, "duration_min": 78.217, "pace_per_km": "7:08", "pace_s_per_km": 428,
      "avg_hr_bpm": 141, "peak_hr_bpm": 154, "hard_share_pct": 6.5, "azm_points": 80,
      "cadence_spm": 163.904, "elevation_gain_m": 71.981, "run_vo2max": 42.8,
      "facts": {
        "first_km_pace_per_km": "7:01", "first_km_pace_s_per_km": 421,
        "fastest_km_pace_per_km": "6:31", "fastest_km_pace_s_per_km": 391,
        "slowest_km_pace_per_km": "7:44", "slowest_km_pace_s_per_km": 464,
        "pace_fade_s_per_km": 7.607, "slow_km_count": 0,
        "hr_second_half_minus_first_half_bpm": 2.848, "walk_s": 173, "gps_gap_total_s": 0,
        "avg_hr_delta_vs_previous_run_bpm": -2, "avg_hr_delta_vs_4wk_avg_bpm": -5.167
      },
      "splits_count": 11,
      "notes": []
    },
    {
      "workout_id": "run-20261025", "date": "2026-10-25", "start_local": "2026-10-25T09:00:00+01:00",
      "is_training": true, "has_gps": true, "is_partial": true,
      "distance_km": 13.124, "duration_min": 92.05, "pace_per_km": "7:01", "pace_s_per_km": 421,
      "avg_hr_bpm": 141, "peak_hr_bpm": 153, "hard_share_pct": 5.8, "azm_points": 95,
      "cadence_spm": 162.205, "elevation_gain_m": 72.258, "run_vo2max": 43.3,
      "facts": {
        "first_km_pace_per_km": "6:59", "first_km_pace_s_per_km": 419,
        "fastest_km_pace_per_km": "6:29", "fastest_km_pace_s_per_km": 389,
        "slowest_km_pace_per_km": "7:41", "slowest_km_pace_s_per_km": 461,
        "pace_fade_s_per_km": 4.62, "slow_km_count": 0,
        "hr_second_half_minus_first_half_bpm": 4.079, "walk_s": 171, "gps_gap_total_s": 0,
        "avg_hr_delta_vs_previous_run_bpm": -2, "avg_hr_delta_vs_4wk_avg_bpm": -4.125
      },
      "splits_count": 14,
      "notes": []
    }
  ],
  "summary": {"runs_matched": 3, "runs_returned": 3, "total_km": 33.202, "longest_km": 13.124, "longest_date": "2026-10-25"},
  "personal_bests_all_time": [
    {"record": "best_1km_split", "target_km": 1, "workout_id": "run-20261015", "date": "2026-10-15",
     "distance_km": 1, "duration_s": 335, "pace_per_km": "5:35", "pace_s_per_km": 335},
    {"record": "best_run_5k", "target_km": 5, "workout_id": "run-20261015", "date": "2026-10-15",
     "distance_km": 6.441, "duration_s": 2332, "pace_per_km": "6:02", "pace_s_per_km": 362},
    {"record": "best_run_10k", "target_km": 10, "workout_id": "run-20261025", "date": "2026-10-25",
     "distance_km": 13.124, "duration_s": 5523, "pace_per_km": "7:01", "pace_s_per_km": 421}
  ],
  "data_freshness": {"last_day": "2026-10-26", "complete_through": "2026-10-23", "last_fetch_utc": "2026-10-26T04:10:00Z", "last_pull_utc": null, "pull_status": "disabled"},
  "caveats": [
    "The data starts on 2026-10-05; earlier days are unknown, not zero.",
    "run-20261025 is on a partial day (2026-10-25); its values can still change."
  ]
}
```

With `include_splits: true` each run gains a `splits` list in place of `splits_count`. An
excerpt for 2026-10-25 (first 2 of 14 splits; not pinned by the example test):

```json
"splits": [
  {"km_no": 1, "distance_km": 1, "duration_s": 419, "pace_per_km": "6:59", "pace_s_per_km": 419, "avg_hr_bpm": 134.251, "max_hr_bpm": 140},
  {"km_no": 2, "distance_km": 1.002, "duration_s": 417, "pace_per_km": "6:56", "pace_s_per_km": 416, "avg_hr_bpm": 139.329, "max_hr_bpm": 142}
]
```

Rules:

- `facts` is `null` for runs without GPS (no TCX trackpoints); `splits_count` is then 0.
- Truncation keeps the most recent `limit` matches. `summary.runs_matched` counts all matches,
  and a caveat names how many older runs were left out and how to get them (narrow the dates).
  With `include_splits` and more than 10 matches, the 10 most recent are returned, with a
  caveat.
- `summary` covers every match, not only the returned runs: `total_km`, `longest_km` and
  `longest_date` (the date of the longest match; the most recent one on a tie) are computed
  before `limit` or `include_splits` cut the list. Over a range that has data but no runs, `runs_matched`
  is 0 and `total_km` 0. Over a range with no data at all, the summary values are `null` and a
  caveat gives the range the data covers.
- `personal_bests_all_time` ignores the filters (they are records over all data).

### 5.5 `get_trend`

Signature:

```
get_trend(
    metrics: list[Metric],          # 1 to 6
    start_date: str | None = None,
    end_date: str | None = None,
    group_by: Literal["day", "week"] = "day",
) -> Trend
```

`Metric` is an enum:

- from `daily.csv`: `steps`, `distance_km`, `active_kcal`, `resting_hr_bpm`, `hrv_ms`,
  `hrv_deep_rmssd_ms`, `spo2_avg_pct`, `resp_rate_brpm`, `sleep_temp_vs_baseline_c`, `vo2max`,
  `azm_points`, `sedentary_min`, `weight_kg`
- from the main sleep, dated by wake-up day: `asleep_h`, `time_in_bed_min`,
  `sleep_efficiency_pct`, `sleep_deep_min`, `sleep_rem_min`, `sleep_light_min`,
  `sleep_awake_min`, `sleep_latency_min`

| Parameter | Schema | Description |
|---|---|---|
| `metrics` | array of `Metric`, 1 to 6 items | "The metrics to return, e.g. [\"resting_hr_bpm\", \"hrv_ms\", \"asleep_h\"]." |
| `start_date` | string `YYYY-MM-DD`, optional | "First day, inclusive. Omit it for the 28 days ending on end_date." |
| `end_date` | string `YYYY-MM-DD`, optional | "Last day, inclusive. Omit it to end on the last day in the data." |
| `group_by` | `"day"` or `"week"`, default `"day"` | "day: one row per day with data (at most 120). week: Monday-to-Sunday means." |

Description:

> Returns up to 6 daily metrics as a series over a date range, with the count, mean, median,
> minimum and maximum (and their dates) of each, so you can describe how something develops:
> resting heart rate, HRV, sleep duration and stages, steps, Active Zone Minutes points, VO2
> max, weight and the others in the metrics list. Sleep metrics come from the main sleep and
> are dated by the wake-up day; naps are left out. Use group_by="week" for spans longer than
> about 4 months (day rows are capped at 120) or when the question is about weeks. Weekly
> values are means of the days that have a value, never sums; use compare_weeks for weekly
> training totals. Days with no data at all are listed in missing_days, not shown as zeros,
> and rows on partial days carry is_partial=true. Use check_recovery to judge a single day
> against the user's baseline.

Example, by day:

<!-- example: get_trend {"metrics": ["resting_hr_bpm", "hrv_ms", "asleep_h"], "start_date": "2026-10-15", "end_date": "2026-10-25"} -->
```json
{
  "group_by": "day",
  "start_date": "2026-10-15",
  "end_date": "2026-10-25",
  "rows": [
    {"date": "2026-10-15", "is_partial": false, "resting_hr_bpm": 56, "hrv_ms": 48.2, "asleep_h": 6.45},
    {"date": "2026-10-16", "is_partial": false, "resting_hr_bpm": 57, "hrv_ms": 47.7, "asleep_h": 6.633},
    {"date": "2026-10-17", "is_partial": false, "resting_hr_bpm": 56, "hrv_ms": 47.8, "asleep_h": 7.517},
    {"date": "2026-10-18", "is_partial": false, "resting_hr_bpm": 56, "hrv_ms": 41.3, "asleep_h": 7.067},
    {"date": "2026-10-19", "is_partial": false, "resting_hr_bpm": 56, "hrv_ms": 38.2, "asleep_h": 6.867},
    {"date": "2026-10-20", "is_partial": false, "resting_hr_bpm": 70, "hrv_ms": 21.2, "asleep_h": 8.083},
    {"date": "2026-10-22", "is_partial": false, "resting_hr_bpm": 56, "hrv_ms": 46.5, "asleep_h": 7.233},
    {"date": "2026-10-23", "is_partial": false, "resting_hr_bpm": 56, "hrv_ms": 49.8, "asleep_h": 7.633},
    {"date": "2026-10-24", "is_partial": true, "resting_hr_bpm": 55, "hrv_ms": 43.9, "asleep_h": 7.433},
    {"date": "2026-10-25", "is_partial": true, "resting_hr_bpm": 54, "hrv_ms": 49.2, "asleep_h": 8.267}
  ],
  "stats": {
    "resting_hr_bpm": {"n": 10, "mean": 57.2, "median": 56, "min": 54, "min_date": "2026-10-25", "max": 70, "max_date": "2026-10-20"},
    "hrv_ms": {"n": 10, "mean": 43.38, "median": 47.1, "min": 21.2, "min_date": "2026-10-20", "max": 49.8, "max_date": "2026-10-23"},
    "asleep_h": {"n": 10, "mean": 7.318, "median": 7.333, "min": 6.45, "min_date": "2026-10-15", "max": 8.267, "max_date": "2026-10-25"}
  },
  "missing_days": ["2026-10-21"],
  "data_freshness": {"last_day": "2026-10-26", "complete_through": "2026-10-23", "last_fetch_utc": "2026-10-26T04:10:00Z", "last_pull_utc": null, "pull_status": "disabled"},
  "caveats": ["2026-10-24 to 2026-10-25 are partial; their values can still change."]
}
```

Example, by week (the means match `weekly.csv` and are checked against it in a test):

<!-- example: get_trend {"metrics": ["resting_hr_bpm", "hrv_ms"], "group_by": "week", "start_date": "2026-10-05", "end_date": "2026-10-26"} -->
```json
{
  "group_by": "week",
  "start_date": "2026-10-05",
  "end_date": "2026-10-26",
  "rows": [
    {"week_start": "2026-10-05", "days_with_data": 7, "has_partial_days": false, "resting_hr_bpm": 57.857, "resting_hr_bpm_n": 7, "hrv_ms": 42.386, "hrv_ms_n": 7},
    {"week_start": "2026-10-12", "days_with_data": 7, "has_partial_days": false, "resting_hr_bpm": 56.429, "resting_hr_bpm_n": 7, "hrv_ms": 44.571, "hrv_ms_n": 7},
    {"week_start": "2026-10-19", "days_with_data": 6, "has_partial_days": true, "resting_hr_bpm": 57.833, "resting_hr_bpm_n": 6, "hrv_ms": 41.467, "hrv_ms_n": 6},
    {"week_start": "2026-10-26", "days_with_data": 1, "has_partial_days": true, "resting_hr_bpm": null, "resting_hr_bpm_n": 0, "hrv_ms": null, "hrv_ms_n": 0}
  ],
  "stats": {
    "resting_hr_bpm": {"n": 20, "mean": 57.35, "median": 57, "min": 54, "min_date": "2026-10-25", "max": 70, "max_date": "2026-10-20"},
    "hrv_ms": {"n": 20, "mean": 42.875, "median": 43.25, "min": 21.2, "min_date": "2026-10-20", "max": 49.8, "max_date": "2026-10-23"}
  },
  "missing_days": ["2026-10-21"],
  "data_freshness": {"last_day": "2026-10-26", "complete_through": "2026-10-23", "last_fetch_utc": "2026-10-26T04:10:00Z", "last_pull_utc": null, "pull_status": "disabled"},
  "caveats": ["2026-10-24 to 2026-10-26 are partial; their values can still change."]
}
```

Rules: `stats` are always computed over the daily values in the range, whatever `group_by` is.
Values are rounded to 3 decimals, as in the CSVs.

## 6. Resources and prompts

### Resources

| URI | MIME type | Content |
|---|---|---|
| `health://schema` | `text/markdown` | `schema_markdown()`: every derived table and column with its unit and meaning, plus a short preface with the conventions of section 4. |
| `health://status` | `application/json` | The same JSON as `get_data_status`. |

Resources are not loaded automatically: in Claude Code the user attaches them with
`@google-health:health://schema`, and in Claude Desktop through the attachment menu. The tools
therefore never depend on the model having read a resource.

### Prompt `weekly_review`

Signature: `weekly_review(week_of: str | None = None)`. In Claude Code it appears as
`/mcp__google-health__weekly_review 2026-10-19`.

It returns one user message. With `week_of` the server fills in that week's Monday and Sunday;
without it, the message says to use the latest week from `compare_weeks`:

> Review my training week of {monday} to {sunday} using the google-health tools, in under
> 250 words.
> 1. Call get_data_status and tell me which days of that week are final and which are partial
>    or missing.
> 2. Call compare_weeks with week_of={monday} and weeks=2.
> 3. Call get_runs with start_date={monday} and end_date={sunday} to see each run and my
>    notes.
> 4. Call check_recovery for the last day of that week that has data.
>
> Then write the review in exactly this shape, as bullets and without tables or headings:
> - Data: one sentence on which days are final, partial or missing and how current the data is.
> - Volume: at most 2 bullets on distance and the long run against last week.
> - Intensity: at most 2 bullets on hard share and run heart rate.
> - Recovery: at most 2 bullets on resting heart rate, HRV and sleep against my baseline,
>   including each day in outlier_days with its values.
> - Flags: at most 2 bullets on missing or partial days and pain in my notes.
> - Next week: one or two options, one line each.
>
> Give numbers with units and dates and do not give medical advice. Stay under 250 words in
> total: leave out detail rather than go over.

## 7. Error cases

Tool errors are raised as `ToolError`: the call returns `isError: true`, and the model sees
the message after the SDK's prefix, e.g. "Error executing tool check_recovery: No data for
2026-10-21 …" (`mcp` 2.3.0). The messages below are what follows the prefix. Each message says
what happened and what to do next. Messages never contain a cell
value, a note's text or a file system path (the path goes to the stderr log only), so they stay
safe when the server is hosted later.

| Situation | Where | Result |
|---|---|---|
| `mcp` extra not installed | CLI start | Exit 2, stderr: `the MCP server needs the optional dependencies: pip install -e ".[mcp]"` |
| Neither `--derived` nor `GHC_DERIVED_DIR` set | CLI start | Exit 2, stderr names both. |
| Derived folder missing or unreadable | any tool | The server still starts and logs the path to stderr. Tool: "The derived data folder configured for this server cannot be read. Tell the user to check GHC_DERIVED_DIR (or --derived) in the MCP configuration and to run git pull in the data repo. Retrying will not help." |
| A table's CSV missing (not `notes.csv`) | any tool | "The derived data is incomplete: daily.csv is missing. Tell the user to pull the data repo again; the daily workflow writes all tables together." |
| `notes.csv` missing | any tool | Not an error: `notes: []`, caveat "notes.csv not found; no notes available." |
| CSV malformed (bad header, row length, kind, not UTF-8) | any tool | "daily.csv could not be read (row 12: resting_hr_bpm is not a valid REAL). The files may be mid-update after a git pull: retry once; if it persists, tell the user to re-run derive." The row and column come from `query.reader`, which never quotes a cell. A byte order mark before the header is accepted. |
| `notes.csv` malformed | tools that read notes | "notes.csv could not be read (not valid UTF-8 text). The user writes it by hand and derive never rewrites it: tell the user to fix it (save it as CSV UTF-8, with the header row date,rpe_1_10,feeling,pain,shoes,other and the same number of cells in every row)." |
| `_meta.json` missing or unreadable | any tool | Not an error: `last_fetch_utc: null`, caveat "Last fetch time unknown (_meta.json not available)." |
| Date not `YYYY-MM-DD` | schema | Rejected by input validation before the tool runs (pattern in the schema). It is not a JSON-RPC error: the call returns `isError: true` with pydantic's message, e.g. "Error executing tool get_runs: 1 validation error for get_runsArguments … String should match pattern …". That message quotes the rejected argument (the caller's own input), never data. |
| Impossible date, e.g. `2026-02-30` | any tool | "start_date '2026-02-30' is not a real date; use YYYY-MM-DD, e.g. 2026-10-05." |
| `start_date` after `end_date` | ranged tools | "start_date 2026-10-20 is after end_date 2026-10-10; swap them." |
| `start_date` after the last day, no `end_date` | `get_trend` | "start_date 2026-11-20 is after the last day in the data, 2026-10-26. Use an earlier start_date, or tell the user the data has not been fetched yet." |
| Range with no data | ranged tools | Not an error: empty rows, summaries `null`, caveat "No data between 2026-11-01 and 2026-11-07; the data covers 2026-10-05 to 2026-10-26." |
| Range partly outside the data | ranged tools | Not an error: caveat "The data starts on 2026-10-05; earlier days are unknown, not zero." |
| `check_recovery` on a day without data | `check_recovery` | "No data for 2026-10-21 (a day with no data at all). Nearest days with data: 2026-10-20 and 2026-10-22." |
| `check_recovery` before the first day | `check_recovery` | "No data for 2026-09-01: the data starts on 2026-10-05. Call check_recovery with a date from 2026-10-05 on." |
| `check_recovery` after the last day | `check_recovery` | "No data for 2026-11-02: the data ends on 2026-10-26 (final through 2026-10-23). Call check_recovery without a date for the latest day, or tell the user the data has not been fetched yet." |
| Day exists but has no resting HR or HRV | `check_recovery` | Not an error: those signals are `null`, with a caveat naming the missing metrics. |
| More than 120 day rows | `get_trend` | "This range has 140 days with data; group_by='day' returns at most 120. Use group_by='week', or narrow the range." The count is of days with data (the rows), not calendar days. |
| Unknown metric, too many metrics, `weeks` or `limit` out of range | schema | Rejected by input validation (enum, `maxItems`, `ge`/`le`), as for a date that is not `YYYY-MM-DD`. |
| Auto-pull: data repo has uncommitted changes | any tool, auto-pull on | Not an error: `pull_status: "skipped_dirty"`, caveat (section 13.3). |
| Auto-pull: offline, timeout, not a git repo, not a fast-forward, git missing | any tool, auto-pull on | Not an error: `pull_status: "failed"`, caveat "Could not refresh the data (offline or git pull failed); answering from data fetched on 2026-10-26T04:10:00Z." (section 13.3). |
| `GHC_AUTO_PULL` not `1`, `0` or empty; interval not a whole number of at least 1 minute | CLI start | Exit 2, stderr names the setting and the allowed values. |
| Unexpected exception | any tool | SDK default: the model sees only "Error executing tool …" and the traceback goes to stderr. Tests make sure every case above is handled before it reaches this. |

## 8. Configuration

The server takes four settings. A command-line flag wins over an environment variable.

| Setting | Flag | Environment variable | Required |
|---|---|---|---|
| Folder `derive` wrote | `--derived DIR` | `GHC_DERIVED_DIR` | yes |
| `_meta.json` of the data folder | `--meta PATH` | `GHC_META_PATH` | no (without it `last_fetch_utc` is `null`) |
| Auto-pull (section 13) | `--auto-pull` | `GHC_AUTO_PULL=1` (`0` or empty: off) | no (off by default) |
| Minutes between pull attempts | `--pull-interval MIN` | `GHC_PULL_INTERVAL_MIN` | no (default 30, at least 1) |

Entry point: `python -m google_health_claude mcp [--derived DIR] [--meta PATH] [--auto-pull]
[--pull-interval MIN]` (a new subcommand, pinned in `tests/test_cli_contract.py`). It logs to stderr only, at WARNING by
default (`MCPServer(log_level="WARNING")`; the SDK's default, INFO, would also log the names of
rejected arguments), and never logs data values or notes.

### 8.1 Data repo prerequisite (a check, not a change)

The data repo's workflow (`.github/workflows/fetch.yml`, checked 2026-11-28) already provides
what the server reads, so nothing changes there:

- After `fetch`, the step "Build the derived tables" runs
  `python -m google_health_claude derive --data-dir data --out derived`, so `derived/` holds
  every CSV table and `schema.md`.
- It passes no `--sqlite`, so no SQLite file is written or committed; the server does not
  need one.
- "Commit and push changes" runs `git add data derived`, so the CSVs, `schema.md` and
  `notes.csv` are committed with the fetched data, and only when something changed.
- `derive` creates `derived/notes.csv` once and never overwrites it. I edit my notes there
  and commit them; the workflow's commits touch other files, so pulling before pushing is
  enough.
- The workflow runs a pinned release of this code (`v0.2.0`). The server's query-layer
  additions only read `derive`'s output and do not change it, so the pin can stay until a
  release changes `derive`.

Check it again whenever the workflow changes: the server needs `derived/*.csv` (including
`notes.csv`) and `data/_meta.json` to be in the repo.

### 8.2 Install (Windows, PowerShell)

```powershell
cd C:\path\to\google-health-claude
python -m pip install -e ".[mcp]"
python -c "import sys; print(sys.executable)"   # the full python.exe path for the configs below
```

### 8.3 Claude Code

Use user scope: the config holds machine-specific paths, so it does not belong in either
repo's `.mcp.json`. `--transport stdio` sits between the last `--env` and the name, because
`--env` would otherwise read the name as another `KEY=value` pair.

```powershell
claude mcp add --scope user `
  --env GHC_DERIVED_DIR=C:\path\to\google-health-claude-data\derived `
  --env GHC_META_PATH=C:\path\to\google-health-claude-data\data\_meta.json `
  --env GHC_AUTO_PULL=1 `
  --transport stdio google-health `
  -- C:\path\to\python.exe -m google_health_claude mcp
claude mcp list        # google-health should show as connected
```

`GHC_AUTO_PULL=1` is optional (section 13); leave it out to pull by hand.

### 8.4 Claude Desktop

`%APPDATA%\Claude\claude_desktop_config.json` (for the Microsoft Store install, see
below):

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

Windows notes:

- Use the full path to `python.exe`. Claude Desktop does not activate virtual environments,
  and its `PATH` may differ from your shell's.
- Backslashes are doubled in JSON.
- Quit Claude Desktop from the system tray, not just its window, so it reloads the config.
- The server's stderr goes to `%APPDATA%\Claude\logs\mcp-server-google-health.log`
  (Microsoft Store install: see below);
  `type "$env:AppData\Claude\logs\mcp*.log"` shows recent logs.
- A `git pull` in the data repo while the server runs is fine: the next call reads the new
  files. With `GHC_AUTO_PULL` set to `1` the server does that pull itself (section 13).

Microsoft Store install (checked 2026-11-28): the app keeps its data outside `%APPDATA%`, and
`%APPDATA%\Claude` may not exist at all.

- The config is `%LOCALAPPDATA%\Claude-Data\claude_<id>\claude_desktop_config.json`, where
  `<id>` is the app package's suffix.
- The logs, including `mcp-server-google-health.log`, are in `%LOCALAPPDATA%\Claude\Logs\`.
- Settings > Developer > Edit Config opens the file the app really reads; use it when in doubt.
- The app keeps its own preferences in the same file and can rewrite it while it runs. Before
  restarting, check that the entry is still there
  (`Select-String -Path <config> -Pattern google-health`); if it is gone, quit the app from
  the system tray, add the entry again, then start the app.

MCPB bundle: not now. MCPB bundles (formerly DXT) now have a `uv` server type and a
`directory` field in `user_config`, which would fit this server. But the format's own docs
disagree on the manifest version (0.3 vs 0.4), this is a single-user tool whose only setting
is a personal path, and the JSON above is five lines. Revisit if the server is ever meant for
other people.

## 9. Not blocking hosting later

- `build_server(data)` takes its data source; the transport is chosen only in the entry point,
  so a later `run("streamable-http", ...)` with auth is a new entry point, not a rewrite.
- No tool takes a file path, and no input reaches the file system (workout ids are only
  compared with rows already read).
- No wall clock for the data: "today" means the latest day in the data. Auto-pull uses the
  clock only to space its attempts, and is off by default; a hosted server would leave it off
  and update its data some other way.
- Error messages contain no paths or cell values.
- Every call is stateless (`HealthData` re-reads), and every tool is read-only.

## 10. Test plan

Every layer has its own tests, and all of them run offline in CI on Python 3.10 to 3.15
(Ubuntu) and 3.15 (Windows).

### 10.1 Query layer (no MCP)

`tests/test_query.py` (extended) and `tests/test_insights.py` (new), on `tests/golden/expected`:

- `notes()` and `quality()`: filtering, a missing `notes.csv`, notes without a date. Notes
  fixtures are written into a `tmp_path` copy of the golden folder; golden files are never
  edited.
- `data_status`: the missing day 2026-10-21, partial 24 to 26 Oct, days missing metrics, counts.
- `recovery`: 2026-10-20 (both flags true; load averages 19.6 km, 3.1 runs and 182.8 AZM
  points over 9 days of data), no data in the 28 days before the window (averages `null`,
  not 0), the defaulted day (2026-10-25, partial), 2026-10-26
  (no resting HR or HRV), the baseline under 14 values (null), a missing main sleep, notes
  attached for the day and the day before.
- `compare_weeks`: changes, `null` propagation, an incomplete week, weeks before the data.
- `runs`: the `min_distance_km` filter, auto-detected runs (a `tmp_path` copy with one
  PASSIVELY_MEASURED run), truncation keeping the most recent, the 00:30 run on 2026-10-12, the
  DST day 2026-10-25.
- `trend`: day and week grouping, the 120-row limit, weekly means equal to
  `weekly.csv`'s `resting_hr_avg_bpm` and `hrv_avg_ms`.

### 10.2 MCP adapter, in memory

`tests/test_mcp_server.py` with `Client(build_server(HealthData(golden, meta)))` from the SDK
(`pytest.mark.anyio`):

- `list_tools`: exactly the five names; each has `read_only_hint` true, a description of at
  least four sentences that names at least one other tool, and date parameters with the
  pattern.
- Example test: every `<!-- example: <tool> <json args> -->` block in `docs/mcp-spec.md` is
  parsed and compared with `structuredContent` for those arguments, so the spec cannot drift
  from the code. This file is the example test's expectation; when the output changes on
  purpose, the spec changes in the same commit.
- One test per row of section 7 (message text and `isError`).
- Resources (`health://schema` contains every table name; `health://status` equals
  `get_data_status`) and the prompt (`weekly_review` with and without `week_of`).
- `responses.py`: pace rounding to whole seconds (`6.772` → `"6:46"` and `406`; `5.999` →
  `"6:00"`, never `"5:60"`; `null` stays `null`), and percentages.
- Nothing is printed to stdout while a tool runs.

### 10.3 A real client over stdio

`tests/test_mcp_stdio.py` starts the real entry point as a subprocess and talks to it over
stdio with the SDK client:

```python
StdioServerParameters(
    command=sys.executable,
    args=[
        "-m",
        "google_health_claude",
        "mcp",
        "--derived",
        str(GOLDEN / "expected"),
        "--meta",
        str(GOLDEN / "raw" / "_meta.json"),
    ],
    env={...},  # merged over the SDK's short allow-list of inherited variables
)
```

It initializes, lists the tools, calls `get_data_status` and `check_recovery` for 2026-10-20,
reads `health://schema`, and checks the server exits when the client closes. The child does
not inherit the whole environment: `mcp` 2.3.0 passes only an allow-list (on Windows it
includes `PATH` and `SYSTEMROOT`, which Python needs there; on POSIX `HOME`, `PATH` and a few
more) and merges `env` over it. The test still passes `PATH` and `SYSTEMROOT` explicitly, plus
`PYTHONPATH=src` so it runs without an install.

### 10.4 Supporting changes

- `tests/conftest.py`: on Windows, `socket.socketpair()` is built on `connect()` over loopback,
  and asyncio's event loop calls it at startup. The network guard must let `socketpair` through
  while every other `connect` still fails, and a test proves both.
- `tests/test_architecture.py`: `mcp_server` imports only `query`; only `cli` imports
  `mcp_server`.
- `tests/test_cli_contract.py`: pin the new `mcp` subcommand and its options.
- A test that `mcp` without the extra exits 2 with the install hint (the import is
  monkeypatched to fail).
- `mypy` strict covers `mcp_server` (the SDK ships `py.typed`); the coverage floor stays at 91%.

### 10.5 Manual check in Claude Code (golden data)

Register the server against the golden folder (section 8.3, with
`GHC_DERIVED_DIR=<repo>\tests\golden\expected` and
`GHC_META_PATH=<repo>\tests\golden\raw\_meta.json`), start a new Claude Code session, run
`/mcp` to see it connected with 5 tools, then:

1. "Was I recovered on 20 October?" → a `check_recovery` call; the answer cites resting HR 70
   against a 57 bpm baseline and HRV 21.2 against 41.8 ms, both flagged, and does not invent a
   score.
2. "How are my long runs developing?" → `get_runs` with `min_distance_km`; the answer gives 9.1,
   11.0 and 13.1 km at 7:09, 7:08 and 7:01 /km with average HR 141 each time, and says the last
   run is on a partial day.
3. `/mcp__google-health__weekly_review 2026-10-19` → a review that names 2026-10-21 as missing
   and the week as incomplete.
4. `@google-health:health://schema` attaches the schema.

## 11. End-to-end verification

The server works when all three pass:

1. **Offline, automated:** `python -m pytest tests/test_mcp_stdio.py -v` passes on Windows and
   in CI. A real subprocess answered over stdio with the golden data.
2. **Claude Code, golden data:** the four checks of section 10.5 give the numbers stated
   there. The model reached the data only through the server, and those numbers can only come
   from the golden files.
3. **Claude Desktop, real data (I run this one myself):** after the data repo's workflow has run
   `derive`, `git pull`, then ask Claude Desktop "How current is my health data?". The
   `complete_through`, `last_day` and `last_fetch_utc` it reports must equal the output of:

   ```powershell
   python -m google_health_claude query freshness --derived C:\path\to\google-health-claude-data\derived --meta C:\path\to\google-health-claude-data\data\_meta.json
   ```

   Two independent paths (the MCP server and the CLI) reading the same folder give the same
   answer.

## 12. Build order

Each step is its own commit, and each passes ruff, mypy and pytest:

1. Query layer: `Note`, `notes()`, `quality()`, `schema_markdown` re-export, with tests.
2. Query layer: `insights.py`, with tests.
3. `pyproject.toml` extra, the `conftest.py` socketpair allowance, architecture rules.
4. `mcp_server` package and the `mcp` CLI subcommand, with in-memory tests and the example test.
5. The stdio test.
6. README, CHANGELOG, and `docs/mcp-spec.md` status set to "implemented".

The data repo needs no change (section 8.1).

The SDK behaviour this spec relies on was checked against `mcp` 2.3.0 during the build
(2026-11-28), with the installed package and its docs:

1. `MCPServer` (`from mcp.server import MCPServer`) takes `instructions=` and `log_level=`;
   `server.run("stdio")` serves over stdio. As specified.
2. `ToolAnnotations(read_only_hint=True, open_world_hint=False)` (`mcp.types`) uses snake_case
   fields. As specified.
3. A TypedDict return type gives an `outputSchema`, `structuredContent` and the same JSON as a
   text block. As specified.
4. Schema validation errors reach the model as an `isError: true` tool result with pydantic's
   message, not as a JSON-RPC error. Section 7 now says so.
5. `list[Metric]` with `min_length=1, max_length=6` becomes `"type": "array"` with
   `"items": {"enum": [...]}`, `minItems` and `maxItems`; an optional date is
   `anyOf: [{"type": "string", "pattern": ...}, {"type": "null"}]`. As specified.
6. A `ToolError` (`mcp.server.mcpserver.exceptions`) reaches the model as
   "Error executing tool <name>: <message>"; any other exception as
   "Error executing tool <name>" only. The prefix was not in this spec; section 7 now has it.
   The in-memory `Client(server)` (`from mcp import Client`) has snake_case results
   (`structured_content`, `is_error`).

The stdio client's environment (section 10.3) also differs: the child gets an allow-list of
the parent's variables, not nothing. The example test (section 10.2) keeps code and spec in
line from here on.

## 13. Auto-pull (opt-in)

Added 2026-11-28. The daily workflow commits new data to the data repo every morning (section
8.1), but the server reads a local clone, so without this a `git pull` by hand was the only way
to see it. With auto-pull on, the server refreshes that clone itself before answering.

### 13.1 Behaviour

- **Off by default.** On with `--auto-pull` or `GHC_AUTO_PULL=1`; the interval is
  `--pull-interval MIN` or `GHC_PULL_INTERVAL_MIN` (default 30 minutes). Off, the server runs
  no process and never touches the network, as before.
- **Where:** `mcp_server/autopull.py`, in the adapter. `query` stays pure and unchanged, and
  `tests/test_architecture.py` checks that only `mcp_server.autopull` imports `subprocess`.
- **When:** at the start of every tool call (and so also `health://status`), before the call
  reads a file, so an answer uses the data the pull brought. The prompt and `health://schema`
  read no data and do not pull.
- **At most once per interval:** if the last attempt (successful or not) is less than the
  interval ago, nothing runs and `pull_status` is `not_due`. The first tool call after the
  server starts always attempts a pull.
- **One at a time:** the SDK runs tool functions in worker threads, so two calls can arrive
  together. A lock covers the check and the pull: the second call waits for the first pull to
  finish, then finds it `not_due`.
- **An attempt**, each git command run with a 10-second timeout (the process is killed after
  it), stdin closed, output captured (never on the server's stdout, which carries JSON-RPC),
  and `GIT_TERMINAL_PROMPT=0` and `GCM_INTERACTIVE=never` so neither git nor Git Credential
  Manager can ask for anything:
  1. `git rev-parse --show-toplevel` in the derived folder finds the work tree that contains
     it. A non-zero exit means it is not in a git repository: `failed`.
  2. `git --no-optional-locks status --porcelain` in that work tree. Any output (a modified,
     staged or untracked file, such as my `notes.csv` edits) means `skipped_dirty`: the pull
     is skipped and my changes are left alone.
  3. `git pull --ff-only`. Exit 0 is `ok` (also when there was nothing new); anything else
     (offline, no credentials, not a fast-forward, no upstream) is `failed`.
- **Never raises:** a timeout, a missing `git`, an unreadable folder or a non-zero exit all
  become `failed` with a caveat, and the tool answers from the local files.
- `last_pull_utc` is the time of this server's last successful pull, as
  `YYYY-MM-DDTHH:MM:SSZ`, or `null` when there has been none since it started (or auto-pull is
  off). It is kept in memory, so a restart forgets it.

### 13.2 `pull_status`

Every `data_freshness` block, and the top level of `get_data_status`, carries `last_pull_utc`
and `pull_status`:

| `pull_status` | Meaning | Caveat |
|---|---|---|
| `disabled` | Auto-pull is off. | none |
| `not_due` | The last attempt is less than the interval ago; nothing ran. | the last attempt's caveat, repeated, if it was `skipped_dirty` or `failed` (the data is still not refreshed) |
| `ok` | `git pull --ff-only` succeeded on this call. | none |
| `skipped_dirty` | The work tree has uncommitted changes; no pull. | 13.3 |
| `failed` | Any failure: offline, timeout, not a git repo, not a fast-forward, git missing. | 13.3 |

### 13.3 Caveat texts

Appended after the tool's own caveats. `<fetched>` is "data fetched on <last_fetch_utc>", or
"the local files (last fetch time unknown)" when `last_fetch_utc` is `null`.

- `skipped_dirty`: "Did not refresh the data: the data repo has uncommitted changes (such as
  edits to notes.csv), so the server left it alone; answering from <fetched>. Tell the user to
  commit or stash the changes and run git pull."
- `failed`: "Could not refresh the data (<reason>); answering from <fetched>." with one of
  these reasons:

  | Cause | `<reason>` |
  |---|---|
  | `git pull` exits non-zero | `offline or git pull failed` |
  | A git command exceeds 10 seconds | `git timed out after 10 seconds` |
  | `git rev-parse` exits non-zero | `the data folder is not in a git repository` |
  | `git status` exits non-zero | `git status failed` |
  | `.git/index.lock` exists in the clone | `an earlier git command was interrupted and left a lock file in the data repo` |
  | `git` cannot be started (not installed, not on `PATH`) | `git could not be started` |
  | The derived folder is not a readable folder | `the data folder cannot be read` (the tool then fails with the error of section 7 anyway) |

  Example: "Could not refresh the data (offline or git pull failed); answering from data
  fetched on 2026-10-26T04:10:00Z."

Caveats and errors never contain a path or a data value. git's own output goes to the stderr
log only, as git printed it (it can name the remote and the files a pull touched): at WARNING when a command fails, at INFO when the pull succeeds (not shown at the
default level). For uncommitted changes the log gives their count, never the file names.

### 13.4 Limits

- The tools keep `read_only_hint: true`: a pull only fast-forwards the clone to commits the
  scheduled job already made. It never commits, pushes, merges or touches uncommitted changes.
- A pull killed at the timeout is almost always still fetching (git changes the work tree only
  after the download). If it is killed while updating files, git can leave
  `.git/index.lock` and files that differ from the index. Each attempt checks for the lock
  before `git status`, so those files are never reported as the user's uncommitted changes
  (which would advise committing a half-applied pull): every later attempt fails with the
  lock caveat until someone checks the clone and removes the lock.
- Failures are not retried before the interval is over, so an offline laptop costs one
  timeout per interval at most, not one per call.
- The first call after Claude Desktop starts waits for the pull (at most about 10 seconds per
  git command).
- Credentials are whatever git already has (Git Credential Manager on Windows). If git would
  have to ask, it fails instead, and the caveat says so.
- Auto-pull pulls whatever work tree contains the derived folder. Pointed at the golden data
  in this repo (section 10.5), it would pull this repo, so leave it off there.

### 13.5 Tests

`tests/test_autopull.py`, no network and no real remote:

- With a fake runner at the subprocess boundary (the function that starts `git`): disabled,
  not due, a clean pull (`ok`), a dirty tree (skipped, no pull), a timeout, a non-zero exit, not
  a git repository, git missing, an unreadable folder, two calls inside the interval pull once
  (also from two threads at once), a later call after the interval pulls again, and `not_due`
  repeats the last caveat. The exact command lines, timeout and environment are checked.
- With real git: a bare repository in `tmp_path` as the remote, a writer clone and the
  server's clone. The writer pushes a new `notes.csv`; within the interval the server does not
  pull, after it the next `check_recovery` returns the new note. Editing the server's clone
  makes the next attempt `skipped_dirty`. git's configuration is isolated from the machine's.
- The real runner kills a process that outlives its timeout (a sleeping Python child).

`tests/test_mcp_server.py`: every tool's `data_freshness` (and `get_data_status`) carries the
two fields; a failed or skipped pull adds its caveat after the tool's own; the examples above
show `disabled`. `tests/test_cli_contract.py` pins `--auto-pull` and `--pull-interval`, and
the CLI tests cover the environment variables, flags winning over them, and the exit 2 on a
bad value.
