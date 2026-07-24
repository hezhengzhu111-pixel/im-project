from __future__ import annotations

import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = ROOT / ".github" / "workflows"


class CiToolchainTests(unittest.TestCase):
    def test_workflows_parse_and_do_not_use_floating_toolchains(self) -> None:
        for workflow in sorted(WORKFLOW_DIR.glob("*.yml")):
            with self.subTest(workflow=workflow.name):
                text = workflow.read_text(encoding="utf-8")
                self.assertIsInstance(yaml.safe_load(text), dict)
                self.assertNotIn("dtolnay/rust-toolchain@stable", text)
                self.assertNotIn("channel: stable", text)
                self.assertNotRegex(text, r"python-version:\s*['\"]?3\.12['\"]?\s*$")
                if "subosito/flutter-action" in text:
                    self.assertRegex(
                        text, r"FLUTTER_VERSION:\s*['\"]3\.44\.0['\"]"
                    )
                if "dtolnay/rust-toolchain" in text:
                    self.assertRegex(
                        text, r"RUST_VERSION:\s*['\"]1\.95\.0['\"]"
                    )

    def test_linux_artifact_job_skips_windows_desktop(self) -> None:
        text = (WORKFLOW_DIR / "build-artifacts.yml").read_text(encoding="utf-8")
        self.assertIn("python scripts/build.py --skip-desktop", text)
        self.assertIn("runs-on: ubuntu-latest", text)

    def test_windows_release_job_uses_real_windows_runner_and_secure_inputs(self) -> None:
        text = (WORKFLOW_DIR / "windows-desktop-release.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("runs-on: windows-2022", text)
        self.assertIn("IM_CLIENT_API_BASE_URL", text)
        self.assertIn("IM_CLIENT_WS_BASE_URL", text)
        self.assertIn('StartsWith("https://")', text)
        self.assertIn('StartsWith("wss://")', text)
        self.assertIn('package", "desktop"', text)
        self.assertIn('"--install-test"', text)


if __name__ == "__main__":
    unittest.main()
