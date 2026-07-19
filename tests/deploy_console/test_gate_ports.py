from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "gates"))

import gray_gate  # noqa: E402


class GatePortIsolationTests(unittest.TestCase):
    def test_main_full_uses_offline_verification_delivery(self) -> None:
        env = gray_gate.main_full_dependency_env()
        self.assertEqual(env["APP_ENV"], "test")
        self.assertEqual(env["IM_ENV"], "test")
        self.assertEqual(env["IM_VERIFICATION_SMS_WEBHOOK_URL"], "")
        self.assertEqual(env["IM_VERIFICATION_EMAIL_WEBHOOK_URL"], "")

    def test_available_gate_ports_are_distinct_and_bindable(self) -> None:
        ports = [int(value) for value in gray_gate._available_tcp_ports(3)]
        self.assertEqual(len(set(ports)), 3)
        sockets: list[socket.socket] = []
        try:
            for port in ports:
                server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                server.bind(("127.0.0.1", port))
                sockets.append(server)
        finally:
            for server in sockets:
                server.close()


if __name__ == "__main__":
    unittest.main()
