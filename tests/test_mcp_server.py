"""The MCP server in memory: the SDK's Client talks to build_server() on the golden data.

The example test parses every ``<!-- example: <tool> <json args> -->`` block of
docs/mcp-spec.md and compares it with the tool's structuredContent, so the spec
cannot drift from the code. Values are invented (tests/golden, demo seed 1).
"""

from __future__ import annotations

import builtins
import csv
import io
import json
import logging
import re
import shutil
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from google_health_claude.cli import COMMANDS, MCP_INSTALL_HINT, build_parser, main
from google_health_claude.derive.output import csv_text
from google_health_claude.derive.schema import DAILY, QUALITY, TABLES
from google_health_claude.mcp_server import build_server
from google_health_claude.mcp_server import server as server_module
from google_health_claude.mcp_server.responses import pace_seconds, pace_text, percent
from google_health_claude.query import HealthData, insights

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"
EXPECTED, META = GOLDEN / "expected", GOLDEN / "raw" / "_meta.json"
SPEC = ROOT / "docs" / "mcp-spec.md"
TOOLS = {"get_data_status", "check_recovery", "compare_weeks", "get_runs", "get_trend"}
EXAMPLE = re.compile(r"<!-- example: (\w+) (\{.*?\}) -->\n```json\n(.*?)\n```", re.DOTALL)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client() -> AsyncIterator[Client]:
    async with Client(build_server(HealthData(EXPECTED, META))) as connected:
        yield connected


async def call(client: Client, tool: str, **arguments: Any) -> CallToolResult:
    return await client.call_tool(tool, arguments)


