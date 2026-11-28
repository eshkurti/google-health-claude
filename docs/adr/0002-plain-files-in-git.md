# 0002: Plain files in a private git repo as the only storage

Date: 2026-11-26. Status: accepted.

## Context

One person's data, fetched on a schedule while no machine of mine is on. It has to be
readable by Claude and by ordinary tools, keep its history, and cost nothing to run. A
database would need a host, backups and credentials of its own.

## Decision

The private repo `google-health-claude-data` is the store. Its GitHub Actions workflow runs
`fetch` and `derive` at 04:17 and 12:43 UTC and commits `data/` and `derived/` when anything
changed. Files are written so that the same content gives the same bytes:

- JSON with a fixed key order and formatting, rewritten only when its content changes;
- TCX files gzipped with a fixed header timestamp;
- CSV tables from `derive` that are byte-stable for unchanged input.

## Consequences

- An unchanged day produces no git diff, so each data commit shows what really changed, for
  example a workout that synced late.
- git gives the history, and every clone is a backup.
- Claude Code, a spreadsheet or a script can read the files directly.
- It is not a database. Questions across tables go through `derive`'s CSV files, its
  optional SQLite file, or the query layer.
- Gzip bytes depend on the Python and zlib build: the same content can compress to
  different bytes elsewhere. The golden test therefore compares TCX files by their
  decompressed content.
- The workflow uses a `concurrency` group so two runs never commit at the same time.
