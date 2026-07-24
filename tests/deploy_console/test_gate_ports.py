from __future__ import annotations

import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "gates"))

import gray_gate  # noqa: E402


class GatePortIsolationTests(unittest.TestCase):
    def test_gray_release_uses_runtime_credentials_without_manual_exports(self) -> None:
        with patch.dict(
            gray_gate.os.environ,
            {
                "IM_GRAY_MYSQL_ROOT_PASSWORD": "",
                "IM_GRAY_REDIS_PASSWORD": "",
            },
        ):
            env = gray_gate.gray_release_env(
                "http://localhost:8082",
                "mysql://root:ignored@127.0.0.1:3306/service_message_service_db",
            )
        self.assertTrue(env["MYSQL_ROOT_PASSWORD"])
        self.assertTrue(env["REDIS_PASSWORD"])
        self.assertIn(env["MYSQL_PORT"], env["IM_DB_URL"])
        self.assertEqual(env["IM_DEPLOY_PROFILE"], "sit")
        self.assertEqual(env["GATEWAY_PORT"], env["IM_API_BASE"].rsplit(":", 1)[1])
        self.assertEqual(
            env["IM_MYSQL_CONTAINER"],
            f"{env['COMPOSE_PROJECT_NAME']}-im-mysql-1",
        )
        self.assertEqual(
            env["IM_REDIS_CONTAINER"],
            f"{env['COMPOSE_PROJECT_NAME']}-im-redis-1",
        )
        self.assertIn("@im-redis-private-hot:6379/0", env["IM_PRIVATE_HOT_REDIS_URLS"])
        self.assertIn("@im-redis-group-hot:6379/0", env["IM_GROUP_HOT_REDIS_URLS"])
        self.assertNotIn("127.0.0.1", env["IM_PRIVATE_HOT_REDIS_URLS"])
        self.assertNotIn("127.0.0.1", env["IM_GROUP_HOT_REDIS_URLS"])
        exposed_ports = [
            env[name]
            for name in (
                "MYSQL_PORT",
                "REDIS_PORT",
                "REDIS_GROUP_HOT_PORT",
                "REDIS_PRIVATE_HOT_PORT",
                "GATEWAY_PORT",
                "IM_SERVER_PORT",
                "SPRING_AI_PORT",
                "FRONTEND_PORT",
                "ADMIN_SERVER_PORT",
            )
        ]
        self.assertEqual(len(exposed_ports), len(set(exposed_ports)))
        self.assertNotEqual(
            env["IM_INTERNAL_SECRET"],
            "im-internal-secret-im-internal-secret-im-internal-secret-im",
        )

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
