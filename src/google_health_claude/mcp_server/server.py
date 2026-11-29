"""The MCP server: tool schemas, descriptions, error messages; the answers come from query.

build_server(data, pull) builds the server for a data source; only run_stdio picks a
transport, so hosting later is a new entry point, not a rewrite. Every tool is
read-only and stateless (HealthData reads the files again on every call). With
auto-pull on (autopull.py), each call first refreshes the data repo's clone.

Error messages never contain a cell value, a note's text or a path: paths go to
the stderr log only, at WARNING, and data values are never logged.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ..query import NOTES, HealthData, insights, schema_markdown
from ..query.insights import QueryError
from . import responses
from .autopull import AutoPull, PullReport
from .responses import (
    DataStatusOut,
    RecoveryOut,
    RunListOut,
    TrendOut,
    WeekComparisonOut,
)

log = logging.getLogger(__name__)
T = TypeVar("T")

NAME = "google-health"
INSTRUCTIONS = (
    "Read-only access to one person's Fitbit data (runs, sleep, recovery), derived daily from "
    "the Google Health API. Dates are local (Europe/Berlin), YYYY-MM-DD. null means missing, "
    "never zero. The last 3 days before the last fetch are partial and can still change; say so "
    "when an answer depends on them, and state the date your answer is about. Active Zone "
    "Minutes count double in the vigorous and peak zones; they are points, not clock minutes. "
    "New data arrives through a scheduled job; if it looks stale, tell the user to run git pull in "
    "the data repo, not to sync the Fitbit app. Do not name possible illnesses or diagnoses. "
    "Say which signals differ from the user's baseline and from what training load explains, "
    "suggest the user note how they feel, and suggest seeing a doctor if they feel unwell. "
    "The schema of every field is in the resource health://schema."
)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

FOLDER_UNREADABLE = (
    "The derived data folder configured for this server cannot be read. Tell the user to "
    "check GHC_DERIVED_DIR (or --derived) in the MCP configuration and to run git pull in the "
    "data repo. Retrying will not help."
)
TABLE_MISSING = (
    "The derived data is incomplete: {name} is missing. Tell the user to pull the data repo "
    "again; the daily workflow writes all tables together."
)
TABLE_MALFORMED = (
    "{name} could not be read ({problem}). The files may be mid-update after a git pull: "
    "retry once; if it persists, tell the user to re-run derive."
)
NOTES_MALFORMED = (
    "notes.csv could not be read ({problem}). The user writes it by hand and derive never "
    "rewrites it: tell the user to fix it (save it as CSV UTF-8, with the header row "
    "{header} and the same number of cells in every row)."
)
# query.reader's messages: "<file>.csv: <problem>", where the problem names a row and a
# column but never a cell.
READER_ERROR = re.compile(r"^(?P<name>\w+\.csv): (?P<problem>.+)$")

DESCRIPTIONS = {
    "get_data_status": (
        "Reports how far the health data reaches and how far it can be trusted: the first and "
        "last day, the last day whose values are final (complete_through), partial days that "
        "can still change, calendar days with no data at all, days missing individual metrics, "
        "record counts, when the data was last fetched (UTC), and whether the server's "
        "automatic git pull is on and worked (last_pull_utc, pull_status). Call it when the "
        'user asks whether the data is current, when "today" or "this week" is ambiguous, or when '
        "another tool, such as check_recovery, reports no data for a date. Every other tool "
        "already ends with a short data_freshness block and lists the missing and partial days "
        "it touches, so do not call this first or before other tools; call it only in the cases "
        "above. It takes no parameters."
    ),
    "check_recovery": (
        'Answers "am I recovered?" for one day by comparing that morning\'s recovery signals '
        "with the user's own baseline: resting heart rate, HRV, SpO2, breathing rate and skin "
        "temperature, and the main sleep that ended that morning. Each signal has its value, "
        "the median of the 28 days before (needs at least 14 values, otherwise null), the "
        "difference, and an outlier flag where the data defines one (resting heart rate, HRV, "
        "SpO2; more than 3 spreads from that median). It also gives the training load of the "
        "last 7 days (run kilometres, runs and Active Zone Minutes points) against a typical "
        "7 days of the 4 weeks before, the last run, and the user's own notes for the day and "
        "the day before (effort, feeling, pain). It returns evidence, not a verdict: this data "
        "has no readiness score, so weigh the signals yourself and say which ones drive your "
        "answer. Use get_trend for how these signals move over weeks, and compare_weeks for "
        "weekly totals."
    ),
    "compare_weeks": (
        "Puts Monday-to-Sunday weeks side by side, with the change from each week to the one "
        "before: training runs, run distance, longest run, run time, average run heart rate, "
        "share of hard running, Active Zone Minutes points, average sleep, resting heart rate, "
        'HRV and weight. Use it for "this week vs last week", "how did my training block go" '
        "or a weekly review. Use get_runs for individual runs and get_trend for a daily metric "
        "over a longer span. Check is_complete and days_with_data before comparing totals: the "
        "current week is usually incomplete, and a week with fewer days of data looks lighter "
        "than it was. Runs count only runs started on the watch (training runs), not "
        "auto-detected ones. outlier_days lists the days in these weeks whose resting heart "
        "rate, HRV or SpO2 was flagged as an outlier, with each flagged value against its 28-day "
        "baseline; mention them in a weekly review."
    ),
    "get_runs": (
        "Lists runs with the numbers that show how running develops: distance, time, pace, "
        "heart rate, share of hard effort, cadence, elevation and the run's VO2 max estimate. "
        "GPS runs add facts: first, fastest and slowest km, pace fade between the halves, "
        "heart-rate drift, walking time, and heart rate compared with the previous run and the "
        '4 weeks before. Use it for questions about runs themselves: "how are my long runs '
        'developing" (set min_distance_km), "how did Sunday\'s run go" (set start_date and '
        "end_date to that day, include_splits=true), or personal bests, which are always "
        "included. best_run_<n>k is the fastest whole run of at least n km, not a time over "
        "exactly n km. It returns training runs started on the watch, oldest first, keeping the "
        "most recent matches up to limit; add auto-detected runs with "
        "include_auto_detected=true. summary (runs matched, total km, longest run and its date) "
        "covers every match, even when limit cuts the list, so limit=1 is enough to find the "
        "longest run's date. Each run carries the user's notes for that day. Use compare_weeks "
        "for weekly volume and check_recovery for how a run left the user."
    ),
    "get_trend": (
        "Returns up to 6 daily metrics as a series over a date range, with the count, mean, "
        "median, minimum and maximum (and their dates) of each, so you can describe how "
        "something develops: resting heart rate, HRV, sleep duration and stages, steps, Active "
        "Zone Minutes points, VO2 max, weight and the others in the metrics list. Sleep metrics "
        "come from the main sleep and are dated by the wake-up day; naps are left out. Use "
        'group_by="week" for spans longer than about 4 months (day rows are capped at 120) or '
        "when the question is about weeks. Weekly values are means of the days that have a "
        "value, never sums; use compare_weeks for weekly training totals. Days with no data at "
        "all are listed in missing_days, not shown as zeros, and rows on partial days carry "
        "is_partial=true. Use check_recovery to judge a single day against the user's baseline."
    ),
}

DATE_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
Metric = Literal[
    "steps",
    "distance_km",
    "active_kcal",
    "resting_hr_bpm",
    "hrv_ms",
    "hrv_deep_rmssd_ms",
    "spo2_avg_pct",
    "resp_rate_brpm",
    "sleep_temp_vs_baseline_c",
    "vo2max",
    "azm_points",
    "sedentary_min",
    "weight_kg",
    "asleep_h",
    "time_in_bed_min",
    "sleep_efficiency_pct",
    "sleep_deep_min",
    "sleep_rem_min",
    "sleep_light_min",
    "sleep_awake_min",
    "sleep_latency_min",
]


def _day_param(description: str) -> object:
    return Field(pattern=DATE_PATTERN, description=description)


RecoveryDate = Annotated[
    str | None,
    _day_param(
        "The morning to check, as YYYY-MM-DD. Omit it for the latest day that has resting "
        "heart rate or HRV."
    ),
]
WeekOf = Annotated[
    str | None,
    _day_param(
        "Any date in the last week to show, as YYYY-MM-DD; weeks run Monday to Sunday. Omit it "
        "for the week of the latest day in the data."
    ),
]
Weeks = Annotated[
    int,
    Field(
        ge=2,
        le=8,
        description=(
            "How many weeks to show, ending with the week of week_of. 2 compares this week "
            "with last week."
        ),
    ),
]
RunsStart = Annotated[
    str | None,
    _day_param("First day, inclusive. Omit it to start from the first day in the data."),
]
EndDate = Annotated[
    str | None, _day_param("Last day, inclusive. Omit it to end on the last day in the data.")
]
MinDistance = Annotated[
    float | None, Field(ge=0, description="Only runs at least this long, e.g. 9 for long runs.")
]
AutoDetected = Annotated[
    bool,
    Field(
        description=(
            "Also include runs the watch detected on its own (not started by the user). They "
            "often lack GPS and splits."
        )
    ),
]
WithSplits = Annotated[
    bool,
    Field(
        description=(
            "Add per-km splits (pace and heart rate per km). Returns at most 10 runs when true."
        )
    ),
]
Limit = Annotated[
    int,
    Field(
        ge=1,
        le=50,
        description="Maximum runs returned; the most recent matches are kept.",
    ),
]
Metrics = Annotated[
    list[Metric],
    Field(
        min_length=1,
        max_length=6,
        description='The metrics to return, e.g. ["resting_hr_bpm", "hrv_ms", "asleep_h"].',
    ),
]
TrendStart = Annotated[
    str | None,
    _day_param("First day, inclusive. Omit it for the 28 days ending on end_date."),
]
GroupBy = Annotated[
    Literal["day", "week"],
    Field(
        description=("day: one row per day with data (at most 120). week: Monday-to-Sunday means.")
    ),
]

SCHEMA_PREFACE = """\
# google-health: conventions

