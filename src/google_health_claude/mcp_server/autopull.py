"""Opt-in auto-pull: refresh the data repo's clone with git before a tool reads it.

docs/mcp-spec.md section 13. It lives in the adapter, never in query, which stays
pure. Each attempt finds the work tree that holds the derived folder, skips the
pull when that tree has uncommitted changes (my notes.csv edits), and otherwise
runs ``git pull --ff-only``. At most one attempt per interval and one at a time;
every failure becomes a caveat, never an exception.

This module's own log lines name no path and no data value. git's output is logged
as git printed it, to the stderr log only: it can name the remote and the files a
pull touched (never their content). This is the only module of the package that
starts a process (tests/test_architecture.py checks it).
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

log = logging.getLogger(__name__)

TIMEOUT_S = 10.0
DEFAULT_INTERVAL_MIN = 30

PullStatus = Literal["ok", "skipped_dirty", "failed", "not_due", "disabled"]

DIRTY = (
    "Did not refresh the data: the data repo has uncommitted changes (such as edits to "
    "notes.csv), so the server left it alone; answering from {fetched}. Tell the user to "
    "commit or stash the changes and run git pull."
)
FAILED = "Could not refresh the data ({reason}); answering from {fetched}."
FETCHED = "data fetched on {last_fetch_utc}"
FETCHED_UNKNOWN = "the local files (last fetch time unknown)"

# The <reason> of FAILED, one per cause (section 13.3).
PULL_FAILED = "offline or git pull failed"
TIMED_OUT = f"git timed out after {TIMEOUT_S:.0f} seconds"
NOT_A_REPO = "the data folder is not in a git repository"
STATUS_FAILED = "git status failed"
NO_GIT = "git could not be started"
UNREADABLE = "the data folder cannot be read"
LOCKED = "an earlier git command was interrupted and left a lock file in the data repo"

# Windows: no console window flashes up when Claude Desktop (a GUI app) runs git.
NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)


# -- the subprocess boundary ---------------------------------------------------------------


@dataclass(frozen=True)
class GitResult:
    returncode: int
    stdout: str
    stderr: str


# git <args> in a folder with a timeout. Raises subprocess.TimeoutExpired after
# killing the process, and OSError when git cannot be started. Tests pass a fake.
Runner = Callable[[Sequence[str], Path, float], GitResult]


def git_env() -> dict[str, str]:
    """The caller's environment, with every way for git to ask for input switched off."""
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # no username/password prompt
    env["GCM_INTERACTIVE"] = "never"  # no Git Credential Manager sign-in window
    return env


def run_command(argv: Sequence[str], cwd: Path, timeout: float) -> GitResult:
    """argv in cwd, stdin closed, output in temporary files.

    Files, not pipes: on a timeout only the direct child is killed, and a helper it
    started (git-remote-https) could hold a pipe open and make the read wait past
    the timeout. stdin is closed because the server's own stdin carries JSON-RPC.
    """
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # S603 asks whether argv can carry untrusted input. It cannot: callers pass
        # "git" and constant arguments from this module, no shell runs, and no tool
        # argument or data value reaches a command line.
        process = subprocess.Popen(  # noqa: S603
            list(argv),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            env=git_env(),
            creationflags=NO_WINDOW,
        )
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        out.seek(0)
        err.seek(0)
        return GitResult(
            code,
            out.read().decode("utf-8", "replace"),
            err.read().decode("utf-8", "replace"),
        )


def run_git(args: Sequence[str], cwd: Path, timeout: float) -> GitResult:
    return run_command(["git", *args], cwd, timeout)


# -- what a tool call learns ---------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """Why the data may not be fresh: a skipped or failed attempt."""

    status: Literal["skipped_dirty", "failed"]
    reason: str  # one of the reasons above; unused for skipped_dirty

    def caveat(self, last_fetch_utc: str | None) -> str:
        fetched = (
            FETCHED.format(last_fetch_utc=last_fetch_utc)
            if last_fetch_utc is not None
            else FETCHED_UNKNOWN
        )
        if self.status == "skipped_dirty":
            return DIRTY.format(fetched=fetched)
        return FAILED.format(reason=self.reason, fetched=fetched)


