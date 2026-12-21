"""Offline guard: any socket connection that is not loopback fails the test.

The suite uses t6's `FakeNotion` and a local t6 API, so no test needs the network. A test
that reaches a real host (for example api.notion.com) fails with `NetworkBlocked`.

`NetworkBlocked` derives from `BaseException` so that library code that catches `Exception`
(t6's capture shortlist resolution does) cannot swallow the failure and carry on.
"""

import ipaddress
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch


class NetworkBlocked(BaseException):
    pass


def _is_loopback(address: Any) -> bool:
    if isinstance(address, (bytes, str)):  # AF_UNIX path or abstract address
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


@contextmanager
def network_blocked() -> Iterator[None]:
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

    with (
        patch.object(socket.socket, "connect", connect),
        patch.object(socket.socket, "connect_ex", connect_ex),
        patch.object(socket, "getaddrinfo", getaddrinfo),
    ):
        yield