- Dates are local calendar dates (Europe/Berlin) as YYYY-MM-DD; ranges are inclusive.
- Units are in field names (_km, _bpm, _ms, _min, _h, _pct, _s). Ratios from the CSVs
  (hard_share, 0..1) are returned as percentages (hard_share_pct).
- Every pace appears twice: <x>_pace_per_km as "m:ss" and <x>_pace_s_per_km as whole
  seconds. The CSVs store pace_min_km as decimal minutes; the tools never return those.
- Missing is null, never 0. Days without any data are listed in missing_days.
- The last 3 days before the last fetch are partial (is_partial) and can still change.
- Active Zone Minutes count double in the vigorous and peak zones: points, not minutes.

The tools read the tables below (notes.csv is written by hand).

"""

REVIEW_STEPS = """\
1. Call get_data_status and tell me which days of that week are final and which are partial
   or missing.
2. Call compare_weeks with {compare}.
3. Call get_runs with {runs} to see each run and my notes.
4. Call check_recovery for the last day of that week that has data.

Then write the review in exactly this shape, as bullets and without tables or headings:
- Data: one sentence on which days are final, partial or missing and how current the data is.
- Volume: at most 2 bullets on distance and the long run against last week.
- Intensity: at most 2 bullets on hard share and run heart rate.
- Recovery: at most 2 bullets on resting heart rate, HRV and sleep against my baseline,
  including each day in outlier_days with its values.
