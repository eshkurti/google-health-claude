"""The network guard of tests/conftest.py: socketpair() works, every other connect fails."""

from __future__ import annotations

import socket

import pytest

REFUSED = "tests must not use the network"


def test_socketpair_works_under_the_guard() -> None:
    left, right = socket.socketpair()
    with left, right:
        left.sendall(b"ping")
        assert right.recv(4) == b"ping"


def test_connect_still_fails_after_a_socketpair() -> None:
    left, right = socket.socketpair()
    left.close()
    right.close()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(RuntimeError, match=REFUSED):
            sock.connect(("127.0.0.1", 9))
        with pytest.raises(RuntimeError, match=REFUSED):
            sock.connect_ex(("127.0.0.1", 9))
    with pytest.raises(RuntimeError, match=REFUSED):
        socket.create_connection(("192.0.2.1", 80), timeout=1)  # TEST-NET-1, never routed


def test_the_windows_fallback_socketpair_works_through_the_allowance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows's socketpair is socket.py's fallback, which calls connect(); run it anywhere."""
    fallback = getattr(socket, "_fallback_socketpair", None)
    if fallback is None:
        pytest.skip("this Python has no pure-Python socketpair fallback")
    with pytest.raises(RuntimeError, match=REFUSED):
        fallback()  # called directly, outside socketpair(): refused
    wrapper = socket.socketpair  # conftest's; route it to the fallback, as on Windows
    monkeypatch.setitem(wrapper.__globals__, "_REAL_SOCKETPAIR", fallback)
    left, right = socket.socketpair()
    with left, right:
        left.sendall(b"ok")
        assert right.recv(2) == b"ok"
    with socket.socket() as sock, pytest.raises(RuntimeError, match=REFUSED):
        sock.connect(("127.0.0.1", 9))
