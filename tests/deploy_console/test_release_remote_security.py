from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deploy_system import builder, releases, remote


class BuilderManifestTests(unittest.TestCase):
    def test_docker_build_records_every_image_without_tar_packaging(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            manifest = Path(temporary) / "manifest.json"
            config = mock.Mock(project_dir=Path(temporary))
            services = list(builder.DOCKER_IMAGES)
            with (
                mock.patch.object(builder.paths, "MANIFEST_FILE", manifest),
                mock.patch.object(builder, "compose_base_command", return_value=["docker", "compose"]),
                mock.patch.object(builder, "run_command") as run_command,
            ):
                builder.build_docker_images(config, services, package_images=False)

            run_command.assert_called_once()
            data = json.loads(manifest.read_text(encoding="utf-8"))
            self.assertEqual(data["docker_image_names"], builder.DOCKER_IMAGES)
            self.assertEqual(
                set(data["docker_image_names"]), set(releases.APPLICATION_SERVICES)
            )
            self.assertEqual(data["docker_image_tar_paths"], {})


class ReleaseEvidenceTests(unittest.TestCase):
    def test_gate_evidence_must_match_commit_and_clean_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            report_root = Path(temporary)
            test_root = report_root / "test"
            test_root.mkdir()
            for name in releases.REQUIRED_GATES:
                (test_root / f"test-{name}.json").write_text(
                    json.dumps(
                        {
                            "commit": "candidate",
                            "worktree_dirty": False,
                            "generated_at": "2026-07-19T00:00:00+00:00",
                            "summary": {"pass": 1, "fail": 0, "skip": 0},
                        }
                    ),
                    encoding="utf-8",
                )
            with mock.patch.object(releases.paths, "REPORTS_DIR", report_root):
                evidence = releases._required_gate_evidence("candidate")
                self.assertTrue(all(item["passed"] for item in evidence.values()))

                stale = json.loads((test_root / "test-pr-fast.json").read_text(encoding="utf-8"))
                stale["commit"] = "old-commit"
                (test_root / "test-pr-fast.json").write_text(json.dumps(stale), encoding="utf-8")
                evidence = releases._required_gate_evidence("candidate")
                self.assertFalse(evidence["pr-fast"]["passed"])

                stale["commit"] = "candidate"
                stale["worktree_dirty"] = True
                (test_root / "test-pr-fast.json").write_text(json.dumps(stale), encoding="utf-8")
                evidence = releases._required_gate_evidence("candidate")
                self.assertFalse(evidence["pr-fast"]["passed"])

    def test_release_rejects_test_signed_client_packages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            dist = Path(temporary)
            android = dist / "packages" / "android" / "client.apk"
            windows = dist / "packages" / "windows" / "client-setup.exe"
            android.parent.mkdir(parents=True)
            windows.parent.mkdir(parents=True)
            for package in (android, windows):
                package.write_bytes(b"signed-package")
                package.with_suffix(package.suffix + ".json").write_text(
                    json.dumps(
                        {
                            "name": package.name,
                            "commit": "candidate"[:12],
                            "size": package.stat().st_size,
                            "sha256": releases._sha256(package),
                            "signatureStatus": "test-signed",
                        }
                    ),
                    encoding="utf-8",
                )
            with mock.patch.object(releases.paths, "DIST_DIR", dist):
                with self.assertRaisesRegex(SystemExit, "production-signed"):
                    releases._verify_production_client_packages("candidate")

                for package in (android, windows):
                    metadata_path = package.with_suffix(package.suffix + ".json")
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    metadata["signatureStatus"] = "production-signed"
                    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
                releases._verify_production_client_packages("candidate")


class RemoteTargetTests(unittest.TestCase):
    def test_remote_target_forbids_root_and_secret_path_escape(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            secret_root = Path(temporary)
            for name in ("id_ed25519", "known_hosts", "prod.env"):
                (secret_root / name).write_text("acceptance\n", encoding="utf-8")
            config = secret_root / "remote-production.json"
            payload = {
                "host": "prod.example.test",
                "user": "root",
                "port": 22,
                "identityFile": "id_ed25519",
                "knownHostsFile": "known_hosts",
                "environmentFile": "prod.env",
                "remoteDir": "/srv/im-project",
                "projectName": "im-prod",
            }
            config.write_text(json.dumps(payload), encoding="utf-8")
            with (
                mock.patch.object(remote, "SECRET_DIR", secret_root),
                mock.patch.object(remote, "CONFIG_FILE", config),
            ):
                with self.assertRaisesRegex(SystemExit, "non-root"):
                    remote._load_target()

                payload["user"] = "imdeploy"
                payload["identityFile"] = "../id_ed25519"
                config.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaisesRegex(SystemExit, "under build/runtime/secrets"):
                    remote._load_target()

                payload["identityFile"] = "id_ed25519"
                config.write_text(json.dumps(payload), encoding="utf-8")
                target = remote._load_target()
                self.assertEqual(target["user"], "imdeploy")
                self.assertEqual(target["remoteDir"], "/srv/im-project")


if __name__ == "__main__":
    unittest.main()
