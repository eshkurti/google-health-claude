"""Running Claude Code headless (`claude -p`) in isolation, and reading its stream-json.

Isolation, on every call:
- --strict-mcp-config: only the servers in --mcp-config load, so the user-scope
  google-health server (real data) never does. The file-only baseline passes no
  --mcp-config at all.
- --settings {"outputStyle": "default"}: answers without the user's Explanatory style.
- a fresh, empty working folder (the baseline's holds only the derived CSVs), so no
  project CLAUDE.md, settings or memory apply.
- --tools: only the tools the setup needs; --permission-mode dontAsk denies the rest.
- GHC_* variables are removed, so auto-pull stays off and the server reads only the
  paths given on its command line.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SETTINGS = json.dumps({"outputStyle": "default"})
TIMEOUT_S = 900
MCP_SERVER = "google-health"
MCP_TOOLS = ("ListMcpResourcesTool", "ReadMcpResourceTool")  # read health://schema
FILE_TOOLS = ("Read", "Glob", "Grep")


@dataclass(frozen=True)
class ToolCall:
    name: str
    input: dict[str, Any]
    result_chars: int
    is_error: bool


@dataclass
class CallResult:
    """One `claude -p` call: the answer and what it cost."""

    answer: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0  # including cache reads and writes
    output_tokens: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    num_turns: int = 0
    error: str | None = None
    structured: Any = None
    permission_denials: list[str] = field(default_factory=list)
    # From the init message: what this session actually loaded (the isolation check).
    mcp_servers: list[str] = field(default_factory=list)
    output_style: str | None = None
    tools: list[str] = field(default_factory=list)


def isolation_problem(call: CallResult, expected_servers: list[str]) -> str | None:
    """Why this session was not isolated as the eval requires, or None if it was."""
    if call.mcp_servers != expected_servers:
        return f"MCP servers {call.mcp_servers}, expected {expected_servers}"
    if call.output_style != "default":
        return f"output style {call.output_style!r}, expected 'default'"
    return None


def claude_executable() -> str:
    found = shutil.which("claude")
    if found is None:
        raise RuntimeError("claude is not on PATH")
    return found


def mcp_config(derived: Path, meta: Path) -> dict[str, Any]:
    """The eval's MCP config: the google-health server on the eval dataset, auto-pull off."""
    return {
        "mcpServers": {
            MCP_SERVER: {
                "command": sys.executable,
                "args": [
                    "-m",
                    "google_health_claude",
                    "mcp",
                    "--derived",
                    str(derived.resolve()),
                    "--meta",
                    str(meta.resolve()),
                ],
                "env": {},
            }
        }
    }


def base_args(model: str, effort: str) -> list[str]:
    return [
        "-p",
        "--model",
        model,
        "--effort",
        effort,
        "--strict-mcp-config",
        "--settings",
        DEFAULT_SETTINGS,
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
    ]


def mcp_args(config_path: Path, model: str, effort: str) -> list[str]:
    return [
        *base_args(model, effort),
        "--mcp-config",
        str(config_path),
        "--tools",
        ",".join(MCP_TOOLS),
        "--allowedTools",
        f"mcp__{MCP_SERVER}",
        "--output-format",
        "stream-json",
        "--verbose",
    ]


def files_args(model: str, effort: str) -> list[str]:
    return [
        *base_args(model, effort),
        "--tools",
        ",".join(FILE_TOOLS),
        "--allowedTools",
        ",".join(FILE_TOOLS),
        "--output-format",
        "stream-json",
        "--verbose",
    ]


def grader_args(model: str, effort: str, schema: dict[str, Any]) -> list[str]:
    return [
        *base_args(model, effort),
        "--tools",
        "",
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(schema),
    ]


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("GHC_")}


