#!/usr/bin/env python3
"""Loopback-only web control plane backed by a Windows host runner."""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import os
import re
import signal
import sys
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from commands import (
    CommandValidationError,
    LOG_SERVICES,
    PROFILES,
    prepare_command,
    public_catalog,
)
from jobs import JobManager, TERMINAL_STATES


MAX_REQUEST_BYTES = 256 * 1024
ALLOWED_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})
DOWNLOAD_SUFFIXES = frozenset({".apk", ".aab", ".exe", ".msix", ".zip"})
ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
ANSI_ESCAPE_LITERAL = re.compile(r"\\x1b\[[0-?]*[ -/]*[@-~]")
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


def _workspace_root() -> Path:
    return Path(os.getenv("IM_DEPLOY_WORKSPACE", "/workspace")).resolve()


class ConsoleHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], handler, *, manager: JobManager, workspace: Path):
        super().__init__(address, handler)
        self.manager = manager
        self.workspace = workspace
        self.static_root = Path(__file__).resolve().parent.parent / "static"
        self.access_token = os.getenv("DEPLOY_CONSOLE_TOKEN", "").strip()
        self.runner_token = os.getenv("DEPLOY_RUNNER_TOKEN", "").strip()
        self.log_stream_slots = threading.BoundedSemaphore(8)


