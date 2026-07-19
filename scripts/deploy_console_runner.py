#!/usr/bin/env python3
"""Authenticated Windows host runner for the local deployment console.

The Docker-hosted control plane can enqueue only requests accepted by
``deploy/console/app/commands.py``. This runner independently validates every
request, executes the resulting argv without a shell, and reports bounded log
batches back to the control plane.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONSOLE_APP = PROJECT_ROOT / "deploy" / "console" / "app"
if str(CONSOLE_APP) not in sys.path:
    sys.path.insert(0, str(CONSOLE_APP))

from commands import CommandValidationError, LOG_SERVICES, prepare_command  # noqa: E402


STATE_DIR = PROJECT_ROOT / "build" / "runtime" / "deploy-console"
LOG_DIR = PROJECT_ROOT / "build" / "logs" / "deploy-console"
RUNNER_TOKEN_FILE = STATE_DIR / "runner.token"
RUNNER_ID_FILE = STATE_DIR / "runner.id"
RUNNER_PID_FILE = STATE_DIR / "runner.pid"
STOP_FILE = STATE_DIR / "runner.stop"
CREATE_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
POLL_SECONDS = 2.0
HEARTBEAT_SECONDS = 5.0
CAPABILITY_SECONDS = 15.0
ACTION_TIMEOUTS = {
    "doctor": 15 * 60,
    "status": 10 * 60,
    "logs": 10 * 60,
    "db_check": 15 * 60,
    "db_migrate": 60 * 60,
    "db_reset": 60 * 60,
    "restart": 30 * 60,
    "stop": 30 * 60,
    "clean": 60 * 60,
    "deploy": 4 * 60 * 60,
    "build": 4 * 60 * 60,
    "test": 6 * 60 * 60,
    "package_android": 4 * 60 * 60,
    "package_desktop": 4 * 60 * 60,
    "backup_create": 2 * 60 * 60,
    "backup_verify": 60 * 60,
    "backup_restore": 2 * 60 * 60,
    "release_prepare": 6 * 60 * 60,
    "release_deploy": 2 * 60 * 60,
    "release_rollback": 2 * 60 * 60,
    "remote_check": 30 * 60,
    "remote_deploy": 2 * 60 * 60,
    "remote_status": 30 * 60,
    "remote_logs": 30 * 60,
    "remote_rollback": 2 * 60 * 60,
    "diagnose": 30 * 60,
}


class RunnerAPIError(RuntimeError):
    """Control-plane request failed."""


class RunnerAPI:
    def __init__(self, base_url: str, token: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token

    def get(self, path: str, *, timeout: float = 10.0) -> dict[str, Any]:
        return self._request("GET", path, None, timeout=timeout)

    def post(
        self, path: str, payload: dict[str, Any], *, timeout: float = 15.0
    ) -> dict[str, Any]:
        return self._request("POST", path, payload, timeout=timeout)

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None,
        *,
        timeout: float,
    ) -> dict[str, Any]:
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(f"{self.base_url}{path}", data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RunnerAPIError(f"HTTP {exc.code}: {detail}") from exc
        except (URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
            raise RunnerAPIError(str(exc)) from exc
        if not isinstance(result, dict):
            raise RunnerAPIError("Control plane returned a non-object response.")
        return result


class ServiceLogManager:
    """Archive Docker service logs on the host without exposing the socket."""

    def __init__(self, docker: str | None) -> None:
        self.docker = docker
        self.processes: dict[tuple[str, str], tuple[str, subprocess.Popen[bytes], Any]] = {}

    def refresh(self, containers: dict[str, list[dict[str, Any]]]) -> None:
        desired: dict[tuple[str, str], str] = {}
        if self.docker:
            for profile, items in containers.items():
                for item in items:
                    service = item.get("service")
                    container_id = item.get("id")
                    if (
                        service in LOG_SERVICES
                        and isinstance(container_id, str)
                        and container_id
                        and item.get("state") == "running"
                    ):
                        desired[(profile, service)] = container_id

        for key, (container_id, process, stream) in list(self.processes.items()):
            if desired.get(key) != container_id or process.poll() is not None:
                _terminate_process_tree(process)
                stream.close()
                self.processes.pop(key, None)

        for key, container_id in desired.items():
            if key in self.processes:
                continue
            profile, service = key
            path = LOG_DIR / "services" / profile / f"{service}.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = path.open("ab", buffering=0)
            process = subprocess.Popen(
                [self.docker, "logs", "--follow", "--timestamps", "--tail", "200", container_id],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                creationflags=CREATE_FLAGS,
            )
            self.processes[key] = (container_id, process, stream)

    def stop(self) -> None:
        for _container_id, process, stream in self.processes.values():
            _terminate_process_tree(process)
            stream.close()
        self.processes.clear()


class HostRunner:
    def __init__(self, api: RunnerAPI, runner_id: str) -> None:
        self.api = api
        self.runner_id = runner_id
        self.stopping = threading.Event()
        self.docker = shutil.which("docker")
        self.log_manager = ServiceLogManager(self.docker)
        self.capabilities: dict[str, Any] = {}
        self.last_capability_at = 0.0

    def run(self) -> int:
        _log(f"Runner {self.runner_id} started for {self.api.base_url}")
        while not self.stopping.is_set() and not STOP_FILE.exists():
            now = time.monotonic()
            if now - self.last_capability_at >= CAPABILITY_SECONDS:
                self.capabilities = self._collect_capabilities()
                self.last_capability_at = now
            try:
                self.api.post(
                    "/api/runner/heartbeat",
                    {"runnerId": self.runner_id, "capabilities": self.capabilities},
                )
                claimed = self.api.post(
                    "/api/runner/claim", {"runnerId": self.runner_id}
                ).get("job")
                if isinstance(claimed, dict):
                    self._execute(claimed)
                    continue
            except RunnerAPIError as exc:
                _log(f"Control plane unavailable: {exc}")
            self.stopping.wait(POLL_SECONDS)
        self.log_manager.stop()
        _log("Runner stopped.")
        return 0

    def stop(self) -> None:
        self.stopping.set()

    def _execute(self, job: dict[str, Any]) -> None:
        job_id = job.get("id")
        request = job.get("request")
        if not isinstance(job_id, str) or not isinstance(request, dict):
            return
        try:
            prepared = prepare_command(
                request,
                workspace=PROJECT_ROOT,
                python_executable=sys.executable,
                require_script=True,
            )
        except CommandValidationError as exc:
            self._finish_invalid(job_id, str(exc))
            return

        argv = list(prepared.argv)
        display = subprocess.list2cmdline(argv)
        timeout = ACTION_TIMEOUTS.get(prepared.action, 4 * 60 * 60)
        self._post_logs(job_id, [f"[RUNNER] Starting {prepared.action} for {prepared.profile}."], display)
        try:
            process = subprocess.Popen(
                argv,
                cwd=str(PROJECT_ROOT),
                env=_child_environment(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_FLAGS,
            )
        except OSError as exc:
            self._finish_invalid(job_id, f"Failed to start process: {exc}")
            return

        output: queue.Queue[str | None] = queue.Queue(maxsize=2000)
        reader = threading.Thread(target=_read_output, args=(process, output), daemon=True)
        reader.start()
        started = time.monotonic()
        started_wall = time.time()
        last_control = 0.0
        last_heartbeat = 0.0
        batch: list[str] = []
        cancelled = False
        timed_out = False

        while True:
            try:
                line = output.get(timeout=0.2)
                if line is not None:
                    batch.append(line)
            except queue.Empty:
                pass
            while len(batch) < 100:
                try:
                    queued = output.get_nowait()
                except queue.Empty:
                    break
                if queued is not None:
                    batch.append(queued)
            if batch:
                elapsed = max(1.0, time.monotonic() - started)
                estimated = min(95, max(2, int((elapsed / max(timeout, 1)) * 90)))
                self._post_logs(job_id, batch, phase="running", progress=estimated)
                batch = []

            now = time.monotonic()
            if now - started > timeout:
                timed_out = True
                _terminate_process_tree(process)
            if self.stopping.is_set() or STOP_FILE.exists():
                cancelled = True
                _terminate_process_tree(process)
            if now - last_control >= 1.0:
                last_control = now
                try:
                    control = self.api.get(
                        f"/api/runner/jobs/{job_id}/control?runnerId={quote(self.runner_id)}"
                    )
                    if control.get("cancelRequested"):
                        cancelled = True
                        _terminate_process_tree(process)
                except RunnerAPIError:
                    pass
            if now - last_heartbeat >= HEARTBEAT_SECONDS:
                last_heartbeat = now
                try:
                    self.api.post(
                        "/api/runner/heartbeat",
                        {"runnerId": self.runner_id, "capabilities": self.capabilities},
                    )
                except RunnerAPIError:
                    pass
            if process.poll() is not None and not reader.is_alive() and output.empty():
                break

        exit_code = process.wait()
        if timed_out:
            self._post_logs(job_id, [f"[RUNNER] Task timed out after {timeout} seconds."])
            status = "failed"
            exit_code = 124
        elif cancelled:
            self._post_logs(job_id, ["[RUNNER] Task cancelled; process tree terminated."])
            status = "cancelled"
            exit_code = 130
        else:
            status = "succeeded" if exit_code == 0 else "failed"
        self._complete(job_id, exit_code, status, started_at=started_wall)

    def _finish_invalid(self, job_id: str, message: str) -> None:
        self._post_logs(job_id, [f"[RUNNER] Request rejected: {message}"])
        self._complete(job_id, 2, "failed")

    def _post_logs(
        self,
        job_id: str,
        lines: list[str],
        command: str | None = None,
        *,
        phase: str | None = None,
        progress: int | None = None,
    ) -> None:
        payload: dict[str, Any] = {"runnerId": self.runner_id, "lines": lines[:500]}
        if command:
            payload["command"] = command
        if phase:
            payload["phase"] = phase
        if progress is not None:
            payload["progress"] = progress
        try:
            self.api.post(f"/api/runner/jobs/{job_id}/logs", payload, timeout=30)
        except RunnerAPIError as exc:
            _log(f"Could not upload logs for {job_id}: {exc}")

    def _complete(
        self,
        job_id: str,
        exit_code: int,
        status: str,
        *,
        started_at: float | None = None,
    ) -> None:
        payload = {
            "runnerId": self.runner_id,
            "exitCode": int(exit_code),
            "status": status,
            "buildId": _latest_build_id(),
            "artifacts": _recent_artifacts(started_at) if started_at is not None else [],
        }
        for attempt in range(5):
            try:
                self.api.post(f"/api/runner/jobs/{job_id}/complete", payload)
                return
            except RunnerAPIError as exc:
                if attempt == 4:
                    _log(f"Could not complete job {job_id}: {exc}")
                self.stopping.wait(min(2**attempt, 8))

    def _collect_capabilities(self) -> dict[str, Any]:
        docker_info = _docker_info(self.docker)
        containers = _containers(self.docker) if docker_info["reachable"] else {profile: [] for profile in ("local", "sit", "prod")}
        metrics = _metrics(self.docker, containers) if docker_info["reachable"] else {"sampledAt": _now(), "containers": []}
        _persist_metrics(metrics)
        self.log_manager.refresh(containers)
        tools = _tool_inventory()
        secrets = _secret_readiness()
        checks = {
            "hostRunner": {"status": "pass", "detail": "Authenticated host runner is online."},
            "docker": {"status": "pass" if docker_info["reachable"] else "fail", "detail": docker_info.get("version", "unavailable")},
            "python": {"status": "pass", "detail": sys.version.split()[0]},
            "androidPackage": {"status": "pass" if tools["androidReady"] and secrets["androidSigning"] else "not-ready", "detail": "Android toolchain and signing secret required."},
            "desktopPackage": {"status": "pass" if tools["desktopReady"] and secrets["windowsSigning"] else "not-ready", "detail": "Visual Studio, Inno Setup and Windows signing secret required."},
            "productionBackup": {"status": "pass" if secrets["backupEncryption"] else "not-ready", "detail": "Backup encryption secret required."},
            "remoteProduction": {"status": "pass" if secrets["remoteSsh"] else "not-ready", "detail": "Registered SSH target and private key required."},
        }
        return {
            "sampledAt": _now(),
            "host": {"hostname": socket.gethostname(), "platform": sys.platform},
            "git": {"commit": _git_commit()},
            "docker": docker_info,
            "containers": containers,
            "metrics": metrics,
            "tools": tools,
            "secrets": secrets,
            "readiness": checks,
        }


def _read_output(process: subprocess.Popen[str], target: queue.Queue[str | None]) -> None:
    assert process.stdout is not None
    for line in iter(process.stdout.readline, ""):
        clean = line.rstrip("\r\n")
        try:
            target.put(clean, timeout=5)
        except queue.Full:
            continue
    process.stdout.close()
    try:
        target.put(None, timeout=1)
    except queue.Full:
        pass


def _terminate_process_tree(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=CREATE_FLAGS,
        )
    else:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def _run(argv: list[str], *, timeout: int = 20) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(PROJECT_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        creationflags=CREATE_FLAGS,
    )


def _docker_info(docker: str | None) -> dict[str, Any]:
    if not docker:
        return {"reachable": False, "version": "not installed"}
    try:
        result = _run([docker, "version", "--format", "{{.Server.Version}}"])
    except (OSError, subprocess.TimeoutExpired):
        return {"reachable": False, "version": "unavailable"}
    version = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "unavailable"
    return {"reachable": result.returncode == 0, "version": version}


def _containers(docker: str | None) -> dict[str, list[dict[str, Any]]]:
    profiles = {profile: [] for profile in ("local", "sit", "prod")}
    if not docker:
        return profiles
    for profile in profiles:
        try:
            result = _run(
                [
                    docker,
                    "ps",
                    "--all",
                    "--filter",
                    f"label=com.docker.compose.project={profile}",
                    "--format",
                    "{{json .}}",
                ]
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in result.stdout.splitlines():
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                continue
            labels = str(raw.get("Labels", ""))
            service_match = re.search(r"(?:^|,)com\.docker\.compose\.service=([^,]+)", labels)
            service = service_match.group(1) if service_match else str(raw.get("Names", ""))
            item = {
                "id": str(raw.get("ID", "")),
                "name": str(raw.get("Names", "")),
                "service": service,
                "state": str(raw.get("State", "unknown")).lower(),
                "status": str(raw.get("Status", "")),
                "image": str(raw.get("Image", "")),
                "ports": str(raw.get("Ports", "")),
                "health": _health_from_status(str(raw.get("Status", ""))),
                "restartCount": 0,
                "imageDigest": "",
            }
            _enrich_container(docker, item)
            item["deepHealth"] = _deep_health(item)
            profiles[profile].append(item)
    return profiles


def _enrich_container(docker: str, item: dict[str, Any]) -> None:
    try:
        result = _run(
            [docker, "inspect", "--format", "{{.Image}}|{{.RestartCount}}", item["id"]],
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if result.returncode != 0:
        return
    digest, separator, restart_count = result.stdout.strip().partition("|")
    item["imageDigest"] = digest
    if separator:
        try:
            item["restartCount"] = int(restart_count)
        except ValueError:
            pass


def _metrics(docker: str | None, containers: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    ids = [item["id"] for items in containers.values() for item in items if item.get("state") == "running"]
    if not docker or not ids:
        return {"sampledAt": _now(), "containers": []}
    try:
        result = _run([docker, "stats", "--no-stream", "--format", "{{json .}}", *ids], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {"sampledAt": _now(), "containers": []}
    samples = []
    for line in result.stdout.splitlines():
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            continue
        samples.append(
            {
                "id": str(raw.get("ID", raw.get("Container", ""))),
                "name": str(raw.get("Name", "")),
                "cpu": str(raw.get("CPUPerc", "")),
                "memory": str(raw.get("MemUsage", "")),
                "memoryPercent": str(raw.get("MemPerc", "")),
                "network": str(raw.get("NetIO", "")),
                "block": str(raw.get("BlockIO", "")),
                "pids": str(raw.get("PIDs", "")),
            }
        )
    return {"sampledAt": _now(), "containers": samples}


def _deep_health(item: dict[str, Any]) -> dict[str, Any]:
    service = item.get("service")
    if item.get("state") != "running" or service not in {
        "im-server", "im-api-server", "im-frontend", "im-admin-server", "im-spring-ai"
    }:
        return {"status": "not-applicable"}
    match = re.search(r"(?:127\.0\.0\.1|0\.0\.0\.0|\[::\]):(\d+)->", str(item.get("ports", "")))
    if match is None:
        return {"status": "unreachable", "detail": "No loopback host port."}
    paths_by_service = {
        "im-server": "/health",
        "im-api-server": "/health",
        "im-frontend": "/",
        "im-admin-server": "/health",
        "im-spring-ai": "/health",
    }
    url = f"http://127.0.0.1:{match.group(1)}{paths_by_service[service]}"
    started = time.monotonic()
    try:
        with urlopen(url, timeout=3) as response:
            code = response.status
    except HTTPError as exc:
        code = exc.code
    except (URLError, OSError, TimeoutError) as exc:
        return {"status": "fail", "detail": type(exc).__name__}
    return {
        "status": "pass" if 200 <= code < 400 else "fail",
        "httpStatus": code,
        "latencyMs": round((time.monotonic() - started) * 1000, 1),
    }


def _persist_metrics(metrics: dict[str, Any]) -> None:
    root = STATE_DIR / "metrics"
    root.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with (root / f"{today}.jsonl").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(metrics, ensure_ascii=False, separators=(",", ":")) + "\n")
    cutoff = time.time() - 7 * 24 * 60 * 60
    for path in root.glob("*.jsonl"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            continue


def _tool_inventory() -> dict[str, Any]:
    android_home = Path(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or Path.home() / "AppData" / "Local" / "Android" / "Sdk")
    ndk_root = android_home / "ndk"
    ndk_versions = sorted((path.name for path in ndk_root.glob("*") if path.is_dir()), reverse=True) if ndk_root.is_dir() else []
    inno = _first_existing(
        shutil.which("iscc"),
        Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.getenv("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    )
    signtool = _find_signtool()
    visual_studio = _find_visual_studio()
    tools = {
        name: bool(shutil.which(executable))
        for name, executable in {
            "docker": "docker",
            "git": "git",
            "flutter": "flutter",
            "cargo": "cargo",
            "maven": "mvn",
            "java": "java",
        }.items()
    }
    tools.update(
        {
            "androidSdk": android_home.is_dir(),
            "androidNdkVersions": ndk_versions[:5],
            "visualStudio": bool(visual_studio),
            "innoSetup": bool(inno),
            "signtool": bool(signtool),
            "androidReady": bool(shutil.which("flutter")) and android_home.is_dir() and bool(ndk_versions),
            "desktopReady": bool(shutil.which("flutter")) and bool(visual_studio) and bool(inno) and bool(signtool),
        }
    )
    return tools


def _secret_readiness() -> dict[str, bool]:
    root = PROJECT_ROOT / "build" / "runtime" / "secrets"
    return {
        "androidSigning": (root / "android-signing.env").is_file(),
        "windowsSigning": (root / "windows-signing.env").is_file(),
        "backupEncryption": (root / "backup-encryption.key").is_file(),
        "remoteSsh": (root / "remote-production.json").is_file(),
    }


def _find_visual_studio() -> Path | None:
    installer = Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if installer.is_file():
        try:
            result = _run([str(installer), "-latest", "-property", "installationPath"])
            candidate = Path(result.stdout.strip())
            if result.returncode == 0 and candidate.is_dir():
                return candidate
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _find_signtool() -> Path | None:
    direct = shutil.which("signtool")
    if direct:
        return Path(direct)
    kits = Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    candidates = sorted(kits.glob("*/x64/signtool.exe"), reverse=True) if kits.is_dir() else []
    return candidates[0] if candidates else None


def _first_existing(*candidates: str | Path | None) -> Path | None:
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _health_from_status(status: str) -> str:
    lowered = status.lower()
    if "unhealthy" in lowered:
        return "unhealthy"
    if "healthy" in lowered:
        return "healthy"
    if lowered.startswith("up"):
        return "running"
    return "stopped"


def _child_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    return environment


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _git_commit() -> str:
    try:
        result = _run(["git", "rev-parse", "HEAD"])
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _latest_build_id() -> str:
    manifest = PROJECT_ROOT / "build" / "manifest.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    value = data.get("buildId") or data.get("build_id") or ""
    return str(value)[:160]


def _recent_artifacts(started_at: float | None) -> list[dict[str, Any]]:
    root = PROJECT_ROOT / "build" / "dist" / "packages"
    if not root.is_dir():
        return []
    artifacts = []
    for path in root.rglob("*"):
        try:
            stat = path.stat()
        except OSError:
            continue
        if not path.is_file() or (started_at is not None and stat.st_mtime + 1 < started_at):
            continue
        artifacts.append(
            {
                "name": path.name,
                "path": path.relative_to(root).as_posix(),
                "size": stat.st_size,
            }
        )
    return artifacts[:50]


def _log(message: str) -> None:
    print(f"[{_now()}] {message}", flush=True)


def _runner_id() -> str:
    if RUNNER_ID_FILE.is_file():
        value = RUNNER_ID_FILE.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[A-Za-z0-9_.-]{8,128}", value):
            return value
    value = f"{socket.gethostname()}-{uuid.uuid4().hex[:16]}"
    RUNNER_ID_FILE.write_text(value + "\n", encoding="utf-8")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description="IM deploy console Windows host runner")
    parser.add_argument("--url", default=os.getenv("DEPLOY_CONSOLE_URL", "http://127.0.0.1:8099"))
    parser.add_argument("--token-file", type=Path, default=RUNNER_TOKEN_FILE)
    args = parser.parse_args()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        token = args.token_file.resolve().read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(f"Runner token is unavailable: {exc}") from exc
    if len(token) < 32:
        raise SystemExit("Runner token is invalid.")
    STOP_FILE.unlink(missing_ok=True)
    RUNNER_PID_FILE.write_text(str(os.getpid()) + "\n", encoding="ascii")
    runner = HostRunner(RunnerAPI(args.url, token), _runner_id())

    def stop(_signum: int, _frame: object) -> None:
        runner.stop()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        return runner.run()
    finally:
        RUNNER_PID_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
