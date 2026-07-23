from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote


ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "deploy" / "console" / "app"
sys.path.insert(0, str(APP_DIR))

from commands import PreparedCommand  # noqa: E402
from jobs import JobManager  # noqa: E402
from server import (  # noqa: E402
    ConsoleHandler,
    ConsoleHTTPServer,
    _docker_log_event,
    _service_log_path,
    _strip_terminal_codes,
)


class ServerSecurityTests(unittest.TestCase):
    def test_terminal_codes_are_removed_from_service_logs(self) -> None:
        value = "prefix \x1b[32mgreen\x1b[0m and \\x1b[31mliteral\\x1b[0m"
        self.assertEqual(_strip_terminal_codes(value), "prefix green and literal")
        self.assertEqual(
            _docker_log_event("2026-07-20T01:02:03.123456789Z message"),
            ("2026-07-20T01:02:03.123456789Z", "message"),
        )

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

    @property
    def runner_auth(self):
        return {"Authorization": "Bearer runner-token-" + "b" * 40}

    def open_stream(self, path: str):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(
            "GET",
            path,
            headers={"Host": f"127.0.0.1:{self.port}", **self.auth},
        )
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        return connection, response

    def read_sse(self, response, event_name: str):
        for _ in range(40):
            event = "message"
            event_id = ""
            data = ""
            while True:
                raw = response.fp.readline()
                self.assertTrue(raw, "SSE stream ended before the expected event")
                line = raw.decode("utf-8").rstrip("\r\n")
                if not line:
                    break
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("id:"):
                    event_id = line[3:].strip()
                elif line.startswith("data:"):
                    data += line[5:].lstrip()
            if event == event_name:
                return event_id, json.loads(data)
        self.fail(f"SSE event not received: {event_name}")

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

    def test_settings_and_runner_telemetry_api_are_strict(self) -> None:
        mutation_headers = {
            **self.auth,
            "Content-Type": "application/json",
            "X-Requested-With": "IM-Deploy-Console",
            "Origin": f"http://127.0.0.1:{self.port}",
        }
        status, _ = self.request(
            "PUT",
            "/api/settings",
            headers=mutation_headers,
            body=json.dumps({"telemetryIntervalSeconds": 3}).encode(),
        )
        self.assertEqual(status, 400)
        status, body = self.request(
            "PUT",
            "/api/settings",
            headers=mutation_headers,
            body=json.dumps({"telemetryIntervalSeconds": 1}).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["telemetryIntervalSeconds"], 1)

        telemetry = {
            "runnerId": "runner-api-test",
            "telemetry": {
                "sampledAt": "2026-07-20T01:02:03+00:00",
                "docker": {"reachable": True, "version": "test-engine"},
                "host": {"workspaceDisk": {"totalBytes": 100}},
                "storage": {"items": []},
                "containers": {
                    "local": [{"id": "abc123", "service": "im-api-server", "state": "running"}],
                    "sit": [],
                    "prod": [],
                },
                "metrics": {"containers": [{"id": "abc123", "cpuPercentValue": 4.2}]},
                "capabilities": {
                    "docker": {"reachable": True, "version": "test-engine"},
                    "readiness": {},
                },
            },
        }
        status, _ = self.request(
            "POST",
            "/api/runner/telemetry",
            headers={**self.runner_auth, "Content-Type": "application/json"},
            body=json.dumps(telemetry).encode(),
        )
        self.assertEqual(status, 200)
        status, body = self.request("GET", "/api/telemetry?profile=local", headers=self.auth)
        self.assertEqual(status, 200)
        snapshot = json.loads(body)
        self.assertEqual(snapshot["docker"]["version"], "test-engine")
        self.assertEqual(snapshot["metrics"]["containers"][0]["cpuPercentValue"], 4.2)

    def test_task_sse_is_live_and_resumes_without_duplicate_lines(self) -> None:
        request = {
            "action": "status",
            "profile": "local",
            "options": {},
            "operator": "unit-test",
            "reason": "sse-latency",
        }
        command = PreparedCommand(
            "status", "local", ("python", "imctl.py", "status"), None, "host", request
        )
        job = self.manager.submit(command)
        self.manager.claim("runner-sse-test")
        connection, response = self.open_stream(f"/api/jobs/{job.id}/events?after=0")
        produced: dict[int, float] = {}

        def emit():
            time.sleep(0.1)
            for index in range(8):
                produced[index] = time.monotonic()
                self.manager.append_logs(
                    job.id, "runner-sse-test", [f"live-tick-{index}"]
                )
                time.sleep(0.25)
            self.manager.complete(job.id, "runner-sse-test", exit_code=0, status="succeeded")

        producer = threading.Thread(target=emit, daemon=True)
        producer.start()
        latencies = []
        for index in range(8):
            event_id, payload = self.read_sse(response, "log")
            latencies.append(time.monotonic() - produced[index])
            self.assertEqual(event_id, str(index + 1))
            self.assertEqual(payload["line"], f"live-tick-{index}")
        p95 = sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)]
        self.assertLess(p95, 1.0)
        connection.close()
        producer.join(timeout=2)

        resumed_connection, resumed = self.open_stream(
            f"/api/jobs/{job.id}/events?after=8"
        )
        resumed_id, resumed_payload = self.read_sse(resumed, "log")
        self.assertEqual(resumed_id, "9")
        self.assertNotIn("live-tick", resumed_payload["line"])
        resumed_connection.close()

    def test_runner_progress_and_structured_logs_are_strict(self) -> None:
        request = {
            "action": "status",
            "profile": "local",
            "options": {},
            "operator": "unit-test",
            "reason": "pipeline-api",
        }
        command = PreparedCommand(
            "status", "local", ("python", "imctl.py", "status"), None, "host", request
        )
        job = self.manager.submit(command)
        self.manager.claim("runner-progress-test")
        headers = {**self.runner_auth, "Content-Type": "application/json"}
        valid = {
            "runnerId": "runner-progress-test",
            "event": {
                "scope": "stage",
                "id": "preflight",
                "status": "succeeded",
            },
        }
        status, body = self.request(
            "POST",
            f"/api/runner/jobs/{job.id}/progress",
            headers=headers,
            body=json.dumps(valid).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["job"]["pipeline"]["stages"][0]["status"], "succeeded")

        invalid = {
            "runnerId": "runner-progress-test",
            "event": {
                "scope": "stage",
                "id": "execute<script>",
                "status": "running",
            },
        }
        self.assertEqual(
            self.request(
                "POST",
                f"/api/runner/jobs/{job.id}/progress",
                headers=headers,
                body=json.dumps(invalid).encode(),
            )[0],
            400,
        )

        logs = {
            "runnerId": "runner-progress-test",
            "entries": [{"line": "stage-scoped", "stageId": "execute"}],
        }
        self.assertEqual(
            self.request(
                "POST",
                f"/api/runner/jobs/{job.id}/logs",
                headers=headers,
                body=json.dumps(logs).encode(),
            )[0],
            200,
        )
        connection, response = self.open_stream(f"/api/jobs/{job.id}/events?after=0")
        _, payload = self.read_sse(response, "log")
        self.assertEqual(payload["line"], "stage-scoped")
        self.assertEqual(payload["stageId"], "execute")
        connection.close()

    def test_service_log_tail_cursor_and_container_switch(self) -> None:
        old_id = "abc123def456"
        new_id = "def456abc123"

        def publish(container_id: str) -> None:
            self.manager.update_telemetry(
                "runner-log-test",
                {
                    "sampledAt": "2026-07-20T01:02:03+00:00",
                    "containers": {
                        "local": [
                            {
                                "id": container_id,
                                "service": "im-api-server",
                                "state": "running",
                            }
                        ],
                        "sit": [],
                        "prod": [],
                    },
                    "metrics": {"containers": []},
                    "capabilities": {},
                },
            )

        publish(old_id)
        old_path = _service_log_path(
            self.workspace, "local", "im-api-server", old_id
        )
        old_path.parent.mkdir(parents=True)
        old_path.write_text("one\r\ntwo\nthree\n", encoding="utf-8")
        connection, response = self.open_stream(
            "/api/service-logs?profile=local&service=im-api-server&tail=2"
        )
        _, first = self.read_sse(response, "log")
        _, second = self.read_sse(response, "log")
        self.assertEqual([first["line"], second["line"]], ["two", "three"])
        cursor = second["cursor"]
        connection.close()

        with old_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write("four\n")
        resumed_connection, resumed = self.open_stream(
            "/api/service-logs?profile=local&service=im-api-server&tail=2&after="
            + quote(cursor)
        )
        _, fourth = self.read_sse(resumed, "log")
        self.assertEqual(fourth["line"], "four")

        new_path = _service_log_path(
            self.workspace, "local", "im-api-server", new_id
        )
        new_path.parent.mkdir(parents=True, exist_ok=True)
        new_path.write_text("new-container-line\n", encoding="utf-8")
        switched_at = time.monotonic()
        publish(new_id)
        _, switched = self.read_sse(resumed, "container")
        self.assertEqual(switched["containerId"], new_id)
        _, new_line = self.read_sse(resumed, "log")
        self.assertEqual(new_line["line"], "new-container-line")
        self.assertLess(time.monotonic() - switched_at, 3.0)
        resumed_connection.close()


if __name__ == "__main__":
    unittest.main()
