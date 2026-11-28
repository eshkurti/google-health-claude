# 0004: No coordinates in any derived output

Date: 2026-11-26. Status: accepted.

## Context

A workout's TCX export holds its GPS track. A few tracks are enough to show where someone
lives and when they leave the house. The derived tables are what Claude reads, so whatever
they contain becomes part of a chat, and a table is easy to share by mistake.

## Decision

- `derive/points.py` records only whether a trackpoint has a position (`has_gps`, and gaps
  between positioned points). It never reads latitude or longitude.
- `exercise_points` in the optional SQLite file keeps time, heart rate, distance, altitude
  and speed per point, without coordinates.
- `fetch` and the probes never log coordinates or full record names.
- The raw TCX files, track included, stay in the private data repo.

`tests/test_derive.py::test_no_coordinates_anywhere` derives from fixtures with distinctive
invented coordinates and checks that they appear in no output file. Tests for the TCX
download and `probe-tcx` check that their output names neither the coordinates nor the
record name.

## Consequences

- Derived tables, query answers and MCP responses can go into a chat without saying where
  the runs were.
- Paces, splits and gaps come from timestamps and the distance field, so no analysis here
  needs coordinates.
- No route maps and no "same route" comparisons. Adding them would mean deliberately
  changing this decision.
