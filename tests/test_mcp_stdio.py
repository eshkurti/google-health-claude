"""A real client over stdio: the entry point as a subprocess, on the golden data.

This is the offline end-to-end check of docs/mcp-spec.md section 11.1: the SDK's
client starts ``python -m google_health_claude mcp`` and talks JSON-RPC over the
child's stdin and stdout, as Claude Desktop and Claude Code do.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import mcp.client.stdio as stdio
import pytest
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"
TOOLS = {"get_data_status", "check_recovery", "compare_weeks", "get_runs", "get_trend"}

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def child_environment() -> dict[str, str]:
    """PATH and (Windows) SYSTEMROOT, which Python needs there, and the source tree.

    The SDK passes the child only an allow-list of the parent's variables and merges
    this over it; these are named anyway, so the test does not rest on that list.
    """
    env = {"PYTHONPATH": str(ROOT / "src")}
    for name in ("PATH", "SYSTEMROOT"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


PARAMETERS = StdioServerParameters(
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
    env=child_environment(),
    cwd=str(ROOT),
)


@pytest.fixture
def process_watch(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Records the child process, and whether the client had to kill it on close.

    mcp's stdio client closes the child's stdin, waits 2 s for it to exit, then kills
    the process tree. Hooking its two private steps (pinned: mcp>=2.3,<3) shows which
    one ended the server.
    """
    seen: dict[str, list[Any]] = {"spawned": [], "killed": []}
    spawn, kill = stdio._create_platform_compatible_process, stdio._terminate_process_tree

    async def spawned(*args: Any, **kwargs: Any) -> Any:
        process = await spawn(*args, **kwargs)
        seen["spawned"].append(process)
        return process

    async def killed(process: Any) -> None:
        seen["killed"].append(process)
        await kill(process)

    monkeypatch.setattr(stdio, "_create_platform_compatible_process", spawned)
    monkeypatch.setattr(stdio, "_terminate_process_tree", killed)
    return seen


async def test_a_real_client_over_stdio(process_watch: dict[str, list[Any]]) -> None:
    async with Client(PARAMETERS, read_timeout_seconds=60) as client:
        assert client.server_info is not None and client.server_info.name == "google-health"
        assert "Europe/Berlin" in (client.instructions or "")
        assert {t.name for t in (await client.list_tools()).tools} == TOOLS

        status = await client.call_tool("get_data_status", {})
        assert not status.is_error and status.structured_content is not None
        assert status.structured_content["complete_through"] == "2026-10-23"
        assert status.structured_content["last_fetch_utc"] == "2026-10-26T04:10:00Z"
        assert status.structured_content["missing_days"] == ["2026-10-21"]

        recovery = await client.call_tool("check_recovery", {"date": "2026-10-20"})
        assert not recovery.is_error and recovery.structured_content is not None
        signals = recovery.structured_content["signals"]
        assert (signals["resting_hr_bpm"]["value"], signals["hrv_ms"]["value"]) == (70, 21.2)
        assert signals["resting_hr_bpm"]["outlier"] is True
        text = getattr(recovery.content[0], "text", "")
        assert json.loads(text) == recovery.structured_content

        (schema,) = (await client.read_resource("health://schema")).contents
        assert "## daily (CSV and SQLite)" in getattr(schema, "text", "")

    (process,) = process_watch["spawned"]
    assert process_watch["killed"] == []  # it exited on its own when stdin closed
    assert process.returncode == 0
