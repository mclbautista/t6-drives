import socket
import unittest

from conftest import NetworkBlocked


class OfflineGuardTest(unittest.TestCase):
    def test_real_network_call_fails_with_clear_message(self) -> None:
        with self.assertRaisesRegex(NetworkBlocked, "Real network call blocked.*api.notion.com"):
            socket.create_connection(("api.notion.com", 443), timeout=1)

    def test_blocked_by_address_too(self) -> None:
        with self.assertRaisesRegex(NetworkBlocked, "Real network call blocked"):
            socket.socket().connect(("203.0.113.5", 443))

    def test_loopback_is_allowed(self) -> None:
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            with socket.create_connection(server.getsockname(), timeout=1):
                pass
