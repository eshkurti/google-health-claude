"""Shared pytest setup.

Tests run on invented data through the fakes in tests/fakes.py. The guard below
turns "no network in tests" from a convention into a failure: any attempt to open
a socket connection raises.

One exception: on Windows, socket.socketpair() is built from connect() over
loopback, and asyncio's event loop calls it at startup (the MCP server's tests run
on anyio). connect() is allowed only while socketpair() runs; tests/test_network_guard.py
proves that and that every other connect still fails.
"""

import socket
import threading
from collections.abc import Callable
from typing import Any

import pytest

_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex
_REAL_SOCKETPAIR = socket.socketpair
_allowance = threading.local()  # .depth > 0 while this thread runs socketpair()


def _refuse_connection(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("tests must not use the network; use the fakes in tests/fakes.py")


def _guarded(real: Callable[..., Any]) -> Callable[..., Any]:
    def connect(self: socket.socket, *args: object, **kwargs: object) -> Any:
        if getattr(_allowance, "depth", 0):
            return real(self, *args, **kwargs)
        return _refuse_connection()

    return connect


def _socketpair(*args: Any, **kwargs: Any) -> tuple[socket.socket, socket.socket]:
    _allowance.depth = getattr(_allowance, "depth", 0) + 1
    try:
        return _REAL_SOCKETPAIR(*args, **kwargs)
    finally:
        _allowance.depth -= 1


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket.socket, "connect", _guarded(_REAL_CONNECT))
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded(_REAL_CONNECT_EX))
    monkeypatch.setattr(socket, "socketpair", _socketpair)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        help="rewrite tests/golden/ from the demo generator and derive, then check it",
    )