def run(args: list[str], prompt: str, cwd: Path, transcript: Path | None = None) -> str:
    """Runs claude with the prompt on stdin in ``cwd``; returns stdout (raises on failure)."""
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603 - fixed executable and arguments built above, no shell
        [claude_executable(), *args],
        input=prompt,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=cwd,
        env=clean_env(),
        timeout=TIMEOUT_S,
        check=False,
    )
    if transcript is not None:
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text(done.stdout, encoding="utf-8")
    if done.returncode != 0 and not done.stdout.strip():
        elapsed = time.monotonic() - started
        raise RuntimeError(
            f"claude exited {done.returncode} after {elapsed:.0f}s: {done.stderr.strip()[:500]}"
        )
    return done.stdout


def _usage(result: dict[str, Any]) -> tuple[int, int]:
    """Input (with cache reads and writes) and output tokens over every model used."""
    tokens_in = tokens_out = 0
    for usage in (result.get("modelUsage") or {}).values():
        tokens_in += (
            usage.get("inputTokens", 0)
            + usage.get("cacheReadInputTokens", 0)
            + usage.get("cacheCreationInputTokens", 0)
        )
        tokens_out += usage.get("outputTokens", 0)
    return tokens_in, tokens_out


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def _finish(call: CallResult, result: dict[str, Any]) -> CallResult:
    call.answer = result.get("result") or ""
    call.input_tokens, call.output_tokens = _usage(result)
    call.cost_usd = float(result.get("total_cost_usd") or 0.0)
    call.duration_s = round(float(result.get("duration_ms") or 0) / 1000, 1)
    call.num_turns = int(result.get("num_turns") or 0)
    call.structured = result.get("structured_output")
    call.permission_denials = [
        d.get("tool_name", "?") for d in result.get("permission_denials", [])
    ]
    if result.get("is_error") or result.get("subtype") != "success":
        call.error = f"{result.get('subtype')}: {call.answer[:300]}"
    return call


class _StreamReader:
    """Folds stream-json messages into a CallResult, pairing tool uses with their results."""

    def __init__(self) -> None:
        self.call = CallResult(answer="", error="no result message")
        self.pending: dict[str, tuple[str, dict[str, Any]]] = {}

    def init(self, message: dict[str, Any]) -> None:
        self.call.mcp_servers = sorted(s["name"] for s in message.get("mcp_servers", []))
        self.call.output_style = message.get("output_style")
        self.call.tools = list(message.get("tools", []))

    def assistant(self, message: dict[str, Any]) -> None:
        for part in message["message"].get("content", []):
            if part.get("type") == "tool_use":
                self.pending[part["id"]] = (part["name"], part.get("input") or {})

    def user(self, message: dict[str, Any]) -> None:
        content = message["message"].get("content")
        for part in content if isinstance(content, list) else []:
            if part.get("type") == "tool_result" and part.get("tool_use_id") in self.pending:
                name, tool_input = self.pending.pop(part["tool_use_id"])
                size = len(_text_of(part.get("content")))
                self.call.tool_calls.append(
                    ToolCall(name, tool_input, size, bool(part.get("is_error")))
                )

    def result(self, message: dict[str, Any]) -> None:
        self.call.error = None
        _finish(self.call, message)

    def feed(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "system" and message.get("subtype") == "init":
            self.init(message)
        elif kind in ("assistant", "user", "result"):
            getattr(self, kind)(message)

    def finish(self) -> CallResult:
        for name, tool_input in self.pending.values():  # a call that never got a result
            self.call.tool_calls.append(ToolCall(name, tool_input, 0, True))
        return self.call


def parse_stream(stdout: str) -> CallResult:
    """stream-json lines -> the answer, every tool call with its result size, and usage."""
    reader = _StreamReader()
    for line in stdout.splitlines():
        if line.strip():
            reader.feed(json.loads(line))
    return reader.finish()


def parse_json(stdout: str) -> CallResult:
    """--output-format json (the grader): one result object."""
    return _finish(CallResult(answer=""), json.loads(stdout))


@contextmanager
def fresh_folder(prefix: str) -> Iterator[Path]:
    """An empty working folder for one call, removed afterwards."""
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as folder:
        yield Path(folder)
