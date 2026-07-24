from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from deploy_system import builder
from deploy_system import cli
from deploy_system import packaging


ROOT = Path(__file__).resolve().parents[2]


class ClientBuildConfigTests(unittest.TestCase):
    def _resolve(self, values: dict[str, str], *, profile: str = "release"):
        identity = {
            "IM_CLIENT_APP_NAME": "Acme Messenger",
            "IM_CLIENT_PUBLISHER": "Acme Corporation",
            "IM_CLIENT_WINDOWS_APP_ID": "{5A54D8A4-47F0-4C4A-8CBA-FD7E1499A41F}",
            "IM_CLIENT_WINDOWS_AUMID": "Acme.Messenger.Desktop",
            "IM_CLIENT_TOAST_ACTIVATOR_GUID": "{0C0ADBEF-6A44-4B5D-A295-86F6C65AB92E}",
            "IM_CLIENT_URI_SCHEME": "acme-im",
            "IM_CLIENT_WINDOW_POLICY": "tray-on-close",
            "IM_CLIENT_TRACE_ID": "cc-123-1",
        }
        identity.update(values)
        with tempfile.TemporaryDirectory() as temporary:
            flutter_work = Path(temporary) / "flutter"
            app_dir = flutter_work / "apps" / "desktop"
            app_dir.mkdir(parents=True)
            (app_dir / "pubspec.yaml").write_text(
                "name: im_desktop\nversion: 1.2.3+45\n",
                encoding="utf-8",
            )
            with (
                mock.patch.object(builder.paths, "FLUTTER_WORK", flutter_work),
                mock.patch.object(builder, "_git_commit", return_value="a" * 40),
            ):
                return builder.resolve_desktop_build_config(
                    "sit" if profile == "release" else "local",
                    profile,
                    environment=identity,
                )

    def test_release_config_generates_explicit_dart_defines(self) -> None:
        config = self._resolve(
            {
                "IM_CLIENT_API_BASE_URL": "https://api.sit.acme.internal/",
                "IM_CLIENT_WS_BASE_URL": "wss://ws.sit.acme.internal/",
                "IM_CLIENT_ENDPOINT_ID": "sit-primary",
            }
        )

        self.assertEqual(config.api_base_url, "https://api.sit.acme.internal")
        self.assertEqual(config.ws_base_url, "wss://ws.sit.acme.internal")
        self.assertIn(
            "--dart-define=API_BASE_URL=https://api.sit.acme.internal",
            config.dart_defines(),
        )
        self.assertIn("--dart-define=BUILD_COMMIT=" + "a" * 40, config.dart_defines())
        self.assertIn(
            "--dart-define=WINDOWS_AUMID=Acme.Messenger.Desktop",
            config.dart_defines(),
        )
        self.assertIn(
            "--dart-define=WINDOW_POLICY=tray-on-close",
            config.dart_defines(),
        )
        self.assertIn(
            "--dart-define=CLIENT_TRACE_ID=cc-123-1",
            config.dart_defines(),
        )
        self.assertNotIn("apiBaseUrl", config.metadata())
        self.assertEqual(config.metadata()["endpointId"], "sit-primary")
        self.assertEqual(config.metadata()["traceId"], "cc-123-1")

    def test_release_rejects_missing_cleartext_loopback_and_test_domains(self) -> None:
        invalid_values = (
            {},
            {
                "IM_CLIENT_API_BASE_URL": "http://api.acme.internal",
                "IM_CLIENT_WS_BASE_URL": "ws://ws.acme.internal",
                "IM_CLIENT_ENDPOINT_ID": "sit-primary",
            },
            {
                "IM_CLIENT_API_BASE_URL": "https://127.0.0.1:8082",
                "IM_CLIENT_WS_BASE_URL": "wss://localhost:8083",
                "IM_CLIENT_ENDPOINT_ID": "sit-primary",
            },
            {
                "IM_CLIENT_API_BASE_URL": "https://api.example.com",
                "IM_CLIENT_WS_BASE_URL": "wss://ws.example.com",
                "IM_CLIENT_ENDPOINT_ID": "sit-primary",
            },
        )
        for values in invalid_values:
            with self.subTest(values=values), self.assertRaises(ValueError):
                self._resolve(values)

    def test_debug_defaults_are_explicit_local_dart_defines(self) -> None:
        config = self._resolve({}, profile="debug")
        self.assertEqual(config.api_base_url, "http://127.0.0.1:8082")
        self.assertEqual(config.endpoint_id, "local-loopback")

    def test_release_rejects_placeholder_or_missing_windows_identity(self) -> None:
        endpoints = {
            "IM_CLIENT_API_BASE_URL": "https://api.sit.acme.internal",
            "IM_CLIENT_WS_BASE_URL": "wss://ws.sit.acme.internal",
            "IM_CLIENT_ENDPOINT_ID": "sit-primary",
        }
        with self.assertRaisesRegex(ValueError, "product branding"):
            self._resolve({**endpoints, "IM_CLIENT_APP_NAME": "IM Client"})
        with self.assertRaisesRegex(ValueError, "configured explicitly"):
            self._resolve({**endpoints, "IM_CLIENT_WINDOWS_AUMID": ""})
        with self.assertRaisesRegex(ValueError, "IM_CLIENT_WINDOW_POLICY"):
            self._resolve({**endpoints, "IM_CLIENT_WINDOW_POLICY": "ask-user"})

    def test_release_artifact_scan_reports_unsafe_markers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "client.exe").write_bytes(b"prefix http://localhost suffix")
            with self.assertRaisesRegex(RuntimeError, "localhost"):
                builder.scan_release_artifacts(root)

    def test_metadata_writer_omits_endpoint_urls(self) -> None:
        config = self._resolve(
            {
                "IM_CLIENT_API_BASE_URL": "https://api.sit.acme.internal",
                "IM_CLIENT_WS_BASE_URL": "wss://ws.sit.acme.internal",
                "IM_CLIENT_ENDPOINT_ID": "sit-primary",
            }
        )
        with tempfile.TemporaryDirectory() as temporary:
            metadata_path = builder._write_client_build_metadata(
                Path(temporary),
                config,
            )
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        self.assertNotIn("apiBaseUrl", metadata)
        self.assertNotIn("wsBaseUrl", metadata)
        self.assertEqual(metadata["endpointId"], "sit-primary")

    def test_installer_registers_approved_identity_shortcut_and_protocol(self) -> None:
        config = self._resolve(
            {
                "IM_CLIENT_API_BASE_URL": "https://api.sit.acme.internal",
                "IM_CLIENT_WS_BASE_URL": "wss://ws.sit.acme.internal",
                "IM_CLIENT_ENDPOINT_ID": "sit-primary",
            }
        )
        script = packaging._inno_script(
            Path(r"C:\build\client"),
            Path(r"C:\build\output"),
            "setup",
            "1.2.3",
            config,
        )

        self.assertIn("AppName=Acme Messenger", script)
        self.assertIn('AppUserModelID: "Acme.Messenger.Desktop"', script)
        self.assertIn(r"Software\Classes\acme-im\shell\open\command", script)
        self.assertNotIn("AppName=IM Client", script)


class BuildWrapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location("isolated_build_wrapper", ROOT / "scripts" / "build.py")
        assert spec is not None and spec.loader is not None
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def test_wrapper_defaults_to_sit_profile(self) -> None:
        command = self.module.build_command(["--skip-desktop"])
        self.assertEqual(command[2:5], ["--profile", "sit", "build"])
        self.assertEqual(command[-1], "--skip-desktop")

    def test_wrapper_moves_explicit_profile_before_subcommand(self) -> None:
        command = self.module.build_command(["--clean", "--profile", "prod"])
        self.assertEqual(command[2:5], ["--profile", "prod", "build"])
        self.assertEqual(command[-1], "--clean")


class PackagingCliTests(unittest.TestCase):
    def test_desktop_package_receives_selected_profile(self) -> None:
        profile = mock.Mock(profile="sit")
        with (
            mock.patch.object(cli, "load_profile", return_value=profile),
            mock.patch.object(cli, "activate_profile_environment") as activate,
            mock.patch.object(cli, "package_desktop") as package,
        ):
            cli.main(
                [
                    "--profile",
                    "sit",
                    "package",
                    "desktop",
                    "--test-signing",
                    "--no-install",
                ]
            )

        activate.assert_called_once_with(profile)
        package.assert_called_once_with(
            environment="sit",
            test_signing=True,
            install_dependencies=False,
            install_test=False,
        )


if __name__ == "__main__":
    unittest.main()
