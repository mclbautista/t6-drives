"""Offline guard: any socket connection that is not loopback fails the test.

The suite uses t6's `FakeNotion` and a local t6 API, so no test needs the network. A test
that reaches a real host (for example api.notion.com) fails with `NetworkBlocked`.
"""

import ipaddress
import socket
from collections.abc import Iterator
from typing import Any

import pytest


class NetworkBlocked(AssertionError):
    pass


def _is_loopback(address: Any) -> bool:
    if isinstance(address, bytes):  # AF_UNIX abstract/path addresses
        return True
    if isinstance(address, str):  # AF_UNIX path
        return True
    host = address[0]
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check(address: Any) -> None:
    if not _is_loopback(address):
        raise NetworkBlocked(
            f"Real network call blocked: {address!r}. Tests run offline; use the fake "
            "Notion source (t6.notion.testing.FakeNotion) or a loopback server instead."
        )


@pytest.fixture(autouse=True)
def block_outbound_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> Any:
        _check(address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        _check(address)
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in (None, "", "localhost") and not _is_loopback((host,)):
            _check((host, 0))
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    yield
