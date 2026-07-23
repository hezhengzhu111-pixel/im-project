from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import json


ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import deploy_console_runner as runner  # noqa: E402


class _UnusedAPI:
    def post(self, *_args, **_kwargs):
        return {}


class RunnerTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        work = ROOT / "build" / "work"
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=work)
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_numeric_docker_stats_are_normalized_to_bytes(self) -> None:
        self.assertEqual(runner._size_bytes("1.5GiB"), 1610612736)
        self.assertEqual(runner._size_bytes("2 MB"), 2000000)
        self.assertEqual(runner._pair_bytes("10MiB / 2GiB"), (10485760, 2147483648))
        self.assertEqual(runner._percent_value("12.34%"), 12.34)

    def test_structured_progress_marker_is_parsed_and_enabled_for_children(self) -> None:
        event = {"scope": "stage", "id": "preflight", "status": "running"}
        line = runner.PROGRESS_PREFIX + json.dumps(event)
        self.assertEqual(runner._parse_progress_event(line), event)
        self.assertIsNone(runner._parse_progress_event("ordinary output"))
        self.assertEqual(runner._parse_progress_event(runner.PROGRESS_PREFIX + "{"), {})
        self.assertEqual(runner._child_environment()["IMCTL_STRUCTURED_PROGRESS"], "1")

    def test_log_resume_uses_the_last_docker_timestamp(self) -> None:
        path = self.root / "container.log"
        path.write_text(
            "2026-07-20T01:02:03.123456789Z first\n"
            "2026-07-20T01:02:04.999999999Z second\n",
            encoding="utf-8",
        )
        self.assertEqual(
            runner._resume_log_since(path), "2026-07-20T01:02:05Z"
        )
        path.write_text(
            "2026-07-20T01:02:03.123456789Z precise\n", encoding="utf-8"
        )
        self.assertEqual(
            runner._resume_log_since(path),
            "2026-07-20T01:02:03.123456790Z",
        )

    def test_fast_capability_collection_never_runs_docker_system_df(self) -> None:
        host = runner.HostRunner(_UnusedAPI(), "runner-unit-test")
        host.docker = "docker"
        host.log_manager = runner.ServiceLogManager(None)
        tools = {
            "androidReady": False,
            "desktopReady": False,
        }
        secrets = {
            "androidSigning": False,
            "windowsSigning": False,
            "backupEncryption": False,
            "remoteSsh": False,
        }
        with (
            patch.object(runner, "_docker_info", return_value={"reachable": False, "version": "offline"}),
            patch.object(runner, "_tool_inventory", return_value=tools),
            patch.object(runner, "_secret_readiness", return_value=secrets),
            patch.object(runner, "_workspace_disk", return_value={"totalBytes": 1}),
            patch.object(runner, "_git_commit", return_value="test"),
            patch.object(runner, "_docker_storage") as slow_storage,
        ):
            capabilities = host._collect_capabilities()
        slow_storage.assert_not_called()
        self.assertEqual(capabilities["storage"], {})

    def test_storage_collection_runs_on_its_own_background_loop(self) -> None:
        host = runner.HostRunner(_UnusedAPI(), "runner-unit-test")
        sample = {"sampledAt": "test", "items": [{"type": "Images"}]}
        with (
            patch.object(runner, "SLOW_CAPABILITY_SECONDS", 0.01),
            patch.object(runner, "_docker_storage", return_value=sample),
        ):
            thread = threading.Thread(target=host._storage_loop, daemon=True)
            thread.start()
            deadline = time.monotonic() + 1
            while not host.cached_storage and time.monotonic() < deadline:
                time.sleep(0.01)
            host.stopping.set()
            thread.join(timeout=1)
        self.assertEqual(host.cached_storage, sample)
        self.assertFalse(thread.is_alive())


if __name__ == "__main__":
    unittest.main()
