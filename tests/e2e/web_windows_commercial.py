#!/usr/bin/env python3
"""Fail-closed real Web <-> Windows commercial UI gate.

This runner intentionally uses the built Flutter Web application and an
installed Windows package. It never substitutes API clients for either UI.
Reports contain only allowlisted event codes and correlation identifiers; raw
exceptions, credentials, message probes, page sources, traces, and UI trees are
never persisted.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build"
REPORT_DIR = BUILD / "reports" / "e2e" / "web-windows-commercial"
RUNTIME_DIR = BUILD / "runtime" / "e2e" / "web-windows-commercial"
SAFE_ID = re.compile(r"^[a-zA-Z0-9._-]{3,64}$")
SCENARIO_NAMES = (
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
)


class GateFailure(RuntimeError):
    def __init__(self, code: str) -> None:
        if not SAFE_ID.fullmatch(code):
            code = "invalid_failure_code"
        super().__init__(code)
        self.code = code


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise GateFailure("required_environment_missing")
    return value


def _inside_build(path: Path) -> Path:
    resolved = path.resolve()
    try:
        resolved.relative_to(BUILD.resolve())
    except ValueError as exc:
        raise GateFailure("artifact_outside_build") from exc
    return resolved


def _secure_url(name: str, expected_scheme: str) -> str:
    value = _env(name).rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme != expected_scheme or not parsed.hostname:
        raise GateFailure(f"invalid_{name.lower()}")
    if parsed.hostname in {"localhost", "127.0.0.1", "::1"}:
        raise GateFailure(f"loopback_{name.lower()}")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise GateFailure(f"unsafe_{name.lower()}")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class GateConfig:
    api_base: str
    ws_base: str
    web_dist: Path
    windows_installer: Path
    test_file: Path
    username_a: str
    password_a: str
    username_b: str
    password_b: str
    run_id: str
    app_name: str
    appium_version: str
    nova_version: str
    manage_sit: bool

    @classmethod
    def from_environment(cls) -> "GateConfig":
        if platform.system() != "Windows":
            raise GateFailure("windows_runner_required")
        run_id = _env("IM_UI_E2E_RUN_ID")
        if not SAFE_ID.fullmatch(run_id):
            raise GateFailure("invalid_run_id")
        web_dist = _inside_build(Path(_env("IM_UI_E2E_WEB_DIST")))
        installer = _inside_build(Path(_env("IM_UI_E2E_WINDOWS_INSTALLER")))
        test_file = _inside_build(Path(_env("IM_UI_E2E_TEST_FILE")))
        if not (web_dist / "index.html").is_file():
            raise GateFailure("web_build_missing")
        if not installer.is_file() or installer.suffix.lower() != ".exe":
            raise GateFailure("windows_installer_missing")
        metadata_path = installer.with_suffix(installer.suffix + ".json")
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise GateFailure("installer_metadata_missing") from exc
        if metadata.get("signatureStatus") != "production-signed":
            raise GateFailure("production_signature_required")
        digest = _sha256_file(installer)
        if metadata.get("sha256") != digest:
            raise GateFailure("installer_digest_mismatch")
        if not test_file.is_file() or test_file.stat().st_size > 10 * 1024 * 1024:
            raise GateFailure("test_file_invalid")
        username_a = _env("IM_UI_E2E_USERNAME_A")
        username_b = _env("IM_UI_E2E_USERNAME_B")
        if username_a == username_b:
            raise GateFailure("accounts_must_differ")
        if not all(
            re.fullmatch(r"[A-Za-z0-9._-]{3,48}", value)
            for value in (username_a, username_b)
        ):
            raise GateFailure("invalid_test_username")
        password_a = _env("IM_UI_E2E_PASSWORD_A")
        password_b = _env("IM_UI_E2E_PASSWORD_B")
        if min(len(password_a), len(password_b)) < 12:
            raise GateFailure("weak_test_credential")
        appium_version = _env("IM_UI_E2E_APPIUM_VERSION")
        nova_version = _env("IM_UI_E2E_NOVA_VERSION")
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", appium_version):
            raise GateFailure("invalid_appium_version")
        if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", nova_version):
            raise GateFailure("invalid_nova_version")
        return cls(
            api_base=_secure_url("IM_UI_E2E_API_BASE_URL", "https"),
            ws_base=_secure_url("IM_UI_E2E_WS_BASE_URL", "wss"),
            web_dist=web_dist,
            windows_installer=installer,
            test_file=test_file,
            username_a=username_a,
            password_a=password_a,
            username_b=username_b,
            password_b=password_b,
            run_id=run_id,
            app_name=_env("IM_UI_E2E_APP_NAME"),
            appium_version=appium_version,
            nova_version=nova_version,
            manage_sit=os.environ.get("IM_UI_E2E_MANAGE_SIT", "0") == "1",
        )

    def redaction_values(self, probes: "Probes") -> list[str]:
        return [
            self.password_a,
            self.password_b,
            *probes.redaction_values(),
            self.test_file.name,
        ]


@dataclass(frozen=True)
class Probes:
    private_message: str
    own_device_a_message: str
    own_device_b_message: str
    recall_message: str
    notification_message: str
    group_message: str
    history_message: str
    group_name: str

    @classmethod
    def for_run(cls, run_id: str) -> "Probes":
        digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:12]
        return cls(
            private_message=f"probe-private-{digest}",
            own_device_a_message=f"probe-own-a-{digest}",
            own_device_b_message=f"probe-own-b-{digest}",
            recall_message=f"probe-recall-{digest}",
            notification_message=f"probe-notify-{digest}",
            group_message=f"probe-group-{digest}",
            history_message=f"probe-history-{digest}",
            group_name=f"e2e-group-{digest}",
        )

    def redaction_values(self) -> list[str]:
        return [
            self.private_message,
            self.own_device_a_message,
            self.own_device_b_message,
            self.recall_message,
            self.notification_message,
            self.group_message,
            self.history_message,
            self.group_name,
        ]


@dataclass
class ScenarioResult:
    name: str
    status: str
    duration_seconds: float
    failure_code: str | None = None


class Recorder:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.results: list[ScenarioResult] = []
        self.client_events: list[dict[str, str]] = []

    def event(self, client: str, code: str) -> None:
        if not SAFE_ID.fullmatch(client) or not SAFE_ID.fullmatch(code):
            raise GateFailure("unsafe_client_event")
        self.client_events.append(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "client": client,
                "code": code,
            }
        )

    def run(self, name: str, action: Callable[[], None]) -> None:
        started = time.monotonic()
        try:
            action()
        except GateFailure as exc:
            self.results.append(
                ScenarioResult(name, "FAIL", time.monotonic() - started, exc.code)
            )
            raise
        except Exception as exc:
            self.results.append(
                ScenarioResult(name, "FAIL", time.monotonic() - started, "ui_action_failed")
            )
            raise GateFailure("ui_action_failed") from exc
        self.results.append(
            ScenarioResult(name, "PASS", time.monotonic() - started)
        )

    def write(self, *, status: str, failure_code: str | None = None) -> None:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "schemaVersion": 1,
            "gate": "web-windows-commercial-ui",
            "status": status,
            "failureCode": failure_code,
            "runId": self.run_id,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "requiredScenarios": list(SCENARIO_NAMES),
            "results": [asdict(result) for result in self.results],
            "evidence": {
                "webAScreenshot": "web-a-logged-out.png" if status == "PASS" else None,
                "webBScreenshot": "web-b-logged-out.png" if status == "PASS" else None,
                "windowsScreenshot": "windows-logged-out.png" if status == "PASS" else None,
                "clientEventLog": "client-events.json",
                "backendCorrelationId": self.run_id,
            },
        }
        encoded = json.dumps(payload, ensure_ascii=False, indent=2)
        forbidden = re.compile(
            r"(?i)(password|bearer\s|access[_-]?token|refresh[_-]?token|private[_-]?key)"
        )
        if forbidden.search(encoded):
            raise GateFailure("unsafe_report_payload")
        (REPORT_DIR / "report.json").write_text(encoded + "\n", encoding="utf-8")
        (REPORT_DIR / "client-events.json").write_text(
            json.dumps(self.client_events, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        lines = [
            "# Real Web ↔ Windows commercial UI gate",
            "",
            f"- Status: **{status}**",
            f"- Run ID / backend correlation: `{self.run_id}`",
            f"- Failure code: `{failure_code or 'none'}`",
            "",
            "| scenario | status | duration | failure code |",
            "| --- | --- | ---: | --- |",
        ]
        lines.extend(
            f"| {r.name} | {r.status} | {r.duration_seconds:.2f}s | {r.failure_code or ''} |"
            for r in self.results
        )
        (REPORT_DIR / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format: str, *_args: object) -> None:
        return


@contextmanager
def web_server(directory: Path) -> Iterator[str]:
    handler = lambda *args, **kwargs: QuietHandler(  # noqa: E731
        *args, directory=str(directory), **kwargs
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _run_hidden(command: list[str], *, timeout: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def ensure_sit(config: GateConfig) -> None:
    if config.manage_sit:
        result = _run_hidden(
            [sys.executable, str(ROOT / "scripts" / "imctl.py"), "--profile", "sit", "up"],
            timeout=1800,
        )
        if result.returncode != 0:
            raise GateFailure("sit_start_failed")
    request = urllib.request.Request(
        f"{config.api_base}/health",
        headers={"X-Trace-Id": config.run_id},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            if response.status < 200 or response.status >= 300:
                raise GateFailure("sit_health_failed")
    except GateFailure:
        raise
    except Exception as exc:
        raise GateFailure("sit_health_failed") from exc


def install_windows(config: GateConfig) -> tuple[Path, Path]:
    install_dir = _inside_build(RUNTIME_DIR / config.run_id / "windows")
    install_dir.mkdir(parents=True, exist_ok=True)
    result = _run_hidden(
        [
            str(config.windows_installer),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/SP-",
            f"/DIR={install_dir}",
        ],
        timeout=240,
    )
    executable = install_dir / "im_desktop.exe"
    uninstaller = install_dir / "unins000.exe"
    if result.returncode != 0 or not executable.is_file() or not uninstaller.is_file():
        raise GateFailure("windows_install_failed")
    return executable, uninstaller


def uninstall_windows(uninstaller: Path) -> None:
    if not uninstaller.is_file():
        return
    _run_hidden(
        [str(uninstaller), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
        timeout=240,
    )


def _appium_tooling(config: GateConfig) -> str:
    appium = shutil.which("appium")
    if not appium:
        raise GateFailure("appium_missing")
    version = _run_hidden([appium, "--version"], timeout=30)
    if version.returncode != 0 or version.stdout.strip() != config.appium_version:
        raise GateFailure("appium_version_mismatch")
    drivers = _run_hidden([appium, "driver", "list", "--installed"], timeout=60)
    expected = f"novawindows@{config.nova_version}".lower()
    compact = re.sub(r"\s+", "", drivers.stdout.lower())
    if drivers.returncode != 0 or expected not in compact:
        raise GateFailure("novawindows_version_mismatch")
    return appium


@contextmanager
def appium_server(config: GateConfig, executable: Path, probes: Probes) -> Iterator[str]:
    appium = _appium_tooling(config)
    run_dir = _inside_build(RUNTIME_DIR / config.run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    filters = [
        {"text": value, "replacer": "***"}
        for value in config.redaction_values(probes)
        if value
    ]
    filter_path = run_dir / "appium-log-filters.json"
    filter_path.write_text(json.dumps(filters, ensure_ascii=True), encoding="utf-8")
    appium_log = REPORT_DIR / "appium-redacted.log"
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    port = 4723
    environment = dict(os.environ)
    environment["IM_DESKTOP_DIAGNOSTIC_LOG_FILE"] = str(
        REPORT_DIR / "desktop-client-sanitized.log"
    )
    process = subprocess.Popen(
        [
            appium,
            "server",
            "--address",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "error",
            "--log-no-colors",
            "--log-filters",
            str(filter_path),
            "--log",
            str(appium_log),
        ],
        cwd=ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise GateFailure("appium_start_failed")
            try:
                with urllib.request.urlopen(f"{url}/status", timeout=2) as response:
                    if response.status == 200:
                        break
            except Exception:
                time.sleep(0.5)
        else:
            raise GateFailure("appium_start_timeout")
        yield url
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)


class WebClient:
    def __init__(self, page: Any, recorder: Recorder, client_name: str) -> None:
        self.page = page
        self.recorder = recorder
        self.client_name = client_name

    def _node(self, identifier: str) -> Any:
        node = self.page.locator(
            f'[flt-semantics-identifier="{identifier}"]'
        ).first
        node.wait_for(state="visible", timeout=30_000)
        return node

    def click(self, identifier: str) -> None:
        self._node(identifier).click()
        self.recorder.event(self.client_name, identifier)

    def fill(self, identifier: str, value: str) -> None:
        node = self._node(identifier)
        editable = node.locator("input, textarea, [contenteditable=true]").first
        if editable.count():
            editable.fill(value)
        else:
            node.click()
            self.page.keyboard.press("Control+A")
            self.page.keyboard.type(value)
        self.recorder.event(self.client_name, "input_updated")

    def text(self, value: str) -> Any:
        return self.page.get_by_text(value, exact=True).first

    def click_text(self, value: str) -> None:
        self.text(value).click(timeout=30_000)
        self.recorder.event(self.client_name, "named_control_clicked")

    def wait_text(self, value: str) -> None:
        self.text(value).wait_for(state="visible", timeout=45_000)
        self.recorder.event(self.client_name, "expected_content_observed")

    def wait_id(self, identifier: str) -> None:
        self._node(identifier)

    def send_message(self, value: str) -> None:
        self.fill("im.chat.message-input", value)
        self.click("im.chat.send")

    def upload_file(self, path: Path) -> None:
        self.click("im.chat.add-attachment")
        with self.page.expect_file_chooser(timeout=30_000) as chooser:
            self.click("im.chat.attachment.file")
        chooser.value.set_files(str(path))

    def screenshot(self, path: Path) -> None:
        self.page.screenshot(path=str(path), full_page=True)
        self.recorder.event(self.client_name, "logged_out_screenshot_saved")


class WindowsClient:
    def __init__(self, driver: Any, appium_by: Any, recorder: Recorder) -> None:
        self.driver = driver
        self.by = appium_by
        self.recorder = recorder

    def _wait(self, by: str, value: str, timeout: float = 30) -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            elements = self.driver.find_elements(by, value)
            if elements:
                return elements[0]
            time.sleep(0.35)
        raise GateFailure("windows_element_timeout")

    def click(self, identifier: str) -> None:
        self._wait(self.by.ACCESSIBILITY_ID, identifier).click()
        self.recorder.event("windows", identifier)

    def fill(self, identifier: str, value: str) -> None:
        element = self._wait(self.by.ACCESSIBILITY_ID, identifier)
        element.click()
        element.clear()
        element.send_keys(value)
        self.recorder.event("windows", "input_updated")

    def click_text(self, value: str) -> None:
        self._wait(self.by.NAME, value).click()
        self.recorder.event("windows", "named_control_clicked")

    def wait_text(self, value: str, timeout: float = 45) -> None:
        self._wait(self.by.NAME, value, timeout)
        self.recorder.event("windows", "expected_content_observed")

    def wait_id(self, identifier: str, timeout: float = 45) -> None:
        self._wait(self.by.ACCESSIBILITY_ID, identifier, timeout)

    def send_message(self, value: str) -> None:
        self.fill("im.chat.message-input", value)
        self.click("im.chat.send")

    def screenshot(self, path: Path) -> None:
        path.write_bytes(self.driver.get_screenshot_as_png())
        self.recorder.event("windows", "logged_out_screenshot_saved")


def register(client: Any, username: str, password: str) -> None:
    client.click("im.login.open-register")
    client.fill("im.register.username", username)
    client.fill("im.register.password", password)
    client.fill("im.register.confirm-password", password)
    client.click("im.register.submit")
    client.wait_id("im.login.username")


def login(client: Any, username: str, password: str) -> None:
    client.fill("im.login.username", username)
    client.fill("im.login.password", password)
    client.click("im.login.submit")
    client.wait_id("im.nav.chat")


def logout(client: Any) -> None:
    client.click("im.nav.settings")
    client.click("im.settings.logout")
    client.click("im.settings.logout.confirm")
    client.wait_id("im.login.username")


def verify_e2ee_device_count(client: Any, count: int) -> None:
    """Register the current client and require the device count through real UI."""
    if count < 1:
        raise GateFailure("invalid_device_count")
    client.click("im.nav.settings")
    client.click("im.settings.e2ee.devices")
    for index in range(count):
        client.wait_id(f"im.settings.e2ee.device.{index}")
    client.click("im.settings.e2ee.devices.close")
    client.click("im.nav.chat")


def add_friend(requester: Any, accepter: Any, requester_name: str, accepter_name: str) -> None:
    requester.click("im.nav.contacts")
    requester.click("im.contacts.add.open")
    requester.fill("im.contacts.add.search", accepter_name)
    requester.wait_id("im.contacts.add.result.0")
    requester.click("im.contacts.add.result.0")
    requester.click("im.contacts.add.request")

    accepter.click("im.nav.contacts")
    accepter.click("im.contacts.add.open")
    accepter.fill("im.contacts.add.search", requester_name)
    accepter.wait_id("im.contacts.add.result.0")
    accepter.click("im.contacts.add.result.0")
    accepter.click("im.contacts.request.accept")


def open_private_chat(client: Any, peer_name: str) -> None:
    client.click("im.nav.contacts")
    client.click_text(peer_name)
    client.click("im.contacts.message")
    client.wait_id("im.chat.message-input")


def create_group(web: WebClient, member_name: str, probes: Probes) -> None:
    web.click("im.nav.groups")
    web.click("im.groups.create.open")
    web.fill("im.groups.create.name", probes.group_name)
    web.click_text(member_name)
    web.click("im.groups.create.submit")
    web.wait_id("im.chat.message-input")


def _wait_windows_notification(appium_url: str, app_name: str, appium_by: Any) -> None:
    from appium import webdriver
    from appium.options.windows import WindowsOptions

    options = WindowsOptions()
    options.platform_name = "Windows"
    options.automation_name = "NovaWindows"
    options.app = "Root"
    root_driver = webdriver.Remote(appium_url, options=options)
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            notifications = root_driver.find_elements(appium_by.NAME, app_name)
            if notifications:
                notifications[0].click()
                return
            time.sleep(0.5)
        raise GateFailure("windows_notification_missing")
    finally:
        root_driver.quit()


def sanitize_client_logs(config: GateConfig, probes: Probes) -> None:
    paths = (
        REPORT_DIR / "appium-redacted.log",
        REPORT_DIR / "desktop-client-sanitized.log",
    )
    secret_values = [value for value in config.redaction_values(probes) if value]
    for path in paths:
        if not path.is_file():
            continue
        if path.stat().st_size > 2 * 1024 * 1024:
            raise GateFailure("client_log_too_large")
        text = path.read_text(encoding="utf-8", errors="replace")
        for value in sorted(secret_values, key=len, reverse=True):
            text = text.replace(value, "***")
        text = re.sub(
            r"(?i)(authorization|cookie|token|secret|password)(\s*[:=]\s*)[^\s,;}]+",
            r"\1\2***",
            text,
        )
        text = re.sub(r"Bearer\s+[A-Za-z0-9._~+/=-]+", "Bearer ***", text)
        text = re.sub(
            r"(?i)[A-Z]:\\(?:[^\r\n:]+\\)+[^\r\n:]+",
            "<local-path>",
            text,
        )
        if any(value in text for value in secret_values):
            raise GateFailure("client_log_redaction_failed")
        path.write_text(text, encoding="utf-8")


def run_gate(config: GateConfig, recorder: Recorder) -> None:
    probes = Probes.for_run(config.run_id)
    executable, uninstaller = install_windows(config)
    try:
        with ExitStack() as stack:
            web_url = stack.enter_context(web_server(config.web_dist))
            appium_url = stack.enter_context(appium_server(config, executable, probes))

            from appium import webdriver
            from appium.options.windows import WindowsOptions
            from appium.webdriver.common.appiumby import AppiumBy
            from playwright.sync_api import sync_playwright

            playwright = stack.enter_context(sync_playwright())
            browser = playwright.chromium.launch(
                headless=True,
                args=["--force-renderer-accessibility"],
            )
            stack.callback(browser.close)
            context_a = browser.new_context(locale="en-US")
            stack.callback(context_a.close)
            page_a = context_a.new_page()
            page_a.goto(web_url, wait_until="networkidle", timeout=60_000)
            page_a.keyboard.press("Tab")
            web_a = WebClient(page_a, recorder, "web-a")

            context_b = browser.new_context(locale="en-US")
            stack.callback(context_b.close)
            page_b = context_b.new_page()
            page_b.goto(web_url, wait_until="networkidle", timeout=60_000)
            page_b.keyboard.press("Tab")
            web_b = WebClient(page_b, recorder, "web-b")

            options = WindowsOptions()
            options.platform_name = "Windows"
            options.automation_name = "NovaWindows"
            options.app = str(executable)
            options.set_capability("appium:newCommandTimeout", 900)
            driver = webdriver.Remote(appium_url, options=options)
            stack.callback(driver.quit)
            windows = WindowsClient(driver, AppiumBy, recorder)

            recorder.run("real_clients_ready", lambda: (
                web_a.wait_id("im.login.username"),
                web_b.wait_id("im.login.username"),
                windows.wait_id("im.login.username"),
            ))
            recorder.run("register_and_login", lambda: (
                register(web_a, config.username_a, config.password_a),
                login(web_a, config.username_a, config.password_a),
                register(web_b, config.username_b, config.password_b),
                login(web_b, config.username_b, config.password_b),
            ))
            recorder.run("four_device_identity_matrix", lambda: (
                verify_e2ee_device_count(web_a, 1),
                login(windows, config.username_a, config.password_a),
                verify_e2ee_device_count(windows, 2),
                verify_e2ee_device_count(web_a, 2),
                logout(windows),
                verify_e2ee_device_count(web_b, 1),
                login(windows, config.username_b, config.password_b),
                verify_e2ee_device_count(windows, 2),
                verify_e2ee_device_count(web_b, 2),
            ))
            recorder.run("friend_request_and_accept", lambda: add_friend(
                web_a, web_b, config.username_a, config.username_b
            ))
            recorder.run("private_chat_open", lambda: (
                open_private_chat(web_a, config.username_b),
                open_private_chat(web_b, config.username_a),
                open_private_chat(windows, config.username_a),
            ))
            recorder.run("private_e2ee_negotiate", lambda: (
                web_a.click("im.chat.e2ee.start"),
                windows.wait_id("im.chat.e2ee.accept"),
                windows.click("im.chat.e2ee.accept"),
            ))
            recorder.run("peer_multidevice_delivery", lambda: (
                web_a.send_message(probes.private_message),
                windows.wait_text(probes.private_message),
                web_b.wait_text(probes.private_message),
            ))
            recorder.run("own_device_b_delivery", lambda: (
                windows.send_message(probes.own_device_b_message),
                web_a.wait_text(probes.own_device_b_message),
                web_b.wait_text(probes.own_device_b_message),
            ))
            recorder.run("read_receipt", lambda: web_a.wait_id("im.chat.status.read"))
            recorder.run("own_device_a_delivery", lambda: (
                web_a.send_message(probes.own_device_a_message),
                web_b.wait_text(probes.own_device_a_message),
                windows.wait_text(probes.own_device_a_message),
                logout(windows),
                login(windows, config.username_a, config.password_a),
                open_private_chat(windows, config.username_b),
                windows.wait_text(probes.own_device_a_message),
                windows.wait_text(probes.private_message),
            ))
            recorder.run("message_recall", lambda: (
                web_b.send_message(probes.recall_message),
                windows.wait_text(probes.recall_message),
                web_b.click("im.chat.recall"),
                windows.wait_id("im.chat.message.recalled"),
            ))
            recorder.run("file_delivery", lambda: (
                web_b.upload_file(config.test_file),
                windows.wait_text(config.test_file.name),
            ))
            recorder.run("windows_notification_activation", lambda: (
                driver.minimize_window(),
                web_b.send_message(probes.notification_message),
                _wait_windows_notification(appium_url, config.app_name, AppiumBy),
                windows.wait_id("im.chat.message-input"),
            ))
            recorder.run("group_chat_delivery", lambda: (
                create_group(web_a, config.username_b, probes),
                web_a.send_message(probes.group_message),
                web_b.click("im.nav.groups"),
                web_b.click_text(probes.group_name),
                web_b.wait_text(probes.group_message),
                windows.click("im.nav.groups"),
                windows.click_text(probes.group_name),
                windows.wait_id("im.chat.message-input"),
                windows.wait_text(probes.group_message),
            ))
            recorder.run("history_after_relogin", lambda: (
                open_private_chat(web_b, config.username_a),
                web_b.send_message(probes.history_message),
                open_private_chat(windows, config.username_b),
                windows.wait_text(probes.history_message),
                logout(windows),
                login(windows, config.username_a, config.password_a),
                open_private_chat(windows, config.username_b),
                windows.wait_text(probes.history_message),
            ))
            recorder.run("logout_and_evidence", lambda: (
                logout(web_a),
                logout(web_b),
                logout(windows),
                web_a.screenshot(REPORT_DIR / "web-a-logged-out.png"),
                web_b.screenshot(REPORT_DIR / "web-b-logged-out.png"),
                windows.screenshot(REPORT_DIR / "windows-logged-out.png"),
            ))
    finally:
        try:
            sanitize_client_logs(config, probes)
        finally:
            uninstall_windows(uninstaller)


def main() -> int:
    run_id = os.environ.get("IM_UI_E2E_RUN_ID", "preflight")
    recorder = Recorder(run_id if SAFE_ID.fullmatch(run_id) else "preflight")
    try:
        config = GateConfig.from_environment()
        recorder.run("sit_backend_ready", lambda: ensure_sit(config))
        run_gate(config, recorder)
        missing = set(SCENARIO_NAMES) - {r.name for r in recorder.results if r.status == "PASS"}
        if missing:
            raise GateFailure("required_scenario_missing")
        recorder.write(status="PASS")
        print("PASS real Web <-> Windows commercial UI gate")
        return 0
    except GateFailure as exc:
        recorder.write(status="FAIL", failure_code=exc.code)
        print(f"FAIL real Web <-> Windows commercial UI gate: {exc.code}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