@dataclass(frozen=True)
class PullReport:
    """The two data_freshness fields, and the caveat to add (if any)."""

    status: PullStatus
    last_pull_utc: str | None
    problem: Problem | None = None

    def caveats(self, last_fetch_utc: str | None) -> list[str]:
        return [] if self.problem is None else [self.problem.caveat(last_fetch_utc)]


DISABLED = PullReport("disabled", None)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def stamp(moment: datetime | None) -> str | None:
    """UTC as YYYY-MM-DDTHH:MM:SSZ, the shape of last_fetch_utc."""
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# -- the puller ----------------------------------------------------------------------------


class AutoPull:
    """Refreshes the git work tree that contains ``folder``; ``interval=None`` is off."""

    def __init__(
        self,
        folder: Path,
        interval: timedelta | None,
        *,
        run: Runner = run_git,
        clock: Callable[[], datetime] = utc_now,
        timeout: float = TIMEOUT_S,
    ) -> None:
        self._folder = folder
        self._interval = interval
        self._run = run
        self._clock = clock
        self._timeout = timeout
        self._lock = threading.Lock()
        self._last_attempt: datetime | None = None
        self._last_pull: datetime | None = None
        self._problem: Problem | None = None  # the last attempt's, repeated while not due

    @property
    def enabled(self) -> bool:
        return self._interval is not None

    def refresh(self) -> PullReport:
        """Pull if due; never raises. Called at the start of every tool call."""
        if self._interval is None:
            return DISABLED
        with self._lock:  # the SDK runs tools in worker threads: one pull at a time
            now = self._clock()
            if self._last_attempt is not None and now - self._last_attempt < self._interval:
                return PullReport("not_due", stamp(self._last_pull), self._problem)
            self._last_attempt = now
            self._problem = self._attempt()
            if self._problem is None:
                self._last_pull = now
                return PullReport("ok", stamp(now))
            return PullReport(self._problem.status, stamp(self._last_pull), self._problem)

    def _attempt(self) -> Problem | None:
        """One attempt: None when the pull succeeded, else what went wrong."""
        if not self._folder.is_dir():
            log.warning("auto-pull: the derived data folder is not a readable folder")
            return Problem("failed", UNREADABLE)
        try:
            top = self._git(["rev-parse", "--show-toplevel"], self._folder)
            if top.returncode != 0:
                self._log_failure("git rev-parse", top)
                return Problem("failed", NOT_A_REPO)
            tree = Path(top.stdout.strip())
            if (tree / ".git" / "index.lock").exists():
                # A pull killed while updating files leaves this lock and modified files.
                # They are not the user's changes: never advise committing them.
                log.warning("auto-pull: the data repo has a leftover git lock; not pulling")
                return Problem("failed", LOCKED)
            status = self._git(["--no-optional-locks", "status", "--porcelain"], tree)
            if status.returncode != 0:
                self._log_failure("git status", status)
                return Problem("failed", STATUS_FAILED)
            changes = [line for line in status.stdout.splitlines() if line.strip()]
            if changes:
                log.warning(
                    "auto-pull skipped: the data repo has %d uncommitted change(s)", len(changes)
                )
                return Problem("skipped_dirty", "")
            pull = self._git(["pull", "--ff-only"], tree)
            if pull.returncode != 0:
                self._log_failure("git pull", pull)
                return Problem("failed", PULL_FAILED)
            log.info("auto-pull: ok. git said: %s", (pull.stdout + pull.stderr).strip())
            return None
        except subprocess.TimeoutExpired:
            log.warning("auto-pull: a git command ran over %.0f s and was stopped", self._timeout)
            return Problem("failed", TIMED_OUT)
        except OSError as err:
            log.warning("auto-pull: git could not be started (%s)", type(err).__name__)
            return Problem("failed", NO_GIT)

    def _git(self, args: Sequence[str], cwd: Path) -> GitResult:
        return self._run(args, cwd, self._timeout)

    @staticmethod
    def _log_failure(command: str, result: GitResult) -> None:
        log.warning(
            "auto-pull: %s exited with %d. git said: %s",
            command,
            result.returncode,
            (result.stderr or result.stdout).strip(),
        )