- Flags: at most 2 bullets on missing or partial days and pain in my notes.
- Next week: one or two options, one line each.

Give numbers with units and dates and do not give medical advice. Stay under 250 words in
total: leave out detail rather than go over."""


# -- inputs and errors ---------------------------------------------------------------------


def parse_day(name: str, text: str | None) -> date | None:
    """An optional date parameter (the schema has checked its YYYY-MM-DD shape)."""
    return None if text is None else real_day(name, text)


def real_day(name: str, text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ToolError(
            f"{name} '{text}' is not a real date; use YYYY-MM-DD, e.g. 2026-10-05."
        ) from None


def check_order(start: date | None, end: date | None) -> None:
    if start is not None and end is not None and start > end:
        raise ToolError(f"start_date {start} is after end_date {end}; swap them.")


def answer(data: HealthData, pull: AutoPull, compute: Callable[[PullReport], T]) -> T:
    """compute(), with every expected failure turned into a message the model can act on.

    Auto-pull runs first, so the call reads what the pull brought; it never raises.
    """
    report = pull.refresh()
    if not data.derived_dir.is_dir():
        log.warning("the derived data folder %s is not a readable folder", data.derived_dir)
        raise ToolError(FOLDER_UNREADABLE)
    try:
        return compute(report)
    except QueryError as err:
        raise ToolError(str(err)) from None
    except FileNotFoundError as err:
        missing = Path(str(err.filename or "")).name
        log.warning("derived data file missing: %s", err.filename)
        if not missing.endswith(".csv"):
            raise ToolError(FOLDER_UNREADABLE) from None
        raise ToolError(TABLE_MISSING.format(name=missing)) from None
    except OSError as err:
        log.warning("derived data cannot be read: %s (%s)", err.filename, type(err).__name__)
        raise ToolError(FOLDER_UNREADABLE) from None
    except ValueError as err:
        parts = READER_ERROR.match(str(err))
        if parts is None:
            raise  # a bug, not the data: the SDK reports it without details
        if parts["name"] == f"{NOTES.name}.csv":
            raise ToolError(
                NOTES_MALFORMED.format(problem=parts["problem"], header=",".join(NOTES.names))
            ) from None
        raise ToolError(TABLE_MALFORMED.format(**parts.groupdict())) from None


# -- the server ----------------------------------------------------------------------------


def weekly_review_text(week_of: str | None) -> str:
    """The weekly_review prompt: the week of week_of, or the latest week in the data."""
    if week_of is None:
        intro = "Review my latest training week using the google-health tools, in under 250 words."
        return (
            intro
            + "\n"
            + (
                REVIEW_STEPS.replace("that week", "the latest week").format(
                    compare="weeks=2 and without week_of; its last week is the one to review",
                    runs="start_date and end_date set to that week's Monday and Sunday",
                )
            )
        )
    day = real_day("week_of", week_of)
    monday = day - timedelta(days=day.weekday())
    sunday = monday + timedelta(days=6)
    intro = (
        f"Review my training week of {monday} to {sunday} using the google-health tools, "
        "in under 250 words."
    )
    return (
        intro
        + "\n"
        + (
            REVIEW_STEPS.format(
                compare=f"week_of={monday} and weeks=2",
                runs=f"start_date={monday} and end_date={sunday}",
            )
        )
    )


def build_server(data: HealthData, pull: AutoPull | None = None) -> MCPServer:
    """The google-health server over ``data``; the caller picks the transport.

    ``pull`` refreshes the data repo before each tool call; None is auto-pull off.
    """
    server = MCPServer(NAME, instructions=INSTRUCTIONS, log_level="WARNING")
    puller = pull if pull is not None else AutoPull(data.derived_dir, None)

    @server.tool(annotations=READ_ONLY, description=DESCRIPTIONS["get_data_status"])
    def get_data_status() -> DataStatusOut:
        return answer(data, puller, lambda r: responses.data_status(insights.data_status(data), r))

    @server.tool(annotations=READ_ONLY, description=DESCRIPTIONS["check_recovery"])
    def check_recovery(date: RecoveryDate = None) -> RecoveryOut:
        day = parse_day("date", date)
        return answer(data, puller, lambda r: responses.recovery(insights.recovery(data, day), r))

    @server.tool(annotations=READ_ONLY, description=DESCRIPTIONS["compare_weeks"])
    def compare_weeks(week_of: WeekOf = None, weeks: Weeks = 2) -> WeekComparisonOut:
        anchor = parse_day("week_of", week_of)
        return answer(
            data,
            puller,
            lambda r: responses.week_comparison(insights.compare_weeks(data, anchor, weeks), r),
        )

    @server.tool(annotations=READ_ONLY, description=DESCRIPTIONS["get_runs"])
    def get_runs(
        start_date: RunsStart = None,
        end_date: EndDate = None,
        min_distance_km: MinDistance = None,
        include_auto_detected: AutoDetected = False,
        include_splits: WithSplits = False,
        limit: Limit = 20,
    ) -> RunListOut:
        start, end = parse_day("start_date", start_date), parse_day("end_date", end_date)
        check_order(start, end)
        return answer(
            data,
            puller,
            lambda r: responses.run_list(
                insights.runs(
                    data,
                    start,
                    end,
                    min_distance_km,
                    include_auto_detected,
                    limit,
                    include_splits,
                ),
                include_splits,
                r,
            ),
        )

    @server.tool(annotations=READ_ONLY, description=DESCRIPTIONS["get_trend"])
    def get_trend(
        metrics: Metrics,
        start_date: TrendStart = None,
        end_date: EndDate = None,
        group_by: GroupBy = "day",
    ) -> TrendOut:
        start, end = parse_day("start_date", start_date), parse_day("end_date", end_date)
        check_order(start, end)
        return answer(
            data,
            puller,
            lambda r: responses.trend(insights.trend(data, metrics, start, end, group_by), r),
        )

    @server.resource("health://schema", mime_type="text/markdown")
    def schema() -> str:
        """Every derived table and column with its unit and meaning, after the conventions."""
        return SCHEMA_PREFACE + schema_markdown()

    @server.resource("health://status", mime_type="application/json")
    def status() -> str:
        """The same JSON as get_data_status."""
        return json.dumps(get_data_status(), indent=2)

    @server.prompt()
    def weekly_review(week_of: str | None = None) -> str:
        """Review a training week (week_of: any date in it, YYYY-MM-DD; default the latest)."""
        return weekly_review_text(week_of)

    return server


def warn_if_unreadable(derived: Path) -> None:
    """At start: the server still starts, and the path goes to the stderr log only."""
    if not derived.is_dir():
        log.warning(
            "the derived data folder %s is not a readable folder; every tool will report it",
            derived,
        )


def run_stdio(derived: Path, meta: Path | None, pull_every: timedelta | None = None) -> None:
    """The entry point of ``python -m google_health_claude mcp``: serve over stdio.

    ``pull_every`` is auto-pull's interval; None leaves it off.
    """
    server = build_server(HealthData(derived, meta), AutoPull(derived, pull_every))
    warn_if_unreadable(derived)
    server.run("stdio")