class ConsoleHandler(BaseHTTPRequestHandler):
    server: ConsoleHTTPServer
    server_version = "IMDeployConsole/2.0"
    sys_version = ""

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        if not self._validate_host():
            return
        if parsed.path == "/healthz":
            self._json(HTTPStatus.OK, {"status": "ok"}, authenticated=False)
            return
        # Static assets contain no state or credentials. They must be public so
        # the browser can obtain a token from the URL fragment or prompt before
        # its first authenticated API request.
        if parsed.path in STATIC_FILES:
            self._serve_static(parsed.path)
            return

        control_match = re.fullmatch(r"/api/runner/jobs/([0-9a-f]{32})/control", parsed.path)
        if control_match:
            if not self._validate_runner_authentication():
                return
            runner_id = parse_qs(parsed.query).get("runnerId", [""])[0]
            control = self.server.manager.control(control_match.group(1), runner_id)
            if control is None:
                self._json_error(HTTPStatus.NOT_FOUND, "任务不存在或不属于该代理。")
            else:
                self._json(HTTPStatus.OK, control)
            return

        if not self._validate_authentication():
            return
        if parsed.path == "/api/health":
            self._json(HTTPStatus.OK, self._health())
            return
        if parsed.path == "/api/readiness":
            self._json(HTTPStatus.OK, self._readiness())
            return
        if parsed.path == "/api/catalog":
            catalog = public_catalog()
            catalog["envFiles"] = self._env_files()
            self._json(HTTPStatus.OK, catalog)
            return
        if parsed.path == "/api/jobs":
            limit = _bounded_int(parse_qs(parsed.query).get("limit", ["50"])[0], 1, 200, 50)
            self._json(HTTPStatus.OK, {"jobs": self.server.manager.list(limit=limit)})
            return
        if parsed.path == "/api/containers":
            profile = parse_qs(parsed.query).get("profile", ["local"])[0]
            if profile not in PROFILES:
                self._json_error(HTTPStatus.BAD_REQUEST, "非法 profile。")
            else:
                self._json(HTTPStatus.OK, self._containers(profile))
            return
        if parsed.path == "/api/metrics":
            self._json(HTTPStatus.OK, self._capability("metrics", {}))
            return
        if parsed.path == "/api/artifacts":
            self._json(
                HTTPStatus.OK,
                {
                    "artifacts": [
                        {key: value for key, value in artifact.items() if key != "absolutePath"}
                        for artifact in self._artifact_map().values()
                    ]
                },
            )
            return
        if parsed.path == "/api/reports":
            self._json(
                HTTPStatus.OK,
                {
                    "reports": [
                        {key: value for key, value in report.items() if key != "absolutePath"}
                        for report in self._report_map().values()
                    ]
                },
            )
            return
        if parsed.path == "/api/backups":
            self._json(
                HTTPStatus.OK,
                {
                    "backups": [
                        {key: value for key, value in backup.items() if key != "absolutePath"}
                        for backup in self._backup_map().values()
                    ]
                },
            )
            return
        if parsed.path == "/api/releases":
            self._json(HTTPStatus.OK, {"releases": self._records("releases")})
            return
        if parsed.path == "/api/service-logs":
            self._stream_service_logs(parse_qs(parsed.query))
            return

        download_match = re.fullmatch(r"/api/artifacts/([0-9a-f]{24})/download", parsed.path)
        if download_match:
            artifact = self._artifact_map().get(download_match.group(1))
            if artifact is None:
                self._json_error(HTTPStatus.NOT_FOUND, "产物不存在。")
            else:
                self._serve_download(Path(artifact["absolutePath"]), artifact["name"])
            return
        report_download = re.fullmatch(r"/api/reports/([0-9a-f]{24})/download", parsed.path)
        if report_download:
            report = self._report_map().get(report_download.group(1))
            if report is None:
                self._json_error(HTTPStatus.NOT_FOUND, "报告不存在。")
            else:
                self._serve_download(Path(report["absolutePath"]), report["name"])
            return
        backup_download = re.fullmatch(r"/api/backups/([A-Za-z0-9_.-]{1,160})/download", parsed.path)
        if backup_download:
            backup = self._backup_map().get(backup_download.group(1))
            if backup is None:
                self._json_error(HTTPStatus.NOT_FOUND, "备份不存在。")
            else:
                self._serve_download(Path(backup["absolutePath"]), backup["file"])
            return
        job_match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})", parsed.path)
        if job_match:
            job = self.server.manager.get(job_match.group(1))
            if job is None:
                self._json_error(HTTPStatus.NOT_FOUND, "任务不存在。")
            else:
                self._json(HTTPStatus.OK, {"job": job.public()})
            return
        event_match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/events", parsed.path)
        if event_match:
            after = _bounded_int(parse_qs(parsed.query).get("after", ["0"])[0], 0, 2**31 - 1, 0)
            job = self.server.manager.get(event_match.group(1))
            if job is None:
                self._json_error(HTTPStatus.NOT_FOUND, "任务不存在。")
            else:
                self._stream_events(job, after)
            return
        self._json_error(HTTPStatus.NOT_FOUND, "接口不存在。")

    def do_POST(self) -> None:  # noqa: N802
        if not self._validate_host():
            return
        parsed = urlsplit(self.path)
        if parsed.path.startswith("/api/runner/"):
            if not self._validate_runner_authentication():
                return
            self._handle_runner_post(parsed.path)
            return
        if not self._validate_authentication() or not self._validate_mutation_origin():
            return
        if parsed.path == "/api/jobs":
            payload = self._read_json()
            if payload is None:
                return
            try:
                command = prepare_command(
                    payload,
                    workspace=self.server.workspace,
                    python_executable="python",
                    require_script=False,
                )
                job = self.server.manager.submit(command)
            except CommandValidationError as exc:
                self._json_error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            except RuntimeError as exc:
                self._json_error(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
                return
            self._json(HTTPStatus.ACCEPTED, {"job": job.public()})
            return
        cancel_match = re.fullmatch(r"/api/jobs/([0-9a-f]{32})/cancel", parsed.path)
        if cancel_match:
            job = self.server.manager.cancel(cancel_match.group(1))
            if job is None:
                self._json_error(HTTPStatus.NOT_FOUND, "任务不存在。")
            else:
                self._json(HTTPStatus.ACCEPTED, {"job": job.public()})
            return
        self._json_error(HTTPStatus.NOT_FOUND, "接口不存在。")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._json_error(HTTPStatus.METHOD_NOT_ALLOWED, "不支持跨源请求。")

    def _handle_runner_post(self, path: str) -> None:
        payload = self._read_json()
        if payload is None:
            return
        runner_id = payload.get("runnerId")
        if not isinstance(runner_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{8,128}", runner_id):
            self._json_error(HTTPStatus.BAD_REQUEST, "runnerId 非法。")
            return
        if path == "/api/runner/heartbeat":
            capabilities = payload.get("capabilities")
            if capabilities is not None and not isinstance(capabilities, dict):
                self._json_error(HTTPStatus.BAD_REQUEST, "capabilities 必须是对象。")
                return
            self._json(HTTPStatus.OK, self.server.manager.heartbeat(runner_id, capabilities))
            return
        if path == "/api/runner/claim":
            job = self.server.manager.claim(runner_id)
            self._json(HTTPStatus.OK, {"job": None if job is None else self.server.manager.runner_job(job)})
            return
        logs_match = re.fullmatch(r"/api/runner/jobs/([0-9a-f]{32})/logs", path)
        if logs_match:
            lines = payload.get("lines")
            if not isinstance(lines, list) or any(not isinstance(line, str) for line in lines):
                self._json_error(HTTPStatus.BAD_REQUEST, "lines 必须是字符串数组。")
                return
            job = self.server.manager.append_logs(
                logs_match.group(1),
                runner_id,
                lines,
                command=payload.get("command"),
                phase=payload.get("phase") if isinstance(payload.get("phase"), str) else None,
                progress=payload.get("progress") if isinstance(payload.get("progress"), int) else None,
            )
            if job is None:
                self._json_error(HTTPStatus.NOT_FOUND, "任务不存在或不属于该代理。")
            else:
                self._json(HTTPStatus.OK, {"job": job.public()})
            return
        complete_match = re.fullmatch(r"/api/runner/jobs/([0-9a-f]{32})/complete", path)
        if complete_match:
            exit_code = payload.get("exitCode")
            status = payload.get("status")
            if isinstance(exit_code, bool) or not isinstance(exit_code, int) or not isinstance(status, str):
                self._json_error(HTTPStatus.BAD_REQUEST, "完成状态非法。")
                return
            job = self.server.manager.complete(
                complete_match.group(1),
                runner_id,
                exit_code=exit_code,
                status=status,
                build_id=payload.get("buildId") if isinstance(payload.get("buildId"), str) else None,
                artifacts=payload.get("artifacts") if isinstance(payload.get("artifacts"), list) else None,
            )
            if job is None:
                self._json_error(HTTPStatus.NOT_FOUND, "任务不存在或不属于该代理。")
            else:
                self._json(HTTPStatus.OK, {"job": job.public()})
            return
        self._json_error(HTTPStatus.NOT_FOUND, "代理接口不存在。")

    def log_message(self, format_text: str, *args: object) -> None:
        sys.stdout.write(f"[HTTP] {self.client_address[0]} {format_text % args}\n")
        sys.stdout.flush()

    def _serve_static(self, request_path: str) -> None:
        file_name, content_type = STATIC_FILES[request_path]
        path = self.server.static_root / file_name
        try:
            content = path.read_bytes()
        except OSError:
            self._json_error(HTTPStatus.NOT_FOUND, "静态资源不存在。")
            return
        self.send_response(HTTPStatus.OK)
        self._security_headers(api=False)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def _serve_download(self, path: Path, name: str) -> None:
        try:
            content_length = path.stat().st_size
            stream = path.open("rb")
        except OSError:
            self._json_error(HTTPStatus.NOT_FOUND, "下载文件不存在。")
            return
        with stream:
            self.send_response(HTTPStatus.OK)
            self._security_headers(api=True)
            content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(content_length))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
            self.end_headers()
            while chunk := stream.read(1024 * 1024):
                self.wfile.write(chunk)

    def _read_json(self) -> dict[str, Any] | None:
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self._json_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Content-Type 必须是 application/json。")
            return None
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length <= 0 or length > MAX_REQUEST_BYTES:
            self._json_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "请求体大小不合法。")
            return None
        try:
            payload = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json_error(HTTPStatus.BAD_REQUEST, "请求体不是有效 JSON。")
            return None
        if not isinstance(payload, dict):
            self._json_error(HTTPStatus.BAD_REQUEST, "请求必须是 JSON 对象。")
            return None
        return payload

    def _json(self, status: HTTPStatus, payload: dict[str, Any], *, authenticated: bool = True) -> None:
        content = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self.send_response(status)
        self._security_headers(api=True)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def _json_error(self, status: HTTPStatus, message: str) -> None:
        self._json(status, {"error": message, "status": int(status)})

    def _security_headers(self, *, api: bool) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        if api:
            self.send_header("Cache-Control", "no-store")

    def _validate_host(self) -> bool:
        host_header = self.headers.get("Host", "").strip()
        hostname = urlsplit(f"//{host_header}").hostname if host_header else None
        if hostname not in ALLOWED_HOSTNAMES:
            self._json_error(HTTPStatus.FORBIDDEN, "部署控制台仅允许 localhost 访问。")
            return False
        return True

    def _validate_authentication(self) -> bool:
        return self._validate_bearer(self.server.access_token, "控制台访问令牌无效。")

    def _validate_runner_authentication(self) -> bool:
        return self._validate_bearer(self.server.runner_token, "宿主代理令牌无效。")

    def _validate_bearer(self, expected: str, message: str) -> bool:
        authorization = self.headers.get("Authorization", "")
        supplied = authorization[7:] if authorization.startswith("Bearer ") else ""
        if not expected or not hmac.compare_digest(expected, supplied):
            self._json_error(HTTPStatus.UNAUTHORIZED, message)
            return False
        return True

    def _validate_mutation_origin(self) -> bool:
        if self.headers.get("X-Requested-With") != "IM-Deploy-Console":
            self._json_error(HTTPStatus.FORBIDDEN, "缺少同源请求标记。")
            return False
        origin = self.headers.get("Origin", "").rstrip("/")
        host = self.headers.get("Host", "")
        if origin not in {f"http://{host}", f"https://{host}"}:
            self._json_error(HTTPStatus.FORBIDDEN, "跨源写请求已拒绝。")
            return False
        return True

    def _stream_events(self, job, after: int) -> None:
        self.send_response(HTTPStatus.OK)
        self._security_headers(api=True)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        # The stream terminates after the task reaches a terminal state. A
        # close-delimited response lets curl, proxies, and browser reconnect
        # logic observe EOF instead of waiting forever after the final event.
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        cursor = after
        try:
            while True:
                update = self.server.manager.events_after(job, cursor, timeout=12)
                for item in update["lines"]:
                    cursor = max(cursor, item["sequence"])
                    self._sse("log", item)
                self._sse("state", update["job"])
                self.wfile.flush()
                if update["job"]["status"] in TERMINAL_STATES and cursor >= update["job"]["lastSequence"]:
                    return
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def _stream_service_logs(self, query: dict[str, list[str]]) -> None:
        profile = query.get("profile", ["local"])[0]
        service = query.get("service", ["im-api-server"])[0]
        tail = _bounded_int(query.get("tail", ["200"])[0], 1, 5000, 200)
        if profile not in PROFILES or service not in LOG_SERVICES:
            self._json_error(HTTPStatus.BAD_REQUEST, "profile 或服务名称非法。")
            return
        if not self.server.log_stream_slots.acquire(blocking=False):
            self._json_error(HTTPStatus.TOO_MANY_REQUESTS, "实时日志连接数已达上限。")
            return
        path = self.server.workspace / "build" / "logs" / "deploy-console" / "services" / profile / f"{service}.log"
        self.send_response(HTTPStatus.OK)
        self._security_headers(api=True)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            existing = deque(maxlen=tail)
            if path.is_file():
                existing.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
            for line in existing:
                self._sse("log", {"line": _strip_terminal_codes(line)})
            self.wfile.flush()
            position = path.stat().st_size if path.is_file() else 0
            while True:
                if path.is_file():
                    with path.open("rb") as stream:
                        stream.seek(position)
                        while line := stream.readline():
                            self._sse(
                                "log",
                                {
                                    "line": _strip_terminal_codes(
                                        line.decode("utf-8", errors="replace").rstrip("\r\n"),
                                    )
                                },
                            )
                        position = stream.tell()
                self._sse("keepalive", {"time": time.time()})
                self.wfile.flush()
                time.sleep(1)
        except (BrokenPipeError, ConnectionResetError, OSError, TimeoutError):
            return
        finally:
            self.server.log_stream_slots.release()

    def _sse(self, event: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode("utf-8"))

    def _health(self) -> dict[str, Any]:
        runner = self.server.manager.runner_status()
        docker = runner.get("capabilities", {}).get("docker", {"reachable": False, "version": "unavailable"})
        return {"status": "ok" if runner["online"] and docker.get("reachable") else "degraded", "runner": runner, "docker": docker}

    def _readiness(self) -> dict[str, Any]:
        runner = self.server.manager.runner_status()
        return {"runner": runner, "checks": runner.get("capabilities", {}).get("readiness", {})}

    def _capability(self, name: str, default: Any) -> Any:
        return self.server.manager.runner_status().get("capabilities", {}).get(name, default)

    def _containers(self, profile: str) -> dict[str, Any]:
        containers = self._capability("containers", {}).get(profile, [])
        return {"profile": profile, "containers": containers, "runner": self.server.manager.runner_status()["online"]}

    def _env_files(self) -> list[str]:
        env_dir = self.server.workspace / "build" / "runtime" / "env"
        return sorted(path.name for path in env_dir.glob("*.env") if path.is_file()) if env_dir.is_dir() else []

    def _artifact_map(self) -> dict[str, dict[str, Any]]:
        root = (self.server.workspace / "build" / "dist" / "packages").resolve()
        artifacts: dict[str, dict[str, Any]] = {}
        if not root.is_dir():
            return artifacts
        paths = _safe_recent_paths(root)
        for path in paths:
            if not path.is_file() or path.suffix.lower() not in DOWNLOAD_SUFFIXES:
                continue
            resolved = path.resolve()
            if root not in resolved.parents:
                continue
            relative = resolved.relative_to(root).as_posix()
            artifact_id = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24]
            artifact = {
                "id": artifact_id,
                "name": path.name,
                "kind": path.suffix.lower().lstrip("."),
                "relativePath": relative,
                "size": path.stat().st_size,
                "modifiedAt": path.stat().st_mtime,
                "sha256": _file_sha256(path),
                "downloadUrl": f"/api/artifacts/{artifact_id}/download",
                "absolutePath": str(resolved),
            }
            metadata_path = path.with_suffix(path.suffix + ".json")
            if metadata_path.is_file():
                try:
                    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                    if isinstance(metadata, dict):
                        for key in ("version", "commit", "buildId", "signatureStatus", "targets"):
                            if key in metadata:
                                artifact[key] = metadata[key]
                except (OSError, json.JSONDecodeError):
                    artifact["metadataStatus"] = "invalid"
            artifacts[artifact_id] = artifact
        return artifacts

    def _report_map(self) -> dict[str, dict[str, Any]]:
        root = self.server.workspace / "build" / "reports"
        if not root.is_dir():
            return {}
        reports: dict[str, dict[str, Any]] = {}
        for path in _safe_recent_paths(root):
            if not path.is_file() or path.suffix.lower() not in {".json", ".md"} or "deploy-console/jobs" in path.as_posix():
                continue
            relative = path.relative_to(root).as_posix()
            report_id = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:24]
            reports[report_id] = {
                "id": report_id,
                "name": path.name,
                "path": relative,
                "size": path.stat().st_size,
                "modifiedAt": path.stat().st_mtime,
                "downloadUrl": f"/api/reports/{report_id}/download",
                "absolutePath": str(path.resolve()),
            }
            if len(reports) >= 200:
                break
        return reports

    def _backup_map(self) -> dict[str, dict[str, Any]]:
        root = self.server.workspace / "build" / "runtime" / "deploy-console" / "backups"
        backups: dict[str, dict[str, Any]] = {}
        if not root.is_dir():
            return backups
        for metadata_path in _safe_recent_paths(root, recursive=False):
            if not metadata_path.is_file() or metadata_path.suffix != ".json":
                continue
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            backup_id = metadata.get("id") if isinstance(metadata, dict) else None
            file_name = metadata.get("file") if isinstance(metadata, dict) else None
            if (
                not isinstance(backup_id, str)
                or re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", backup_id) is None
                or not isinstance(file_name, str)
                or Path(file_name).name != file_name
            ):
                continue
            backup_file = (root / file_name).resolve()
            if backup_file.parent != root.resolve() or not backup_file.is_file():
                continue
            public = dict(metadata)
            public["downloadUrl"] = f"/api/backups/{backup_id}/download"
            public["absolutePath"] = str(backup_file)
            backups[backup_id] = public
        return backups

    def _records(self, kind: str) -> list[dict[str, Any]]:
        root = self.server.workspace / "build" / "runtime" / "deploy-console" / kind
        if not root.is_dir():
            return []
        records = []
        for path in _safe_recent_paths(root, recursive=False):
            if not path.is_file() or path.suffix != ".json":
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                records.append(data)
            if len(records) >= 100:
                break
        return records


def _strip_terminal_codes(value: str) -> str:
    return ANSI_ESCAPE_LITERAL.sub("", ANSI_ESCAPE.sub("", value))


def _bounded_int(value: str, minimum: int, maximum: int, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_recent_paths(root: Path, *, recursive: bool = True) -> list[Path]:
    """Return existing paths newest-first while tolerating concurrent builds."""
    discovered: list[tuple[float, Path]] = []
    iterator = root.rglob("*") if recursive else root.glob("*")
    for path in iterator:
        try:
            discovered.append((path.stat().st_mtime, path))
        except OSError:
            continue
    discovered.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in discovered]


def main() -> int:
    workspace = _workspace_root()
    manager = JobManager(workspace=workspace)
    port = int(os.getenv("DEPLOY_CONSOLE_PORT", "8099"))
    server = ConsoleHTTPServer(("0.0.0.0", port), ConsoleHandler, manager=manager, workspace=workspace)

    def stop_server(_signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop_server)
    signal.signal(signal.SIGINT, stop_server)
    print(f"[CONSOLE] Listening on http://0.0.0.0:{port}")
    print("[CONSOLE] Commands require the authenticated loopback host runner.")
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        manager.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
