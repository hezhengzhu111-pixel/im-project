from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
APP_DIR = ROOT / "deploy" / "console" / "app"
sys.path.insert(0, str(APP_DIR))

from commands import CommandValidationError, prepare_command, public_catalog  # noqa: E402


class CommandPolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        work_root = ROOT / "build" / "work"
        work_root.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=work_root)
        self.workspace = Path(self.temp.name)
        script = self.workspace / "scripts" / "imctl.py"
        script.parent.mkdir(parents=True)
        script.write_text("# test entry\n", encoding="utf-8")
        env_dir = self.workspace / "build" / "runtime" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "local.env").write_text("# test only\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def prepare(self, payload):
        return prepare_command(
            payload,
            workspace=self.workspace,
            python_executable="/usr/bin/python3",
        )

    def test_catalog_exposes_explicit_service_topology(self) -> None:
        topology = public_catalog()["serviceTopology"]
        by_id = {item["id"]: item for item in topology}
        self.assertEqual(by_id["im-frontend"]["dependsOn"], ["im-api-server"])
        self.assertIn("im-mysql", by_id["im-api-server"]["dependsOn"])
        self.assertEqual(by_id["im-redis-private-hot"]["group"], "im-redis-private-hot")
        self.assertTrue(by_id["im-spring-ai"]["optional"])

    def test_local_deploy_uses_scene_command_and_fixed_flags(self) -> None:
        command = self.prepare(
            {
                "action": "deploy",
                "profile": "local",
                "options": {
                    "rebuild": True,
                    "services": ["im-api-server", "im-frontend"],
                    "no_ai": True,
                },
                "envFile": "local.env",
            }
        )
        self.assertEqual(command.action, "deploy")
        self.assertIn("dev", command.argv)
        self.assertIn("--rebuild", command.argv)
        self.assertIn("--services", command.argv)
        self.assertIn("im-api-server", command.argv)
        self.assertIn("im-frontend", command.argv)
        self.assertIn("--no-ai", command.argv)
        self.assertIn(str(self.workspace / "build" / "runtime" / "env" / "local.env"), command.argv)

    def test_local_rebuild_requires_explicit_unique_services(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "services"):
            self.prepare(
                {
                    "action": "deploy",
                    "profile": "local",
                    "options": {"rebuild": True},
                }
            )
        with self.assertRaisesRegex(CommandValidationError, "services"):
            self.prepare(
                {
                    "action": "deploy",
                    "profile": "local",
                    "options": {"rebuild": True, "services": []},
                }
            )
        with self.assertRaisesRegex(CommandValidationError, "重复"):
            self.prepare(
                {
                    "action": "deploy",
                    "profile": "local",
                    "options": {
                        "rebuild": True,
                        "services": ["im-frontend", "im-frontend"],
                    },
                }
            )

    def test_database_rebuild_requires_confirmation_and_global_yes(self) -> None:
        payload = {
            "action": "deploy",
            "profile": "local",
            "options": {"rebuild": True, "services": ["im-mysql"]},
        }
        with self.assertRaisesRegex(CommandValidationError, "RESET LOCAL DATABASE"):
            self.prepare(payload)
        payload["confirmation"] = "RESET LOCAL DATABASE"
        command = self.prepare(payload)
        self.assertIn("--yes", command.argv)
        self.assertEqual(command.argv[-3:], ("--rebuild", "--services", "im-mysql"))

    def test_selective_rebuild_is_local_only(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "LOCAL"):
            self.prepare(
                {
                    "action": "deploy",
                    "profile": "sit",
                    "options": {
                        "rebuild": True,
                        "services": ["im-frontend"],
                    },
                }
            )

    def test_production_deploy_requires_exact_confirmation(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "DEPLOY PROD"):
            self.prepare({"action": "deploy", "profile": "prod", "options": {}})
        command = self.prepare(
            {
                "action": "deploy",
                "profile": "prod",
                "options": {"no_build": False},
                "confirmation": "DEPLOY PROD",
            }
        )
        self.assertEqual(command.argv[-3:], ("up", "--all", "--no-build"))

    def test_full_deploy_recompile_policy_is_profile_scoped(self) -> None:
        local_fast = self.prepare(
            {
                "action": "deploy",
                "profile": "local",
                "options": {"rebuild": False, "recompile": False},
            }
        )
        self.assertNotIn("--build", local_fast.argv)
        local_build = self.prepare(
            {
                "action": "deploy",
                "profile": "local",
                "options": {"rebuild": False, "recompile": True},
            }
        )
        self.assertEqual(local_build.argv[-2:], ("dev", "--build"))
        with self.assertRaisesRegex(CommandValidationError, "SIT"):
            self.prepare(
                {
                    "action": "deploy",
                    "profile": "sit",
                    "options": {"recompile": False},
                }
            )
        sit = self.prepare(
            {
                "action": "deploy",
                "profile": "sit",
                "options": {"recompile": True},
            }
        )
        self.assertEqual(sit.argv[-1], "sit")
        with self.assertRaisesRegex(CommandValidationError, "PROD"):
            self.prepare(
                {
                    "action": "deploy",
                    "profile": "prod",
                    "options": {"recompile": True},
                    "confirmation": "DEPLOY PROD",
                }
            )

    def test_database_reset_confirmation_is_profile_scoped(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "RESET SIT DATABASE"):
            self.prepare({"action": "db_reset", "profile": "sit", "options": {}})
        command = self.prepare(
            {
                "action": "db_reset",
                "profile": "sit",
                "options": {},
                "confirmation": "RESET SIT DATABASE",
            }
        )
        self.assertEqual(command.argv[-3:], ("db", "reset", "--yes"))

    def test_service_name_cannot_inject_an_argument(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "非法服务名称"):
            self.prepare(
                {
                    "action": "restart",
                    "profile": "local",
                    "options": {"services": ["im-api-server; rm -rf /"]},
                }
            )

    def test_env_file_cannot_escape_runtime_directory(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "envFile"):
            self.prepare(
                {
                    "action": "doctor",
                    "profile": "local",
                    "options": {},
                    "envFile": "../../.env",
                }
            )

    def test_unknown_options_and_top_level_fields_are_rejected(self) -> None:
        with self.assertRaisesRegex(CommandValidationError, "不支持参数"):
            self.prepare(
                {"action": "status", "profile": "local", "options": {"shell": "id"}}
            )

    def test_packaging_backup_and_remote_commands_are_strictly_generated(self) -> None:
        android = self.prepare(
            {
                "action": "package_android",
                "profile": "sit",
                "options": {"test_signing": True},
            }
        )
        self.assertEqual(android.argv[-3:], ("package", "android", "--test-signing"))
        with self.assertRaisesRegex(CommandValidationError, "格式非法"):
            self.prepare(
                {
                    "action": "remote_deploy",
                    "profile": "prod",
                    "options": {"release_id": "release;whoami"},
                    "confirmation": "REMOTE DEPLOY release;whoami",
                }
            )
        restored = self.prepare(
            {
                "action": "backup_restore",
                "profile": "sit",
                "options": {"backup_id": "backup-123", "test_key": True, "no_safety_backup": False},
                "confirmation": "RESTORE backup-123",
            }
        )
        self.assertIn("backup-123", restored.argv)
        self.assertIn("--yes", restored.argv)
        remote_follow = self.prepare(
            {
                "action": "remote_logs",
                "profile": "prod",
                "options": {
                    "service": "im-api-server",
                    "tail": 321,
                    "follow": True,
                },
            }
        )
        self.assertEqual(
            remote_follow.argv[-6:],
            ("remote", "logs", "im-api-server", "--tail", "321", "--follow"),
        )
        with self.assertRaisesRegex(CommandValidationError, "不支持的请求字段"):
            self.prepare(
                {
                    "action": "status",
                    "profile": "local",
                    "options": {},
                    "command": "id",
                }
            )


if __name__ == "__main__":
    unittest.main()
