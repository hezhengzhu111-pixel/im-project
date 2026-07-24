import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / "tests" / "e2e" / "web_windows_commercial.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("web_windows_commercial", RUNNER)
    if spec is None or spec.loader is None:
        raise RuntimeError("unable to load Web-Windows runner")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class WebWindowsCommercialGateTests(unittest.TestCase):
    def test_required_real_ui_scenarios_are_fail_closed(self) -> None:
        module = _load_runner()
        self.assertEqual(
            set(module.SCENARIO_NAMES),
            {
                "sit_backend_ready",
                "real_clients_ready",
                "register_and_login",
                "four_device_identity_matrix",
                "friend_request_and_accept",
                "private_chat_open",
                "private_e2ee_negotiate",
                "peer_multidevice_delivery",
                "own_device_b_delivery",
                "own_device_a_delivery",
                "read_receipt",
                "message_recall",
                "file_delivery",
                "windows_notification_activation",
                "group_chat_delivery",
                "history_after_relogin",
                "logout_and_evidence",
            },
        )

    def test_runner_uses_real_builds_and_protects_evidence(self) -> None:
        text = RUNNER.read_text(encoding="utf-8")
        self.assertIn('metadata.get("signatureStatus") != "production-signed"', text)
        self.assertIn("sync_playwright", text)
        self.assertIn('options.automation_name = "NovaWindows"', text)
        self.assertIn('"--log-filters"', text)
        self.assertNotIn("page_source", text)
        self.assertNotIn("tracing.start", text)
        self.assertNotIn("print(exc", text)

    def test_dependencies_and_required_check_are_pinned(self) -> None:
        requirements = (
            ROOT / "tests" / "e2e" / "requirements-web-windows.txt"
        ).read_text(encoding="utf-8")
        workflow = (
            ROOT / ".github" / "workflows" / "commercial-candidate-gate.yml"
        ).read_text(encoding="utf-8")
        entrypoint = (ROOT / "tests" / "test.py").read_text(encoding="utf-8")
        self.assertIn("playwright==1.61.0", requirements)
        self.assertIn("Appium-Python-Client==5.3.1", requirements)
        self.assertIn("runs-on: [self-hosted, Windows, X64, im-commercial-ui]", workflow)
        self.assertIn("python tests/test.py web-windows-e2e", workflow)
        self.assertIn('"web-windows-e2e"', entrypoint)

    def test_probe_values_are_opaque_and_not_in_report_schema(self) -> None:
        module = _load_runner()
        probes = module.Probes.for_run("cc-123-1")
        self.assertEqual(len(set(probes.__dict__.values())), 8)
        self.assertNotIn("password", RUNNER.read_text(encoding="utf-8").split("payload = {", 1)[1].split("encoded =", 1)[0].lower())

    def test_runner_requires_two_web_contexts_and_both_own_device_paths(self) -> None:
        text = RUNNER.read_text(encoding="utf-8")
        settings_dialog = (
            ROOT
            / "flutter"
            / "packages"
            / "shared_features"
            / "lib"
            / "src"
            / "settings"
            / "presentation"
            / "widgets"
            / "e2ee_recovery_dialogs.dart"
        ).read_text(encoding="utf-8")
        message_bubble = (
            ROOT
            / "flutter"
            / "packages"
            / "shared_features"
            / "lib"
            / "src"
            / "chat"
            / "presentation"
            / "widgets"
            / "message_bubble.dart"
        ).read_text(encoding="utf-8")
        self.assertIn('WebClient(page_a, recorder, "web-a")', text)
        self.assertIn('WebClient(page_b, recorder, "web-b")', text)
        self.assertIn('"four_device_identity_matrix"', text)
        self.assertIn('"own_device_a_delivery"', text)
        self.assertIn('"own_device_b_delivery"', text)
        self.assertIn('verify_e2ee_device_count(windows, 2)', text)
        self.assertIn('verify_e2ee_device_count(web_a, 2)', text)
        self.assertIn('verify_e2ee_device_count(web_b, 2)', text)
        self.assertIn('windows.wait_id("im.chat.message.recalled")', text)
        self.assertIn("im.settings.e2ee.devices.close", settings_dialog)
        self.assertIn("im.chat.message.recalled", message_bubble)

    def test_client_log_redaction_removes_credentials_content_and_paths(self) -> None:
        module = _load_runner()
        probes = module.Probes.for_run("cc-123-1")
        with tempfile.TemporaryDirectory() as temporary:
            report_dir = Path(temporary)
            module.REPORT_DIR = report_dir
            config = module.GateConfig(
                api_base="https://api.sit.internal",
                ws_base="wss://ws.sit.internal",
                web_dist=report_dir,
                windows_installer=report_dir / "setup.exe",
                test_file=report_dir / "probe.bin",
                username_a="web_user",
                password_a="credential-a-123",
                username_b="windows_user",
                password_b="credential-b-123",
                run_id="cc-123-1",
                app_name="Acme Messenger",
                appium_version="3.5.2",
                nova_version="1.2.3",
                manage_sit=False,
            )
            log = report_dir / "desktop-client-sanitized.log"
            log.write_text(
                "password=credential-a-123 "
                f"{probes.private_message} Bearer raw.token C:\\Users\\name\\file.dart",
                encoding="utf-8",
            )

            module.sanitize_client_logs(config, probes)
            sanitized = log.read_text(encoding="utf-8")

        self.assertNotIn("credential-a-123", sanitized)
        self.assertNotIn(probes.private_message, sanitized)
        self.assertNotIn("raw.token", sanitized)
        self.assertNotIn("C:\\Users", sanitized)


if __name__ == "__main__":
    unittest.main()
