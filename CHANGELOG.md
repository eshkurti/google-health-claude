# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html): the command line and the
derived tables are the public interface.

## [Unreleased]

## [1.0.0] - 2026-11-29

First complete release: the pipeline, the query layer, the MCP server and the evals.
Every command and option of 0.2.0 works as before. `derive/`, `fetch/`, `api/` and the
golden files are unchanged since 0.2.0, so `derive` writes the same tables; the new
server only reads them. (0.3.0 was never tagged; its changes are part of this release.)

### Added

- `mcp [--derived DIR] [--meta PATH]`: a local, read-only MCP server for Claude Code and
  Claude Desktop over stdio, with five tools (`get_data_status`, `check_recovery`,
  `compare_weeks`, `get_runs`, `get_trend`), the resources `health://schema` and
  `health://status`, and a `weekly_review` prompt. `GHC_DERIVED_DIR` and `GHC_META_PATH`
  stand in for the flags. It needs the new optional extra: `pip install -e ".[mcp]"`.
  The design, with an example answer of every tool pinned by a test, is in
  `docs/mcp-spec.md`.
- Opt-in auto-pull for the MCP server: with `GHC_AUTO_PULL=1` or `--auto-pull`, a tool
  call first runs `git pull --ff-only` in the data repo's clone, at most once per
  `GHC_PULL_INTERVAL_MIN` / `--pull-interval` minutes (default 30), one pull at a time.
  It skips the pull when the work tree has uncommitted changes, never prompts, stops
  after 10 seconds, and turns every failure into a caveat. `data_freshness` (and
  `get_data_status`) gain `last_pull_utc` and `pull_status` (`ok`, `skipped_dirty`,
  `failed`, `not_due`, `disabled`). Off by default; `docs/mcp-spec.md` section 13.
- `google_health_claude.query.insights`: the answers behind the tools as pure functions
  over `HealthData` (recovery signals against a 28-day baseline, 7-day load, week-on-week
  changes, run selection, trends with stats).
- `HealthData.notes()`, `HealthData.quality()`, `HealthData.has_notes()` and
  `HealthData.last_fetch_utc()`, and `query.schema_markdown`.
- Tests: the server in memory and as a real subprocess over stdio, on the golden data.
  The test network guard now lets `socket.socketpair()` through (asyncio needs it on
  Windows) while every other connection still fails.
- `docs/adr/`: seven architecture decision records, and `docs/setup.md` for running the
  pipeline on your own data and connecting Claude (moved out of the README).
- `tests/test_readme.py`: the README's sample output must match what the code prints on
  the golden data.
- `evals/`: 15 questions about an invented dataset, run through Claude Code headless with
  the MCP server and, as a baseline, with read access to the derived CSVs only. Numbers are
  graded by code, facts and behaviour by a separate grader. Results and method are in
  `evals/README.md`. Dev dependencies gain `pyyaml` and `types-PyYAML`.
- `compare_weeks` returns `outlier_days`: each day in the shown weeks whose resting heart
  rate, HRV or SpO2 was flagged, with the flagged values against their 28-day baseline.
- `get_runs` returns `summary.longest_date`.

### Changed

- `get_runs`: `summary.total_km` and `summary.longest_km` now cover every matching run, not
  only the runs returned, so they no longer shrink when `limit` or `include_splits` cut the
  list.
- The `weekly_review` prompt puts its 250-word limit first and asks for a fixed bullet shape,
  including the days in `outlier_days`.
- `get_data_status`'s description says not to call it before other tools.
- The README is reorganised for a first-time reader: a quickstart on demo data for Windows
  and Unix, sample output, privacy, the MCP server with the eval results, testing, design
  decisions and a roadmap. `pyproject.toml` gains project URLs, keywords and classifiers.
  `demo-data/` and `demo-derived/`, the quickstart's folders, are git-ignored.

### Fixed

- `get_trend` with a `start_date` after the last day and no `end_date` returns a message the
  model can act on instead of an internal error.
- A `notes.csv` saved by Excel as "CSV UTF-8" (with a byte order mark) is read. One that
  cannot be read (not UTF-8, wrong header, short rows) gets its own message: fix the file,
  rather than "re-run derive", which never rewrites it.
- Auto-pull: a `.git/index.lock` left by a pull stopped at the timeout is reported as a
  failed pull. Before, the half-updated files counted as uncommitted changes, and the
  caveat advised committing them.
- Evals: `regrade.py` stops without writing when a grader call fails, instead of replacing
  a stored grade with a failed one, and stored error messages are scrubbed of local paths
  (in any letter case) like answers and tool inputs.

## [0.2.0] - 2026-11-28

Every existing command and option works as in 0.1.0; `derive` gives the same tables
for the same raw data (checked with `scripts/compare_real.py` against real data).

### Added

- `query {daily,sleep,runs,weekly,pbs,freshness} --derived DIR`: the derived tables as
  JSON, filtered by an inclusive `--start`/`--end` date range. Runs come with their
  splits and facts, nights with their sleep stages, and both say whether their day is
  still partial. `freshness --meta PATH` adds the time of the last fetch.
- `google_health_claude.query.HealthData`: the same answers as typed, frozen
  dataclasses, one per CSV table, read fresh on every call.
- `demo --out DIR [--seed N] [--weeks N]`: invented raw data in fetch's layout, to try
  `derive` without a Fitbit.
- A golden test that pins the generator and `derive` byte for byte, and
  `scripts/compare_real.py`, which compares `derive` across two code versions on real
  data without printing any value.
- CI on Python 3.10 to 3.15 and Windows: ruff, strict mypy for every module, pytest
  with a 91% branch-coverage floor, and tests that pin the CLI contract and the
  import rules between the package's layers.

### Changed

- The code is split into layers: `api/` (HTTP, credentials, sign-in), `fetch/` (the
  only writer of the data folder), `derive/` (reads the data folder only in
  `derive/load.py` and computes the tables without I/O), `query/`, `demo/` and
  `devtools/` (the probes).
- `derive` sums floats with `math.fsum`, so its output no longer depends on the
  Python version.

### Fixed

- A TCX file whose compressed data is corrupt is reported as unreadable instead of
  stopping `derive`.

## [0.1.0] - 2026-11-27

First version, running live.

### Added

- `auth`: the one-time browser sign-in with the nine read-only Google Health scopes.
- `probe`, `probe-tcx` and `probe-more`: live exploration of which data types and TCX
  exports work for a device, printing structure rather than values.
- `fetch` and `backfill`: daily files of raw API objects (activity, heart rate, HRV, SpO2,
  heart-rate zones, run VO2 max, sleep, workouts, weigh-ins) merged without erasing stored
  data, and gzipped TCX files for recorded workouts.
- `derive`: CSV tables and an optional SQLite file from the raw files, offline, with
  deduplicated workouts, weigh-ins in their own table and outlier flags in `quality.csv`.

[Unreleased]: https://github.com/eshkurti/google-health-claude/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/eshkurti/google-health-claude/compare/v0.2.0...v1.0.0
[0.2.0]: https://github.com/eshkurti/google-health-claude/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/eshkurti/google-health-claude/releases/tag/v0.1.0
