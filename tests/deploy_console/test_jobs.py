from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "deploy" / "console" / "app"
sys.path.insert(0, str(APP_DIR))

from commands import PreparedCommand  # noqa: E402
from jobs import JobManager  # noqa: E402


class PersistentJobTests(unittest.TestCase):
    def setUp(self) -> None:
        work = ROOT / "build" / "work"
        work.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=work)
        self.workspace = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def command(self, action: str = "status") -> PreparedCommand:
        request = {
            "action": action,
            "profile": "sit",
            "options": {},
            "operator": "unit-test",
            "reason": "persistence-test",
        }
        return PreparedCommand(action, "sit", ("python", "imctl.py", action), None, "host", request)

    def test_host_claim_logs_completion_and_restart_replay(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command())
        claimed = manager.claim("runner-test-1234")
        self.assertEqual(claimed.id, job.id)
        manager.append_logs(
            job.id,
            "runner-test-1234",
            ["first", "second"],
            command="python imctl.py status",
            phase="running",
            progress=50,
        )
        manager.complete(
            job.id,
            "runner-test-1234",
            exit_code=0,
            status="succeeded",
            build_id="build-1",
            artifacts=[{"name": "client.apk"}],
        )

        restored = JobManager(workspace=self.workspace).get(job.id)
        self.assertIsNotNone(restored)
        self.assertEqual(restored.status, "succeeded")
        self.assertEqual(restored.progress, 100)
        self.assertEqual(restored.build_id, "build-1")
        self.assertEqual([line for _, line in restored.lines][-3:-1], ["first", "second"])
        self.assertEqual(restored.operator, "unit-test")

    def test_queued_cancel_is_persisted(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command("doctor"))
        manager.cancel(job.id)
        restored = JobManager(workspace=self.workspace).get(job.id)
        self.assertEqual(restored.status, "cancelled")
        self.assertTrue(restored.cancel_requested)

    def test_running_job_resumes_for_same_runner_and_interrupts_for_replacement(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command("status"))
        manager.claim("runner-original")
        manager.shutdown()

        restored = JobManager(workspace=self.workspace)
        self.assertEqual(restored.get(job.id).status, "running")
        restored.heartbeat("runner-original", {"git": {"commit": "candidate"}})
        self.assertEqual(restored.get(job.id).status, "running")

        replacement = JobManager(workspace=self.workspace)
        replacement.heartbeat("runner-replacement", {})
        interrupted = replacement.get(job.id)
        self.assertEqual(interrupted.status, "interrupted")
        self.assertIn("did not resume", list(interrupted.lines)[-1][1])


if __name__ == "__main__":
    unittest.main()
