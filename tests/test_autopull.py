"""Auto-pull (docs/mcp-spec.md section 13): no network and no real remote.

Most tests fake git at the subprocess boundary (the Runner that AutoPull calls),
with a fake clock for the interval. One test uses real git with a bare
repository in tmp_path as the remote, isolated from the machine's git config.
Values are invented (tests/golden).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from google_health_claude.mcp_server import autopull, build_server
from google_health_claude.mcp_server.autopull import (
    DIRTY,
    DISABLED,
    LOCKED,
    NO_GIT,
    NOT_A_REPO,
    PULL_FAILED,
    STATUS_FAILED,
    TIMED_OUT,
    UNREADABLE,
    AutoPull,
    GitResult,
    Problem,
    PullReport,
    git_env,
    run_command,
)
from google_health_claude.mcp_server.server import FOLDER_UNREADABLE
from google_health_claude.query import HealthData

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden"
EXPECTED, META = GOLDEN / "expected", GOLDEN / "raw" / "_meta.json"
LAST_FETCH = "2026-10-26T04:10:00Z"  # tests/golden/raw/_meta.json
START = datetime(2026, 11, 28, 8, 0, tzinfo=timezone.utc)
TREE = Path("/repo")  # what the fake rev-parse answers; never touched

REV_PARSE = ("rev-parse", "--show-toplevel")
STATUS = ("--no-optional-locks", "status", "--porcelain")
PULL = ("pull", "--ff-only")

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


class FakeGit:
    """Answers each git command from ``answers`` (a result or an exception to raise)."""

    def __init__(self, **answers: GitResult | BaseException) -> None:
        self.answers: dict[str, GitResult | BaseException] = {
            "rev-parse": GitResult(0, f"{TREE}\n", ""),
            "status": GitResult(0, "", ""),
            "pull": GitResult(0, "Already up to date.\n", ""),
            **answers,
        }
        self.calls: list[tuple[tuple[str, ...], Path, float]] = []

    def __call__(self, args: Sequence[str], cwd: Path, timeout: float) -> GitResult:
        self.calls.append((tuple(args), cwd, timeout))
        name = "status" if "status" in args else args[0]
        answer = self.answers[name]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    @property
    def commands(self) -> list[tuple[str, ...]]:
        return [args for args, _, _ in self.calls]


def puller(folder: Path, git: FakeGit, clock: Clock | None = None) -> AutoPull:
    return AutoPull(folder, timedelta(minutes=30), run=git, clock=clock or Clock())


def failed(reason: str) -> str:
    return f"Could not refresh the data ({reason}); answering from data fetched on {LAST_FETCH}."


# -- the cases of section 13, with git faked ------------------------------------------------


def test_disabled_runs_nothing(tmp_path: Path) -> None:
    git = FakeGit()
    off = AutoPull(tmp_path, None, run=git)
    assert not off.enabled
    assert off.refresh() == DISABLED == PullReport("disabled", None)
    assert git.calls == []
    assert DISABLED.caveats(LAST_FETCH) == []


def test_a_clean_pull(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    git = FakeGit()
    with caplog.at_level(logging.INFO):
        report = puller(tmp_path, git).refresh()
    assert report == PullReport("ok", "2026-11-28T08:00:00Z")
    assert report.caveats(LAST_FETCH) == []
    assert git.calls == [  # the work tree of the folder, then status and pull in that tree
        (REV_PARSE, tmp_path, 10.0),
        (STATUS, TREE, 10.0),
        (PULL, TREE, 10.0),
    ]
    assert "auto-pull: ok" in caplog.text


def test_not_due_inside_the_interval(tmp_path: Path) -> None:
    git, clock = FakeGit(), Clock()
    pull = puller(tmp_path, git, clock)
    assert pull.refresh().status == "ok"
    clock.advance(29.9)
    assert pull.refresh() == PullReport("not_due", "2026-11-28T08:00:00Z")
    assert git.commands == [REV_PARSE, STATUS, PULL]  # nothing ran the second time
    clock.advance(0.1)  # 30 minutes after the last attempt: due again
    assert pull.refresh() == PullReport("ok", "2026-11-28T08:30:00Z")
    assert git.commands.count(PULL) == 2


def test_two_calls_inside_the_interval_pull_once(tmp_path: Path) -> None:
    git = FakeGit()
    pull = puller(tmp_path, git)
    assert [pull.refresh().status, pull.refresh().status] == ["ok", "not_due"]
    assert git.commands.count(PULL) == 1


def test_two_calls_at_once_pull_once_and_the_second_waits(tmp_path: Path) -> None:
    """The SDK runs tools in worker threads: the second call waits for the first pull."""
    entered, release = threading.Event(), threading.Event()
    git = FakeGit()

    def slow(args: Sequence[str], cwd: Path, timeout: float) -> GitResult:
        if args[0] == "pull":
            entered.set()
            assert release.wait(5)
        return git(args, cwd, timeout)

    pull = AutoPull(tmp_path, timedelta(minutes=30), run=slow, clock=Clock())
    reports: dict[str, PullReport] = {}
    first = threading.Thread(target=lambda: reports.update(first=pull.refresh()))
    second = threading.Thread(target=lambda: reports.update(second=pull.refresh()))
    first.start()
    assert entered.wait(5)
    second.start()
    second.join(0.2)
    assert second.is_alive()  # blocked on the lock, not answering from stale files
    release.set()
    first.join(5)
    second.join(5)
    assert reports["first"].status == "ok"
    assert reports["second"] == PullReport("not_due", "2026-11-28T08:00:00Z")
    assert git.commands.count(PULL) == 1


def test_a_dirty_tree_is_not_pulled(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    git = FakeGit(status=GitResult(0, " M derived/notes.csv\n?? derived/draft.csv\n", ""))
    with caplog.at_level(logging.INFO):
        report = puller(tmp_path, git).refresh()
    assert (report.status, report.last_pull_utc) == ("skipped_dirty", None)
    assert git.commands == [REV_PARSE, STATUS]  # no pull
    assert report.caveats(LAST_FETCH) == [
        "Did not refresh the data: the data repo has uncommitted changes (such as edits to "
        "notes.csv), so the server left it alone; answering from data fetched on "
        "2026-10-26T04:10:00Z. Tell the user to commit or stash the changes and run git pull."
    ]
    assert "2 uncommitted change(s)" in caplog.text
    assert "draft.csv" not in caplog.text and "derived/" not in caplog.text  # count, no names


def test_a_timeout(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    git = FakeGit(pull=subprocess.TimeoutExpired(["git", "pull"], 10))
    report = puller(tmp_path, git).refresh()
    assert (report.status, report.last_pull_utc) == ("failed", None)
    assert report.caveats(LAST_FETCH) == [failed("git timed out after 10 seconds")]
    assert TIMED_OUT == "git timed out after 10 seconds"
    assert "was stopped" in caplog.text


def test_a_non_zero_exit(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    said = "fatal: unable to access 'https://example.invalid/data.git/': Could not resolve host"
    git = FakeGit(pull=GitResult(1, "", said + "\n"))
    report = puller(tmp_path, git).refresh()
    assert report.status == "failed"
    (caveat,) = report.caveats(LAST_FETCH)
    assert caveat == (
        "Could not refresh the data (offline or git pull failed); answering from data fetched "
        "on 2026-10-26T04:10:00Z."
    )
    assert "example.invalid" not in caveat  # git's output goes to the log only
    assert said in caplog.text and "exited with 1" in caplog.text


def test_not_a_git_repository(tmp_path: Path) -> None:
    git = FakeGit(**{"rev-parse": GitResult(128, "", "fatal: not a git repository\n")})
    report = puller(tmp_path, git).refresh()
    assert report.caveats(LAST_FETCH) == [failed(NOT_A_REPO)]
    assert NOT_A_REPO == "the data folder is not in a git repository"
    assert git.commands == [REV_PARSE]


def test_a_lock_left_by_an_interrupted_pull_is_a_failure_not_uncommitted_changes(
    tmp_path: Path,
) -> None:
    # A pull killed while it updates files leaves .git/index.lock and modified files.
    # Telling the user to commit those would commit a half-applied pull (section 13.4).
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "index.lock").write_bytes(b"")
    git = FakeGit(
        **{
            "rev-parse": GitResult(0, f"{tmp_path}\n", ""),
            "status": GitResult(0, " M derived/daily.csv\n", ""),
        }
    )
    report = puller(EXPECTED, git).refresh()
    assert report.status == "failed"
    assert report.caveats(LAST_FETCH) == [failed(LOCKED)]
    assert git.commands == [REV_PARSE]


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ({"status": GitResult(128, "", "fatal: bad index\n")}, STATUS_FAILED),
        ({"rev-parse": FileNotFoundError(2, "No such file", "git")}, NO_GIT),
        ({"pull": PermissionError(13, "denied")}, NO_GIT),
    ],
)
def test_other_failures(
    tmp_path: Path, answers: dict[str, GitResult | BaseException], reason: str
) -> None:
    report = puller(tmp_path, FakeGit(**answers)).refresh()
    assert report.status == "failed"
    assert report.caveats(LAST_FETCH) == [failed(reason)]


def test_an_unreadable_folder_runs_no_git(tmp_path: Path) -> None:
    git = FakeGit()
    report = puller(tmp_path / "absent", git).refresh()
    assert report.caveats(LAST_FETCH) == [failed(UNREADABLE)]
    assert git.calls == []


def test_not_due_repeats_the_last_problem_and_keeps_the_last_good_pull(tmp_path: Path) -> None:
    git, clock = FakeGit(), Clock()
    pull = puller(tmp_path, git, clock)
    assert pull.refresh().last_pull_utc == "2026-11-28T08:00:00Z"
    git.answers["pull"] = GitResult(1, "", "fatal: offline\n")
    clock.advance(30)
    failing = pull.refresh()
    assert (failing.status, failing.last_pull_utc) == ("failed", "2026-11-28T08:00:00Z")
    clock.advance(5)
    later = pull.refresh()
    assert (later.status, later.last_pull_utc) == ("not_due", "2026-11-28T08:00:00Z")
    assert later.caveats(LAST_FETCH) == [failed(PULL_FAILED)]  # still not refreshed


def test_the_caveat_without_a_last_fetch_time() -> None:
    assert Problem("failed", PULL_FAILED).caveat(None) == (
        "Could not refresh the data (offline or git pull failed); answering from the local "
        "files (last fetch time unknown)."
    )
    assert Problem("skipped_dirty", "").caveat(None) == DIRTY.format(
        fetched="the local files (last fetch time unknown)"
    )


# -- the real runner ---------------------------------------------------------------------------


def test_git_never_asks_for_input(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GHC_SOMETHING", "kept")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    env = git_env()
    assert (env["GIT_TERMINAL_PROMPT"], env["GCM_INTERACTIVE"]) == ("0", "never")
    assert env["GHC_SOMETHING"] == "kept"


def test_run_command_captures_output_with_stdin_closed(tmp_path: Path) -> None:
    script = (
        "import os, sys; print(sys.stdin.read() == ''); "
        "print(os.environ['GIT_TERMINAL_PROMPT'], file=sys.stderr); sys.exit(3)"
    )
    result = run_command([sys.executable, "-c", script], tmp_path, 30)
    assert (result.returncode, result.stdout.strip(), result.stderr.strip()) == (3, "True", "0")


def test_run_command_kills_a_command_that_runs_too_long(tmp_path: Path) -> None:
    began = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_command([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, 0.5)
    assert time.monotonic() - began < 30


def test_the_default_interval_is_the_same_in_the_cli() -> None:
    from google_health_claude import cli

    assert cli.DEFAULT_PULL_INTERVAL_MIN == autopull.DEFAULT_INTERVAL_MIN == 30


# -- through the MCP tools ---------------------------------------------------------------------


async def ok(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


@pytest.fixture
async def failing_client(tmp_path: Path) -> AsyncIterator[Client]:
    folder = Path(shutil.copytree(EXPECTED, tmp_path / "derived"))
    pull = puller(folder, FakeGit(pull=GitResult(1, "", "fatal: offline\n")))
    async with Client(build_server(HealthData(folder, META), pull)) as connected:
        yield connected


async def test_every_tool_reports_the_pull(failing_client: Client) -> None:
    status = await ok(failing_client, "get_data_status")
    assert (status["pull_status"], status["last_pull_utc"]) == ("failed", None)
    assert status["caveats"] == [failed(PULL_FAILED)]
    calls: list[tuple[str, dict[str, Any]]] = [
        ("check_recovery", {"date": "2026-10-20"}),
        ("compare_weeks", {"week_of": "2026-10-19"}),
        ("get_runs", {"start_date": "2026-10-01", "end_date": "2026-10-25"}),
        ("get_trend", {"metrics": ["hrv_ms"], "start_date": "2026-10-15"}),
    ]
    for tool, arguments in calls:
        out = await ok(failing_client, tool, **arguments)
        assert out["data_freshness"] == {
            "last_day": "2026-10-26",
            "complete_through": "2026-10-23",
            "last_fetch_utc": LAST_FETCH,
            "last_pull_utc": None,
            "pull_status": "not_due",  # one attempt per interval
        }, tool
        assert len(out["caveats"]) >= 2, tool  # the tool's own caveats first
        assert out["caveats"][-1] == failed(PULL_FAILED), tool


async def test_the_pull_happens_before_the_files_are_read(tmp_path: Path) -> None:
    folder = Path(shutil.copytree(EXPECTED, tmp_path / "derived"))
    git = FakeGit()

    def pull_brings_a_note(args: Sequence[str], cwd: Path, timeout: float) -> GitResult:
        if args[0] == "pull":
            (folder / "notes.csv").write_text(
                "date,rpe_1_10,feeling,pain,shoes,other\n2026-10-20,6,heavy,,,\n",
                encoding="utf-8",
            )
        return git(args, cwd, timeout)

    pull = AutoPull(folder, timedelta(minutes=30), run=pull_brings_a_note, clock=Clock())
    async with Client(build_server(HealthData(folder, META), pull)) as client:
        out = await ok(client, "check_recovery", date="2026-10-20")
    assert [n["feeling"] for n in out["notes"]] == ["heavy"]
    assert out["data_freshness"]["pull_status"] == "ok"
    assert out["data_freshness"]["last_pull_utc"] == "2026-11-28T08:00:00Z"


async def test_an_unreadable_folder_is_still_an_error(tmp_path: Path) -> None:
    absent = tmp_path / "absent"
    pull = puller(absent, FakeGit())
    async with Client(build_server(HealthData(absent, META), pull)) as client:
        result = await client.call_tool("get_data_status", {})
    assert result.is_error
    assert FOLDER_UNREADABLE in str(getattr(result.content[0], "text", ""))


# -- real git, a bare repository in tmp_path as the remote ------------------------------------

GIT = shutil.which("git")
NOTES_HEADER = "date,rpe_1_10,feeling,pain,shoes,other\n"


def git(*args: str, cwd: Path) -> None:
    assert GIT is not None
    # S603: a fixed git command line over paths in tmp_path; no shell, no outside input.
    subprocess.run([GIT, *args], cwd=cwd, check=True, capture_output=True)  # noqa: S603


@pytest.fixture
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """git without the machine's config (signing, hooks, autocrlf) or a caller's GIT_DIR."""
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n\tname = Test\n\temail = test@example.invalid\n"
        "[commit]\n\tgpgsign = false\n[core]\n\tautocrlf = false\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for variable in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(variable, raising=False)


@pytest.mark.skipif(GIT is None, reason="git is not installed")
@pytest.mark.usefixtures("isolated_git")
async def test_a_real_fast_forward_reaches_the_next_tool_call(tmp_path: Path) -> None:
    remote, writer, mine = tmp_path / "remote.git", tmp_path / "writer", tmp_path / "mine"
    git("init", "--bare", "--initial-branch=main", str(remote), cwd=tmp_path)
    writer.mkdir()
    git("init", "--initial-branch=main", cwd=writer)
    shutil.copytree(EXPECTED, writer / "derived")
    (writer / "data").mkdir()
    shutil.copy(META, writer / "data" / "_meta.json")
    git("add", ".", cwd=writer)
    git("commit", "-m", "the daily job", cwd=writer)
    git("remote", "add", "origin", str(remote), cwd=writer)
    git("push", "-u", "origin", "main", cwd=writer)
    git("clone", str(remote), str(mine), cwd=tmp_path)

    clock = Clock()
    pull = AutoPull(mine / "derived", timedelta(minutes=30), clock=clock)  # the real runner
    data = HealthData(mine / "derived", mine / "data" / "_meta.json")
    async with Client(build_server(data, pull)) as client:
        first = await ok(client, "check_recovery", date="2026-10-20")
        assert (first["notes"], first["data_freshness"]["pull_status"]) == ([], "ok")

        (writer / "derived" / "notes.csv").write_text(
            NOTES_HEADER + "2026-10-20,7,tired,left calf,,\n", encoding="utf-8"
        )
        git("commit", "-am", "a note", cwd=writer)
        git("push", cwd=writer)

        inside = await ok(client, "check_recovery", date="2026-10-20")
        assert (inside["notes"], inside["data_freshness"]["pull_status"]) == ([], "not_due")

        clock.advance(31)
        after = await ok(client, "check_recovery", date="2026-10-20")
        assert after["data_freshness"]["pull_status"] == "ok"
        assert after["notes"] == [
            {"date": "2026-10-20", "rpe_1_10": "7", "feeling": "tired", "pain": "left calf",
             "shoes": None, "other": None}
        ]  # fmt: skip

        with (mine / "derived" / "notes.csv").open("a", encoding="utf-8") as notes:
            notes.write("2026-10-21,3,fine,,,\n")  # my own edit, not committed
        clock.advance(31)
        dirty = await ok(client, "get_data_status")
        assert dirty["pull_status"] == "skipped_dirty"
        assert dirty["last_pull_utc"] == "2026-11-28T08:31:00Z"
        assert dirty["caveats"][-1] == DIRTY.format(fetched=f"data fetched on {LAST_FETCH}")
    assert (
        (mine / "derived" / "notes.csv")
        .read_text(encoding="utf-8")
        .endswith("2026-10-21,3,fine,,,\n")
    )  # left alone


def test_the_real_clock_and_the_stamp_are_utc() -> None:
    assert autopull.utc_now().tzinfo is timezone.utc
    berlin = datetime(2026, 11, 28, 9, 0, 5, tzinfo=timezone(timedelta(hours=1)))
    assert autopull.stamp(berlin) == "2026-11-28T08:00:05Z"
    assert autopull.stamp(None) is None
