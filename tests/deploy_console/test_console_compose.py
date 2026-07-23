from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy" / "console" / "docker-compose.yml"


class ConsoleComposeTests(unittest.TestCase):
    def test_token_authentication_uses_an_in_page_dialog(self) -> None:
        script = (ROOT / "deploy" / "console" / "static" / "app.js").read_text(
            encoding="utf-8"
        )
        markup = (ROOT / "deploy" / "console" / "static" / "index.html").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("window.prompt", script)
        self.assertIn("requestAccessToken", script)
        self.assertIn('id="tokenDialog"', markup)
        self.assertIn('id="tokenInput"', markup)
        self.assertIn('type="password"', markup)

    def test_console_uses_four_page_workbench_and_selective_rebuild(self) -> None:
        script = (ROOT / "deploy" / "console" / "static" / "app.js").read_text(
            encoding="utf-8"
        )
        markup = (ROOT / "deploy" / "console" / "static" / "index.html").read_text(
            encoding="utf-8"
        )
        for view in ("overview", "deploy", "delivery", "operations"):
            self.assertIn(f'data-view="{view}"', markup)
            self.assertIn(f'id="view-{view}"', markup)
        self.assertIn('id="rebuildServiceGrid"', markup)
        self.assertIn('id="rebuildPlanButton"', markup)
        self.assertIn("rebuildServices", script)
        self.assertIn("RESET LOCAL DATABASE", script)
        self.assertIn('id="telemetryInterval"', markup)
        self.assertIn('id="dockerStorage"', markup)
        self.assertIn('id="recompileOption"', markup)
        self.assertIn('id="serviceHealthRing"', markup)
        self.assertIn('id="serviceTopology"', markup)
        self.assertIn('id="pipelineStages"', markup)
        self.assertIn('id="pipelineDetail"', markup)
        self.assertIn("streamServiceLogs(options.service", script)
        self.assertIn("formatDateTimeWithSeconds", script)
        self.assertIn("buildTopologyAggregates", script)
        self.assertIn("selectPipelineStage", script)
        self.assertNotIn("elapsed / max(timeout", (ROOT / "scripts" / "deploy_console_runner.py").read_text(encoding="utf-8"))

    def test_rendered_compose_has_no_source_or_docker_socket_mount(self) -> None:
        docker = shutil.which("docker")
        self.assertIsNotNone(docker, "Docker is required for the deploy-console gate")
        environment = dict(os.environ)
        environment.update(
            {"DEPLOY_CONSOLE_TOKEN": "a" * 48, "DEPLOY_RUNNER_TOKEN": "b" * 48}
        )
        result = subprocess.run(
            [docker, "compose", "-f", str(COMPOSE), "config"],
            cwd=str(ROOT),
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        rendered = yaml.safe_load(result.stdout)
        service = rendered["services"]["deploy-console"]
        self.assertNotIn("deploy-console-init", rendered["services"])
        self.assertEqual(service["user"], "deploy-console")
        mounts = service.get("volumes", [])
        serialized = json_text = str(mounts).replace("\\", "/")
        self.assertNotIn("docker.sock", serialized)
        self.assertNotIn("target': '/workspace'", serialized)
        self.assertTrue(all("/build" in str(mount.get("source", "")).replace("\\", "/") for mount in mounts))
        self.assertIn("/healthz", " ".join(service["healthcheck"]["test"]))
        dockerfile = (ROOT / "deploy" / "console" / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER deploy-console", dockerfile)
        self.assertNotIn("docker-cli", dockerfile)


if __name__ == "__main__":
    unittest.main()
