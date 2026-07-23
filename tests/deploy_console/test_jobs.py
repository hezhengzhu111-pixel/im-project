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
        self.assertEqual([line for _, line, _stage in restored.lines][-3:-1], ["first", "second"])
        self.assertEqual(restored.operator, "unit-test")

    def test_queued_cancel_is_persisted(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command("doctor"))
        manager.cancel(job.id)
        restored = JobManager(workspace=self.workspace).get(job.id)
        self.assertEqual(restored.status, "cancelled")
        self.assertTrue(restored.cancel_requested)
        self.assertLess(restored.progress, 100)
        self.assertEqual(restored.pipeline["completedSubtasks"], 0)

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

    def test_selective_rebuild_evidence_is_structured_and_persisted(self) -> None:
        manager = JobManager(workspace=self.workspace)
        request = {
            "action": "deploy",
            "profile": "local",
            "options": {"rebuild": True, "services": ["im-mysql", "im-api-server"]},
            "operator": "unit-test",
            "reason": "rebuild-evidence",
        }
        command = PreparedCommand(
            "deploy",
            "local",
            ("python", "imctl.py", "--yes", "dev", "--rebuild"),
            "RESET LOCAL DATABASE",
            "host",
            request,
        )
        job = manager.submit(command)
        manager.claim("runner-evidence")
        manager.append_logs(
            job.id,
            "runner-evidence",
            [
                "[REBUILD] Phase 1/6: preflight",
                "[REBUILD] Phase 2/6: cleanup selected services",
                "[LOCAL-REBUILD RUNTIME] removing: local-im-mysql-1, sit-im-api-server-1",
                "[DB] importing D:\\project\\sql\\mysql8\\init_all.sql",
                "[DB] Applying migration: 20260720_security",
                "[REBUILD] Phase 6/6: final health verification",
                "[REBUILD] Health im-mysql: ready (healthy)",
            ],
            phase="running",
            progress=20,
        )
        manager.complete(
            job.id,
            "runner-evidence",
            exit_code=0,
            status="succeeded",
            execution={
                "imageDigests": {
                    "before": {"im-api-server": "sha256:old"},
                    "after": {"im-api-server": "sha256:new"},
                },
                "rebuiltContainers": [
                    {
                        "service": "im-api-server",
                        "before": "old-container",
                        "after": "new-container",
                    }
                ],
            },
        )

        restored = JobManager(workspace=self.workspace).get(job.id)
        evidence = restored.public()["execution"]
        self.assertEqual(evidence["selectedServices"], ["im-mysql", "im-api-server"])
        self.assertEqual(
            evidence["removedContainers"],
            ["local-im-mysql-1", "sit-im-api-server-1"],
        )
        self.assertIn("init_all.sql", evidence["sqlFiles"])
        self.assertIn("20260720_security.sql", evidence["sqlFiles"])
        self.assertEqual(evidence["finalHealth"]["im-mysql"]["status"], "ready")
        self.assertEqual(evidence["phases"][-1]["status"], "succeeded")
        self.assertEqual(
            evidence["imageDigests"]["after"]["im-api-server"], "sha256:new"
        )
        self.assertEqual(
            evidence["rebuiltContainers"][0]["after"], "new-container"
        )

    def test_settings_and_telemetry_are_persistent_filtered_snapshots(self) -> None:
        manager = JobManager(workspace=self.workspace)
        with self.assertRaisesRegex(ValueError, "1、2、5、10 或 30"):
            manager.update_settings(telemetry_interval_seconds=3)
        manager.update_settings(telemetry_interval_seconds=5)
        telemetry = {
            "sampledAt": "2026-07-20T01:02:03+00:00",
            "docker": {"reachable": True, "version": "test"},
            "host": {"workspaceDisk": {"totalBytes": 100}},
            "storage": {"items": [{"type": "Images", "sizeBytes": 10}]},
            "containers": {
                "local": [{"id": "abc123", "service": "im-api-server", "state": "running"}],
                "sit": [{"id": "def456", "service": "im-api-server", "state": "running"}],
                "prod": [],
            },
            "metrics": {
                "sampledAt": "2026-07-20T01:02:03+00:00",
                "containers": [
                    {"id": "abc123", "cpuPercentValue": 1.5},
                    {"id": "def456", "cpuPercentValue": 2.5},
                ],
            },
            "capabilities": {"readiness": {}},
        }
        manager.update_telemetry("runner-telemetry", telemetry)
        snapshot = manager.telemetry_snapshot("local")
        self.assertEqual(snapshot["settings"]["telemetryIntervalSeconds"], 5)
        self.assertEqual([item["id"] for item in snapshot["containers"]], ["abc123"])
        self.assertEqual([item["id"] for item in snapshot["metrics"]["containers"]], ["abc123"])
        restored = JobManager(workspace=self.workspace)
        self.assertEqual(restored.settings()["telemetryIntervalSeconds"], 5)

    def test_complete_history_is_replayed_in_bounded_pages(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command())
        manager.claim("runner-history")
        expected = [f"line-{index:04d}" for index in range(5105)]
        for offset in range(0, len(expected), 500):
            manager.append_logs(
                job.id,
                "runner-history",
                expected[offset : offset + 500],
            )
        manager.complete(job.id, "runner-history", exit_code=0, status="succeeded")
        restored_manager = JobManager(workspace=self.workspace)
        restored = restored_manager.get(job.id)
        first = restored_manager.events_after(restored, 0)
        second = restored_manager.events_after(restored, 1000)
        sixth = restored_manager.events_after(restored, 5000)
        self.assertEqual(len(first["lines"]), 1000)
        self.assertEqual(
            first["lines"][0],
            {"sequence": 1, "line": "line-0000", "stageId": None},
        )
        self.assertEqual(second["lines"][0]["line"], "line-1000")
        self.assertEqual(sixth["lines"][0]["line"], "line-5000")
        self.assertEqual(sixth["lines"][-1]["line"], "[CONSOLE] Task finished: succeeded (exit 0)")

    def test_pipeline_progress_and_stage_log_index_survive_restart(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command("status"))
        manager.claim("runner-pipeline")
        manager.update_progress(
            job.id,
            "runner-pipeline",
            {"scope": "stage", "id": "preflight", "status": "succeeded"},
        )
        manager.update_progress(
            job.id,
            "runner-pipeline",
            {"scope": "stage", "id": "execute", "status": "running"},
        )
        manager.update_progress(
            job.id,
            "runner-pipeline",
            {
                "scope": "subtask",
                "parentId": "execute",
                "id": "compose-ps",
                "label": "Compose 状态",
                "status": "running",
                "progress": 25,
            },
        )
        manager.append_logs(
            job.id,
            "runner-pipeline",
            entries=[{"line": "scoped output", "stageId": "execute"}],
        )
        running = manager.get(job.id).public()
        self.assertGreater(running["progress"], 0)
        self.assertLess(running["progress"], 100)
        manager.update_progress(
            job.id,
            "runner-pipeline",
            {
                "scope": "subtask",
                "parentId": "execute",
                "id": "compose-ps",
                "status": "succeeded",
            },
        )
        manager.update_progress(
            job.id,
            "runner-pipeline",
            {"scope": "stage", "id": "execute", "status": "succeeded"},
        )
        manager.update_progress(
            job.id,
            "runner-pipeline",
            {"scope": "stage", "id": "verify", "status": "succeeded"},
        )
        manager.complete(job.id, "runner-pipeline", exit_code=0, status="succeeded")

        restored_manager = JobManager(workspace=self.workspace)
        restored = restored_manager.get(job.id)
        self.assertEqual(restored.progress, 100)
        self.assertEqual(restored.pipeline["completedSubtasks"], restored.pipeline["totalSubtasks"])
        replay = restored_manager.events_after(restored, 0)
        scoped = next(item for item in replay["lines"] if item["line"] == "scoped output")
        self.assertEqual(scoped["stageId"], "execute")

    def test_pipeline_rejects_unknown_and_terminal_state_reversal(self) -> None:
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(self.command("status"))
        manager.claim("runner-policy")
        with self.assertRaisesRegex(ValueError, "阶段未登记"):
            manager.update_progress(
                job.id,
                "runner-policy",
                {"scope": "stage", "id": "shell-injection", "status": "running"},
            )
        manager.update_progress(
            job.id,
            "runner-policy",
            {"scope": "stage", "id": "preflight", "status": "succeeded"},
        )
        with self.assertRaisesRegex(ValueError, "不能改变状态"):
            manager.update_progress(
                job.id,
                "runner-policy",
                {"scope": "stage", "id": "preflight", "status": "running"},
            )
        manager.update_progress(
            job.id,
            "runner-policy",
            {"scope": "stage", "id": "execute", "status": "running"},
        )
        with self.assertRaisesRegex(ValueError, "不能回到等待状态"):
            manager.update_progress(
                job.id,
                "runner-policy",
                {"scope": "stage", "id": "execute", "status": "pending"},
            )
        with self.assertRaisesRegex(ValueError, "至多 240"):
            manager.update_progress(
                job.id,
                "runner-policy",
                {
                    "scope": "stage",
                    "id": "execute",
                    "status": "running",
                    "detail": "x" * 241,
                },
            )

    def test_deploy_pipeline_is_option_aware(self) -> None:
        request = {
            "action": "deploy",
            "profile": "local",
            "options": {"rebuild": False, "recompile": False},
            "operator": "unit-test",
            "reason": "pipeline-template",
        }
        command = PreparedCommand(
            "deploy", "local", ("python", "imctl.py", "dev"), None, "host", request
        )
        manager = JobManager(workspace=self.workspace)
        job = manager.submit(command)
        pipeline = job.pipeline
        stages = {stage["id"]: stage for stage in pipeline["stages"]}
        self.assertEqual(stages["compile"]["status"], "skipped")
        self.assertEqual(stages["compile"]["durationMs"], 0)
        self.assertEqual(
            [item["id"] for item in stages["applications"]["subtasks"]][:2],
            ["im-server", "im-api-server"],
        )
        self.assertNotIn(
            "im-spring-ai",
            [item["id"] for item in stages["applications"]["subtasks"]],
        )
        manager.claim("runner-skip-timing")
        manager.update_progress(
            job.id,
            "runner-skip-timing",
            {
                "scope": "stage",
                "id": "compile",
                "status": "skipped",
                "detail": "复用镜像。",
            },
        )
        compile_stage = next(
            stage for stage in manager.get(job.id).pipeline["stages"]
            if stage["id"] == "compile"
        )
        self.assertEqual(compile_stage["durationMs"], 0)


if __name__ == "__main__":
    unittest.main()
