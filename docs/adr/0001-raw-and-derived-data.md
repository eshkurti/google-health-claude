# 0001: Store raw API objects; derive tables from them offline

Date: 2026-11-26. Status: accepted.

## Context

The Google Health API returns nested objects whose shapes were only partly documented when
this started: large integers can arrive as strings, durations as `"123s"`, and the same
workout can arrive twice (from Fitbit and again through Health Connect). How to interpret
those objects was certain to change as real data showed new cases. Fetching the history
again after each change would cost API calls and time, and the job must never lose data it
already has.

## Decision

Two stages with one direction between them:

- `fetch` stores the API objects as they arrive, one JSON file per day and category, plus one
  gzipped TCX file per recorded workout. It merges new results into the day's file and never
  erases what is stored. It is the only code that writes the data folder.
- `derive` turns those files into CSV tables (and optionally SQLite), offline. It reads the
  data folder only in `derive/load.py`; everything after that is pure functions.
  `tests/test_architecture.py` checks that `derive` never imports `api` or `fetch`.

## Consequences

- A change to how records are read (deduplication, outlier flags, a new column) applies to
  the whole history on the next `derive`, with no network.
- A new version can be checked against the old one on real data:
  `scripts/compare_real.py` runs both versions' `derive` and prints only file names, row
  counts and how many lines differ, never a value.
- The golden test pins `derive` on invented data byte for byte.
- The raw files keep everything the API returned, including the GPS track and record names
  that contain the Google user ID, so the data repo must stay private. What readers and
  Claude see are the derived tables ([0004](0004-no-coordinates-in-derived-output.md)).
- The derived tables are an interface with their own contract: `schema.md` describes every
  column, and the query layer reads only them.
