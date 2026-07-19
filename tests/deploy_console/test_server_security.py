from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "deploy" / "console" / "app"
sys.path.insert(0, str(APP_DIR))

from jobs import JobManager  # noqa: E402
from server import ConsoleHandler, ConsoleHTTPServer, _strip_terminal_codes  # noqa: E402


class ServerSecurityTests(unittest.TestCase):
    def test_terminal_codes_are_removed_from_service_logs(self) -> None:
        value = "prefix \x1b[32mgreen\x1b[0m and \\x1b[31mliteral\\x1b[0m"
        self.assertEqual(_strip_terminal_codes(value), "prefix green and literal")

    def setUp(self) -> None:
        work = ROOT / "build" / "work"
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=work)
        self.workspace = Path(self.temp.name)
        self.environment = patch.dict(
            os.environ,
            {"DEPLOY_CONSOLE_TOKEN": "browser-token-" + "a" * 40, "DEPLOY_RUNNER_TOKEN": "runner-token-" + "b" * 40},
        )
        self.environment.start()
        self.manager = JobManager(workspace=self.workspace)
        self.server = ConsoleHTTPServer(
            ("127.0.0.1", 0),
            ConsoleHandler,
            manager=self.manager,
            workspace=self.workspace,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.manager.shutdown()
        self.environment.stop()
        self.temp.cleanup()

    def request(self, method: str, path: str, *, headers=None, body: bytes | None = None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        request_headers = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        content = response.read()
        connection.close()
        return response.status, content

    @property
    def auth(self):
        return {"Authorization": "Bearer browser-token-" + "a" * 40}

    def test_health_and_static_are_public_but_api_requires_bearer(self) -> None:
        self.assertEqual(self.request("GET", "/healthz")[0], 200)
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("GET", "/api/health")[0], 401)
        self.assertEqual(self.request("GET", "/api/health", headers=self.auth)[0], 200)

    def test_host_origin_and_injected_fields_are_rejected(self) -> None:
        self.assertEqual(self.request("GET", "/healthz", headers={"Host": "evil.example"})[0], 403)
        payload = json.dumps({"action": "status", "profile": "sit", "options": {}}).encode()
        headers = {**self.auth, "Content-Type": "application/json", "X-Requested-With": "IM-Deploy-Console"}
        self.assertEqual(self.request("POST", "/api/jobs", headers=headers, body=payload)[0], 403)
        headers["Origin"] = f"http://127.0.0.1:{self.port}"
        injected = json.dumps({"action": "status", "profile": "sit", "options": {}, "command": "whoami"}).encode()
        self.assertEqual(self.request("POST", "/api/jobs", headers=headers, body=injected)[0], 400)

    def test_artifact_registry_does_not_expose_absolute_paths(self) -> None:
        package = self.workspace / "build" / "dist" / "packages" / "android" / "client.apk"
        package.parent.mkdir(parents=True)
        package.write_bytes(b"test-apk")
        status, body = self.request("GET", "/api/artifacts", headers=self.auth)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(len(payload["artifacts"]), 1)
        artifact = payload["artifacts"][0]
        self.assertNotIn("absolutePath", artifact)
        self.assertEqual(self.request("GET", artifact["downloadUrl"], headers=self.auth)[0], 200)
        self.assertEqual(self.request("GET", "/api/artifacts/../../etc/passwd", headers=self.auth)[0], 404)


if __name__ == "__main__":
    unittest.main()