async def ok(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await call(client, tool, **arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    text = result.content[0]
    assert json.loads(getattr(text, "text", "")) == result.structured_content  # same JSON twice
    return result.structured_content


def error_text(result: CallToolResult) -> str:
    assert result.is_error and result.structured_content is None
    (content,) = result.content
    return str(getattr(content, "text", ""))


def tool_error(result: CallToolResult, tool: str) -> str:
    """The message of a ToolError; the SDK puts 'Error executing tool <name>: ' before it."""
    text = error_text(result)
    prefix = f"Error executing tool {tool}: "
    assert text.startswith(prefix), text
    return text[len(prefix) :]


def server_over(folder: Path, meta: Path | None = META) -> Client:
    return Client(build_server(HealthData(folder, meta)))


def copy_golden(tmp_path: Path) -> Path:
    return Path(shutil.copytree(EXPECTED, tmp_path / "derived"))


# -- the tool list ---------------------------------------------------------------------------


async def test_the_five_tools_are_read_only_and_described(client: Client) -> None:
    tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == TOOLS
    for name, tool in tools.items():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.open_world_hint is False
        description = tool.description or ""
        assert description.count(". ") + 1 >= 4, name  # at least four sentences
        assert any(other in description for other in TOOLS - {name}), name
        assert tool.output_schema is not None and tool.output_schema["type"] == "object"


def date_patterns(schema: dict[str, Any]) -> dict[str, str]:
    """Each date parameter's pattern (an optional string is anyOf [string, null])."""
    found = {}
    for name, prop in schema["properties"].items():
        for option in prop.get("anyOf", [prop]):
            if "pattern" in option:
                found[name] = option["pattern"]
    return found


async def test_parameters_have_the_schema_of_the_spec(client: Client) -> None:
    tools = {t.name: t.input_schema for t in (await client.list_tools()).tools}
    pattern = r"^\d{4}-\d{2}-\d{2}$"
    assert date_patterns(tools["check_recovery"]) == {"date": pattern}
    assert date_patterns(tools["compare_weeks"]) == {"week_of": pattern}
    for name in ("get_runs", "get_trend"):
        assert date_patterns(tools[name]) == {"start_date": pattern, "end_date": pattern}
    assert tools["get_data_status"]["properties"] == {}
    weeks = tools["compare_weeks"]["properties"]["weeks"]
    assert (weeks["minimum"], weeks["maximum"], weeks["default"]) == (2, 8, 2)
    limit = tools["get_runs"]["properties"]["limit"]
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 50, 20)
    metrics = tools["get_trend"]["properties"]["metrics"]
    assert (metrics["minItems"], metrics["maxItems"]) == (1, 6)
    assert tuple(metrics["items"]["enum"]) == insights.METRICS
    assert tools["get_trend"]["required"] == ["metrics"]
    assert tools["get_trend"]["properties"]["group_by"]["enum"] == ["day", "week"]


async def test_instructions_are_sent_at_initialize(client: Client) -> None:
    assert client.instructions == server_module.INSTRUCTIONS
    instructions = client.instructions or ""
    assert "health://schema" in instructions
    # Found in the headless checks of section 10.5: stale data and naming illnesses.
    assert (
        "New data arrives through a scheduled job; if it looks stale, tell the user to run git "
        "pull in the data repo, not to sync the Fitbit app."
    ) in instructions
    assert (
        "Do not name possible illnesses or diagnoses. Say which signals differ from the user's "
        "baseline and from what training load explains, suggest the user note how they feel, "
        "and suggest seeing a doctor if they feel unwell."
    ) in instructions


async def test_get_runs_explains_what_a_best_run_is(client: Client) -> None:
    (tool,) = [t for t in (await client.list_tools()).tools if t.name == "get_runs"]
    assert (
        "best_run_<n>k is the fastest whole run of at least n km, not a time over exactly n km."
    ) in (tool.description or "")


def quote_after(text: str, marker: str) -> str:
    """The '>' blockquote after the first line containing ``marker``, joined into one line."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if marker in line)
    quoted: list[str] = []
    for line in lines[start + 1 :]:
        stripped = line.strip()
        if stripped.startswith(">"):
            quoted.append(stripped[1:].strip())
        elif quoted:
            break
    return " ".join(quoted)


def test_the_spec_quotes_the_instructions_and_descriptions_word_for_word() -> None:
    spec = SPEC.read_text(encoding="utf-8")
    assert quote_after(spec, "Server `instructions`") == server_module.INSTRUCTIONS
    sections = spec.split("\n### 5.")[1:]  # one per tool, 5.1 to 5.5
    assert len(sections) == len(server_module.DESCRIPTIONS) == 5
    for section in sections:
        tool = section.split("`")[1]
        assert quote_after(section, "Description:") == server_module.DESCRIPTIONS[tool], tool


# -- the examples of docs/mcp-spec.md -------------------------------------------------------


def spec_examples() -> list[tuple[str, dict[str, Any], Any]]:
    found = [
        (tool, json.loads(args), json.loads(body))
        for tool, args, body in EXAMPLE.findall(SPEC.read_text(encoding="utf-8"))
    ]
    return found


def test_the_spec_has_an_example_for_every_tool() -> None:
    assert {tool for tool, _, _ in spec_examples()} == TOOLS
    blocks = re.findall(r"^<!-- example:", SPEC.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(spec_examples()) == len(blocks) == 6  # none is skipped by a parse mismatch


@pytest.mark.parametrize(
    ("tool", "arguments", "expected"),
    spec_examples(),
    ids=[f"{tool}-{i}" for i, (tool, _, _) in enumerate(spec_examples())],
)
async def test_spec_example(
    client: Client, tool: str, arguments: dict[str, Any], expected: Any
) -> None:
    assert await ok(client, tool, **arguments) == expected  # 141 == 141.0, as the spec says


# -- one test per row of section 7 ---------------------------------------------------------


def test_cli_without_the_mcp_extra_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_import = builtins.__import__

    def no_mcp(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "mcp" or name.startswith("mcp.") or name == "mcp_server":
            raise ModuleNotFoundError("No module named 'mcp'", name="mcp")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_mcp)
    assert main(["mcp", "--derived", str(EXPECTED)]) == 2
    assert capsys.readouterr().err == MCP_INSTALL_HINT + "\n"
    assert MCP_INSTALL_HINT == (
        'the MCP server needs the optional dependencies: pip install -e ".[mcp]"'
    )


def test_cli_other_import_errors_are_not_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def broken(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "mcp_server":
            raise ModuleNotFoundError("No module named 'nothing'", name="nothing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(ModuleNotFoundError):
        main(["mcp", "--derived", str(EXPECTED)])


def test_cli_without_a_derived_folder_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("GHC_DERIVED_DIR", raising=False)
    assert main(["mcp"]) == 2
    err = capsys.readouterr().err
    assert "--derived" in err and "GHC_DERIVED_DIR" in err


def test_cli_flags_win_over_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple[Path, Path | None]] = []
    monkeypatch.setattr(server_module, "run_stdio", lambda d, m, _p: started.append((d, m)))
    monkeypatch.setattr("google_health_claude.mcp_server.run_stdio", server_module.run_stdio)
    monkeypatch.setenv("GHC_DERIVED_DIR", "from-env")
    monkeypatch.setenv("GHC_META_PATH", "meta-from-env.json")
    assert main(["mcp"]) == 0
    assert main(["mcp", "--derived", "flag", "--meta", "m.json"]) == 0
    monkeypatch.delenv("GHC_META_PATH")
    assert main(["mcp"]) == 0
    assert started == [
        (Path("from-env"), Path("meta-from-env.json")),
        (Path("flag"), Path("m.json")),
        (Path("from-env"), None),
    ]


@pytest.mark.parametrize(
    ("argv", "env", "minutes"),
    [
        ([], {}, None),  # off by default
        ([], {"GHC_AUTO_PULL": "0"}, None),
        ([], {"GHC_AUTO_PULL": ""}, None),
        ([], {"GHC_AUTO_PULL": "1"}, 30),
        ([], {"GHC_AUTO_PULL": "1", "GHC_PULL_INTERVAL_MIN": "10"}, 10),
        (["--auto-pull"], {}, 30),
        (["--auto-pull", "--pull-interval", "5"], {"GHC_PULL_INTERVAL_MIN": "10"}, 5),
        (["--auto-pull"], {"GHC_AUTO_PULL": "yes"}, 30),  # the flag wins
        (["--pull-interval", "5"], {}, None),  # an interval alone does not switch it on
    ],
)
def test_cli_auto_pull_settings(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], env: dict[str, str], minutes: int | None
) -> None:
    started: list[timedelta | None] = []
    monkeypatch.setattr(server_module, "run_stdio", lambda _d, _m, p: started.append(p))
    monkeypatch.setattr("google_health_claude.mcp_server.run_stdio", server_module.run_stdio)
    for name in ("GHC_AUTO_PULL", "GHC_PULL_INTERVAL_MIN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert main(["mcp", "--derived", "d", *argv]) == 0
    assert started == [None if minutes is None else timedelta(minutes=minutes)]


@pytest.mark.parametrize(
    ("argv", "env", "named"),
    [
        ([], {"GHC_AUTO_PULL": "yes"}, "GHC_AUTO_PULL must be 1 (on) or 0 (off)"),
        ([], {"GHC_AUTO_PULL": "1", "GHC_PULL_INTERVAL_MIN": "half an hour"}, "at least 1"),
        (["--auto-pull", "--pull-interval", "0"], {}, "GHC_PULL_INTERVAL_MIN"),
    ],
)
def test_cli_bad_auto_pull_settings_exit_2(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    env: dict[str, str],
    named: str,
) -> None:
    monkeypatch.setattr(server_module, "run_stdio", lambda *_: pytest.fail("started"))
    monkeypatch.setattr("google_health_claude.mcp_server.run_stdio", server_module.run_stdio)
    for name in ("GHC_AUTO_PULL", "GHC_PULL_INTERVAL_MIN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert main(["mcp", "--derived", "d", *argv]) == 2
    assert named in capsys.readouterr().err


def test_run_stdio_starts_even_without_the_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    transports: list[str] = []
    monkeypatch.setattr(
        "mcp.server.MCPServer.run", lambda self, transport: transports.append(transport)
    )
    with caplog.at_level(logging.WARNING):
        server_module.run_stdio(tmp_path / "absent", None)
    assert transports == ["stdio"]
    assert str(tmp_path / "absent") in caplog.text  # the path goes to the log only


async def test_an_unreadable_folder(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    absent = tmp_path / "absent"
    async with server_over(absent) as missing:
        for tool, args in (("get_data_status", {}), ("get_trend", {"metrics": ["hrv_ms"]})):
            message = tool_error(await call(missing, tool, **args), tool)
            assert message == server_module.FOLDER_UNREADABLE
            assert str(tmp_path) not in message
    assert str(absent) in caplog.text


async def test_a_folder_that_fails_while_reading(
    monkeypatch: pytest.MonkeyPatch, client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    def denied(_h: HealthData) -> None:
        raise PermissionError(13, "Permission denied", "C:/private/derived/daily.csv")

    monkeypatch.setattr(insights, "data_status", denied)
    message = tool_error(await call(client, "get_data_status"), "get_data_status")
    assert message == server_module.FOLDER_UNREADABLE and "private" not in message
    assert "C:/private/derived/daily.csv" in caplog.text


async def test_a_missing_table(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    (folder / "daily.csv").unlink()
    async with server_over(folder) as broken:
        message = tool_error(await call(broken, "check_recovery"), "check_recovery")
    assert message == (
        "The derived data is incomplete: daily.csv is missing. Tell the user to pull the data "
        "repo again; the daily workflow writes all tables together."
    )


async def test_a_missing_file_that_is_not_a_table(
    monkeypatch: pytest.MonkeyPatch, client: Client
) -> None:
    def gone(_h: HealthData) -> None:
        raise FileNotFoundError(2, "No such file or directory", None)

    monkeypatch.setattr(insights, "data_status", gone)
    message = tool_error(await call(client, "get_data_status"), "get_data_status")
    assert message == server_module.FOLDER_UNREADABLE


async def test_missing_notes_is_a_caveat(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    (folder / "notes.csv").unlink()
    async with server_over(folder) as no_notes:
        runs = await ok(no_notes, "get_runs", start_date="2026-10-25")
        recovery = await ok(no_notes, "check_recovery", date="2026-10-20")
    for answer in (runs, recovery):
        assert "notes.csv not found; no notes available." in answer["caveats"]
    assert recovery["notes"] == [] and runs["runs"][0]["notes"] == []


async def test_a_malformed_csv(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    rows = list(csv.reader(io.StringIO((folder / "daily.csv").read_text(encoding="utf-8"))))
    column = rows[0].index("resting_hr_bpm")
    rows[11][column] = "secret-77"  # row 12 of the file
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    (folder / "daily.csv").write_text(out.getvalue(), encoding="utf-8", newline="")
    async with server_over(folder) as broken:
        message = tool_error(await call(broken, "get_data_status"), "get_data_status")
    assert message == (
        "daily.csv could not be read (row 12: resting_hr_bpm is not a valid REAL). The files "
        "may be mid-update after a git pull: retry once; if it persists, tell the user to "
        "re-run derive."
    )
    assert "secret" not in message


async def test_meta_missing_or_unreadable_is_a_caveat(tmp_path: Path) -> None:
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    for meta in (None, tmp_path / "absent.json", tmp_path / "bad.json"):
        async with server_over(EXPECTED, meta) as no_meta:
            status = await ok(no_meta, "get_data_status")
            trend = await ok(no_meta, "get_trend", metrics=["hrv_ms"])
        assert status["last_fetch_utc"] is None
        assert trend["data_freshness"]["last_fetch_utc"] is None
        for answer in (status, trend):
            assert answer["caveats"][-1] == "Last fetch time unknown (_meta.json not available)."


@pytest.mark.parametrize(
    ("tool", "arguments", "problem"),
    [
        ("check_recovery", {"date": "20.10.2026"}, "String should match pattern"),
        ("get_runs", {"start_date": "2026-10"}, "String should match pattern"),
        ("get_trend", {"metrics": ["pulse"]}, "Input should be"),
        ("get_trend", {"metrics": ["steps"] * 7}, "at most 6 items"),
        ("get_trend", {"metrics": []}, "at least 1 item"),
        ("get_trend", {}, "Field required"),
        ("compare_weeks", {"weeks": 9}, "less than or equal to 8"),
        ("compare_weeks", {"weeks": 1}, "greater than or equal to 2"),
        ("get_runs", {"limit": 51}, "less than or equal to 50"),
        ("get_runs", {"min_distance_km": -1}, "greater than or equal to 0"),
        ("get_trend", {"metrics": ["steps"], "group_by": "month"}, "Input should be"),
    ],
)
async def test_the_schema_rejects_bad_arguments(
    client: Client, tool: str, arguments: dict[str, Any], problem: str
) -> None:
    text = error_text(await call(client, tool, **arguments))
    assert text.startswith(f"Error executing tool {tool}: ") and "validation error" in text
    assert problem in text


@pytest.mark.parametrize(
    ("tool", "arguments", "name"),
    [
        ("check_recovery", {"date": "2026-02-30"}, "date"),
        ("compare_weeks", {"week_of": "2026-13-01"}, "week_of"),
        ("get_runs", {"start_date": "2026-02-30"}, "start_date"),
        ("get_trend", {"metrics": ["hrv_ms"], "end_date": "2026-04-31"}, "end_date"),
    ],
)
async def test_an_impossible_date(
    client: Client, tool: str, arguments: dict[str, Any], name: str
) -> None:
    value = next(v for k, v in arguments.items() if k == name)
    message = tool_error(await call(client, tool, **arguments), tool)
    assert message == f"{name} '{value}' is not a real date; use YYYY-MM-DD, e.g. 2026-10-05."


@pytest.mark.parametrize("tool", ["get_runs", "get_trend"])
async def test_start_after_end(client: Client, tool: str) -> None:
    arguments: dict[str, Any] = {"start_date": "2026-10-20", "end_date": "2026-10-10"}
    if tool == "get_trend":
        arguments["metrics"] = ["hrv_ms"]
    message = tool_error(await call(client, tool, **arguments), tool)
    assert message == "start_date 2026-10-20 is after end_date 2026-10-10; swap them."


async def test_get_trend_starting_after_the_data(client: Client) -> None:
    # Without end_date the end is the last day in the data (2026-10-26), so check_order
    # cannot see the problem; the model must still get a message it can act on.
    result = await call(client, "get_trend", metrics=["hrv_ms"], start_date="2026-11-20")
    assert tool_error(result, "get_trend") == (
        "start_date 2026-11-20 is after the last day in the data, 2026-10-26. Use an earlier "
        "start_date, or tell the user the data has not been fetched yet."
    )


NOTES_HEADER = "date,rpe_1_10,feeling,pain,shoes,other\r\n"


async def test_notes_saved_with_a_byte_order_mark_are_read(tmp_path: Path) -> None:
    # Excel's "CSV UTF-8" puts a BOM before the header.
    folder = copy_golden(tmp_path)
    notes = NOTES_HEADER + "2026-10-20,6,heavy legs,,,\r\n"
    (folder / "notes.csv").write_bytes(b"\xef\xbb\xbf" + notes.encode("utf-8"))
    async with server_over(folder) as bom:
        answer = await ok(bom, "check_recovery", date="2026-10-20")
    assert [n["feeling"] for n in answer["notes"]] == ["heavy legs"]


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        # Excel's plain "CSV" on a German Windows writes cp1252: ü is not UTF-8.
        ((NOTES_HEADER + "2026-10-20,6,müde,,,\r\n").encode("cp1252"), "not valid UTF-8 text"),
        (b"Date;RPE;Feeling\r\n2026-10-20;6;ok\r\n", "header does not match the schema"),
    ],
)
async def test_unreadable_notes_say_to_fix_the_file_not_to_rerun_derive(
    tmp_path: Path, content: bytes, problem: str
) -> None:
    folder = copy_golden(tmp_path)
    (folder / "notes.csv").write_bytes(content)
    async with server_over(folder) as broken:
        result = await call(broken, "check_recovery", date="2026-10-20")
    assert tool_error(result, "check_recovery") == (
        f"notes.csv could not be read ({problem}). The user writes it by hand and derive never "
        "rewrites it: tell the user to fix it (save it as CSV UTF-8, with the header row "
        "date,rpe_1_10,feeling,pain,shoes,other and the same number of cells in every row)."
    )


async def test_a_range_without_data(client: Client) -> None:
    no_data = "No data between 2026-11-01 and 2026-11-07; the data covers 2026-10-05 to 2026-10-26."
    runs = await ok(client, "get_runs", start_date="2026-11-01", end_date="2026-11-07")
    assert runs["runs"] == [] and runs["caveats"] == [no_data]
    assert runs["summary"] == {
        "runs_matched": 0,
        "runs_returned": 0,
        "total_km": None,
        "longest_km": None,
        "longest_date": None,
    }
    trend = await ok(
        client, "get_trend", metrics=["hrv_ms"], start_date="2026-11-01", end_date="2026-11-07"
    )
    assert trend["rows"] == [] and trend["caveats"] == [no_data]
    assert trend["stats"]["hrv_ms"]["n"] == 0 and trend["stats"]["hrv_ms"]["mean"] is None


async def test_a_range_partly_outside_the_data(client: Client) -> None:
    trend = await ok(
        client, "get_trend", metrics=["steps"], start_date="2026-09-01", end_date="2026-10-06"
    )
    assert trend["caveats"] == [
        "The data starts on 2026-10-05; earlier days are unknown, not zero."
    ]
    assert [r["date"] for r in trend["rows"]] == ["2026-10-05", "2026-10-06"]


@pytest.mark.parametrize(
    ("day", "message"),
    [
        (
            "2026-10-21",
            "No data for 2026-10-21 (a day with no data at all). Nearest days with data: "
            "2026-10-20 and 2026-10-22.",
        ),
        (
            "2026-11-02",
            "No data for 2026-11-02: the data ends on 2026-10-26 (final through 2026-10-23). "
            "Call check_recovery without a date for the latest day, or tell the user the data "
            "has not been fetched yet.",
        ),
    ],
)
async def test_check_recovery_on_a_day_without_data(client: Client, day: str, message: str) -> None:
    assert tool_error(await call(client, "check_recovery", date=day), "check_recovery") == message


async def test_check_recovery_on_a_day_without_resting_hr_or_hrv(client: Client) -> None:
    answer = await ok(client, "check_recovery", date="2026-10-26")
    assert answer["signals"]["resting_hr_bpm"]["value"] is None and answer["sleep"] is None
    assert any(
        c.startswith("No value on 2026-10-26 for resting_hr_bpm, hrv_ms") for c in answer["caveats"]
    )


async def test_get_trend_by_day_is_capped_at_120_rows(tmp_path: Path) -> None:
    folder = tmp_path / "long"
    folder.mkdir()
    for table in TABLES:
        if table.csv:
            (folder / f"{table.name}.csv").write_text(csv_text(table, []), encoding="utf-8")
    days = [f"2026-{m:02d}-{d:02d}" for m in range(1, 6) for d in range(1, 29)]  # 140 days
    daily = [{"date": x, "steps": 5000} for x in days]
    quality = [{"date": x, "is_partial": False} for x in days]
    (folder / "daily.csv").write_text(csv_text(DAILY, daily), encoding="utf-8")
    (folder / "quality.csv").write_text(csv_text(QUALITY, quality), encoding="utf-8")
    async with server_over(folder, None) as long:
        result = await call(
            long, "get_trend", metrics=["steps"], start_date="2026-01-01", end_date="2026-05-28"
        )
        weeks = await ok(
            long,
            "get_trend",
            metrics=["steps"],
            start_date="2026-01-01",
            end_date="2026-05-28",
            group_by="week",
        )
    assert tool_error(result, "get_trend") == (
        "This range has 140 days with data; group_by='day' returns at most 120. Use "
        "group_by='week', or narrow the range."
    )
    assert sum(r["days_with_data"] for r in weeks["rows"]) == 140


async def test_an_unexpected_exception_shows_no_details(
    monkeypatch: pytest.MonkeyPatch, client: Client
) -> None:
    def bug(_h: HealthData, *_args: object) -> None:
        raise RuntimeError("internal detail 77.7")

    monkeypatch.setattr(insights, "recovery", bug)
    assert error_text(await call(client, "check_recovery")) == "Error executing tool check_recovery"
    monkeypatch.setattr(insights, "data_status", lambda _h: (_ for _ in ()).throw(ValueError("x")))
    assert (
        error_text(await call(client, "get_data_status")) == "Error executing tool get_data_status"
    )


# -- more of each tool ---------------------------------------------------------------------


async def test_check_recovery_defaults_to_the_latest_day(client: Client) -> None:
    answer = await ok(client, "check_recovery")
    assert (answer["date"], answer["date_was_defaulted"], answer["is_partial"]) == (
        "2026-10-25",
        True,
        True,
    )
    assert answer["caveats"][0] == "2026-10-25 is partial; its values can still change."


async def test_get_runs_with_splits(client: Client) -> None:
    answer = await ok(
        client, "get_runs", start_date="2026-10-25", end_date="2026-10-25", include_splits=True
    )
    (run,) = answer["runs"]
    assert "splits_count" not in run and len(run["splits"]) == 14
    assert run["splits"][:2] == [  # the excerpt in docs/mcp-spec.md section 5.4
        {"km_no": 1, "distance_km": 1, "duration_s": 419, "pace_per_km": "6:59",
         "pace_s_per_km": 419, "avg_hr_bpm": 134.251, "max_hr_bpm": 140},
        {"km_no": 2, "distance_km": 1.002, "duration_s": 417, "pace_per_km": "6:56",
         "pace_s_per_km": 416, "avg_hr_bpm": 139.329, "max_hr_bpm": 142},
    ]  # fmt: skip
    plain = await ok(client, "get_runs", start_date="2026-10-25", end_date="2026-10-25")
    assert plain["runs"][0]["splits_count"] == 14 and "splits" not in plain["runs"][0]


async def test_get_runs_carry_notes_and_auto_detected_runs_on_request(tmp_path: Path) -> None:
    folder = copy_golden(tmp_path)
    (folder / "notes.csv").write_text(
        "date,rpe_1_10,feeling,pain,shoes,other\n2026-10-22,4,easy,,Shoe A,\n", encoding="utf-8"
    )
    text = (folder / "workouts.csv").read_text(encoding="utf-8")
    line = next(x for x in text.splitlines() if x.startswith("run-20261022,"))
    changed = line.replace("ACTIVELY_MEASURED,true", "PASSIVELY_MEASURED,false")
    (folder / "workouts.csv").write_text(text.replace(line, changed), encoding="utf-8")
    async with server_over(folder) as data:
        default = await ok(data, "get_runs", start_date="2026-10-22", end_date="2026-10-22")
        auto = await ok(
            data,
            "get_runs",
            start_date="2026-10-22",
            end_date="2026-10-22",
            include_auto_detected=True,
        )
    assert default["runs"] == [] and default["summary"]["total_km"] == 0
    (run,) = auto["runs"]
    assert run["is_training"] is False
    assert run["notes"] == [
        {"date": "2026-10-22", "rpe_1_10": "4", "feeling": "easy", "pain": None,
         "shoes": "Shoe A", "other": None}
    ]  # fmt: skip


async def test_compare_weeks_defaults_to_the_latest_week(client: Client) -> None:
    answer = await ok(client, "compare_weeks")
    assert [w["week_start"] for w in answer["weeks"]] == ["2026-10-19", "2026-10-26"]
    assert answer["weeks"][1]["change_vs_previous"]["long_run_km"] is None


async def test_the_weekly_trend_matches_weekly_csv(client: Client) -> None:
    trend = await ok(
        client, "get_trend", metrics=["resting_hr_bpm", "hrv_ms"], group_by="week",
        start_date="2026-10-05", end_date="2026-10-26",
    )  # fmt: skip
    weekly = {w.week_start: w for w in HealthData(EXPECTED).weekly()}
    for row in trend["rows"]:
        assert row["resting_hr_bpm"] == weekly[row["week_start"]].resting_hr_avg_bpm
        assert row["hrv_ms"] == weekly[row["week_start"]].hrv_avg_ms


# -- resources and the prompt -----------------------------------------------------------------


async def test_the_resources(client: Client) -> None:
    listed = {str(r.uri): r.mime_type for r in (await client.list_resources()).resources}
    assert listed == {"health://schema": "text/markdown", "health://status": "application/json"}
    (schema,) = (await client.read_resource("health://schema")).contents
    text = getattr(schema, "text", "")
    assert text.startswith("# google-health: conventions")
    for table in (*TABLES, "notes"):
        assert f"## {getattr(table, 'name', table)} (" in text
    (status,) = (await client.read_resource("health://status")).contents
    assert json.loads(getattr(status, "text", "")) == await ok(client, "get_data_status")


async def test_the_weekly_review_prompt(client: Client) -> None:
    (message,) = (await client.get_prompt("weekly_review", {"week_of": "2026-10-22"})).messages
    text = getattr(message.content, "text", "")
    assert message.role == "user"
    assert text.startswith(
        "Review my training week of 2026-10-19 to 2026-10-25 using the google-health tools, "
        "in under 250 words.\n"
        "1. Call get_data_status and tell me which days of that week are final"
    )
    assert "2. Call compare_weeks with week_of=2026-10-19 and weeks=2." in text
    assert "start_date=2026-10-19 and end_date=2026-10-25" in text
    assert "- Recovery: at most 2 bullets" in text and "outlier_days" in text
    assert text.endswith("Stay under 250 words in\ntotal: leave out detail rather than go over.")
    (latest,) = (await client.get_prompt("weekly_review", {})).messages
    latest_text = getattr(latest.content, "text", "")
    assert latest_text.startswith(
        "Review my latest training week using the google-health tools, in under 250 words.\n"
    )
    assert "compare_weeks with weeks=2 and without week_of" in latest_text
    assert "{" not in latest_text
    assert "4. Call check_recovery for the last day of the latest week that has data." in (
        latest_text
    )


# -- presentation ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("minutes", "seconds", "text"),
    [
        (6.772, 406, "6:46"),
        (5.999, 360, "6:00"),  # never "5:60"
        (7.825, 470, "7:50"),  # 469.5 rounds half up, not to even
        (6.475, 389, "6:29"),  # 388.5
        (5.0, 300, "5:00"),
        (12.5, 750, "12:30"),
        (None, None, None),
    ],
)
def test_pace(minutes: float | None, seconds: int | None, text: str | None) -> None:
    assert pace_seconds(minutes) == seconds and pace_text(seconds) == text
    if seconds is not None:
        assert type(pace_seconds(minutes)) is int


@pytest.mark.parametrize(
    ("share", "pct"), [(0.065, 6.5), (0.009, 0.9), (0.27, 27.0), (1, 100), (0, 0), (None, None)]
)
def test_percent(share: float | None, pct: float | None) -> None:
    assert percent(share) == pct


async def test_nothing_is_printed_to_stdout(
    client: Client, capfd: pytest.CaptureFixture[str]
) -> None:
    capfd.readouterr()
    await ok(client, "get_data_status")
    await ok(client, "check_recovery", date="2026-10-20")
    await ok(client, "compare_weeks")
    await ok(client, "get_runs", include_splits=True)
    await ok(client, "get_trend", metrics=["hrv_ms"])
    await call(client, "check_recovery", date="2026-10-21")  # an error, too
    assert capfd.readouterr().out == ""


# -- the CLI contract ------------------------------------------------------------------------


def test_the_mcp_subcommand_is_wired() -> None:
    assert "mcp" in COMMANDS
    args = build_parser().parse_args(["mcp", "--derived", "d", "--meta", "m.json"])
    assert (args.derived, args.meta) == (Path("d"), Path("m.json"))


def test_a_run_without_gps_has_no_facts_and_no_splits() -> None:
    import dataclasses

    from google_health_claude.mcp_server import responses

    selection = insights.runs(HealthData(EXPECTED, META), limit=1)
    no_gps = dataclasses.replace(selection.runs[0].run, facts=None, splits=())
    entry = dataclasses.replace(selection.runs[0], run=no_gps)
    (run,) = responses.run_list(dataclasses.replace(selection, runs=(entry,)), False)["runs"]
    assert (run["facts"], run["splits_count"]) == (None, 0)
