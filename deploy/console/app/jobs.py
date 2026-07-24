"""Persistent deployment jobs claimed by the loopback host runner."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from commands import PreparedCommand


TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled", "interrupted"})
PIPELINE_TERMINAL_STATES = frozenset(
    {"succeeded", "failed", "cancelled", "skipped"}
)
PIPELINE_STATES = frozenset({"pending", "running", *PIPELINE_TERMINAL_STATES})
PIPELINE_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
RUNNER_STALE_SECONDS = 20.0
TELEMETRY_INTERVALS = frozenset({1, 2, 5, 10, 30})
REBUILD_PHASE_PATTERN = re.compile(
    r"^\[REBUILD\] Phase (\d+)/(\d+): (.+)$"
)
REMOVED_CONTAINERS_PATTERN = re.compile(
    r"^\[LOCAL-REBUILD [^]]+\] removing: (.+)$"
)
SQL_IMPORT_PATTERN = re.compile(r"^\[DB\] importing (.+\.sql)$", re.IGNORECASE)
MIGRATION_PATTERN = re.compile(r"^\[DB\] Applying migration: (.+)$")
REBUILD_HEALTH_PATTERN = re.compile(
    r"^\[REBUILD\] Health ([A-Za-z0-9_-]+): (ready|failed) \((.*)\)$"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Job:
    id: str
    action: str
    profile: str
    request: dict[str, Any]
    log_path: Path
    executor: str = "host"
    command: str = ""
    status: str = "queued"
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    exit_code: int | None = None
    cancel_requested: bool = False
    claimed_by: str | None = None
    operator: str = "local-user"
    reason: str = "console"
    commit: str | None = None
    build_id: str | None = None
    phase: str = "queued"
    progress: int = 0
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    execution: dict[str, Any] = field(default_factory=dict)
    pipeline: dict[str, Any] = field(default_factory=dict)
    sequence: int = 0
    lines: deque[tuple[int, str, str | None]] = field(
        default_factory=lambda: deque(maxlen=5000), repr=False
    )
    condition: threading.Condition = field(
        default_factory=lambda: threading.Condition(threading.RLock()), repr=False
    )

    @property
    def event_log_path(self) -> Path:
        return self.log_path.with_suffix(".events.jsonl")

    def append(self, line: str, stage_id: str | None = None) -> int:
        clean = str(line).rstrip("\r\n")
        with self.condition:
            self.sequence += 1
            self.lines.append((self.sequence, clean, stage_id))
            self.condition.notify_all()
            return self.sequence

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "action": self.action,
            "profile": self.profile,
            "executor": self.executor,
            "command": self.command or f"imctl:{self.action}",
            "status": self.status,
            "createdAt": self.created_at,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "exitCode": self.exit_code,
            "lastSequence": self.sequence,
            "cancelRequested": self.cancel_requested,
            "operator": self.operator,
            "reason": self.reason,
            "commit": self.commit,
            "buildId": self.build_id,
            "phase": self.phase,
            "progress": self.progress,
            "artifacts": self.artifacts,
            "execution": self.execution,
            "pipeline": self.pipeline,
        }


class JobManager:
    """Serialize all lifecycle work while a host runner executes commands."""

    def __init__(self, *, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        self.log_dir = self.workspace / "build" / "logs" / "deploy-console"
        self.metadata_dir = (
            self.workspace / "build" / "reports" / "deploy-console" / "jobs"
        )
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, Job] = {}
        self.lock = threading.RLock()
        self.closed = False
        self.runner_id: str | None = None
        self.runner_last_seen = 0.0
        self.runner_capabilities: dict[str, Any] = {}
        self.telemetry: dict[str, Any] = {}
        self.telemetry_sequence = 0
        self.telemetry_condition = threading.Condition(threading.RLock())
        self.settings_path = (
            self.workspace
            / "build"
            / "runtime"
            / "deploy-console"
            / "settings"
            / "settings.json"
        )
        self.console_settings = self._load_settings()
        self._load_history()

    def submit(self, command: PreparedCommand) -> Job:
        if self.closed:
            raise RuntimeError("部署任务管理器正在关闭。")
        if command.request is None:
            raise RuntimeError("任务缺少经过验证的请求。")
        job = Job(
            id=uuid.uuid4().hex,
            action=command.action,
            profile=command.profile,
            request=dict(command.request),
            executor=command.executor,
            log_path=self.log_dir / "pending.log",
            operator=str(command.request.get("operator", "local-user")),
            reason=str(command.request.get("reason", "console")),
            execution=_initial_execution(command.request),
            pipeline=_initial_pipeline(command.request),
        )
        job.log_path = self.log_dir / f"{job.id}.log"
        with self.lock:
            self.jobs[job.id] = job
            self._trim_history()
            self._persist(job)
        return job

    def get(self, job_id: str) -> Job | None:
        if not _valid_job_id(job_id):
            return None
        with self.lock:
            return self.jobs.get(job_id)

    def list(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            jobs = sorted(
                self.jobs.values(), key=lambda item: item.created_at, reverse=True
            )
            return [job.public() for job in jobs[: max(1, min(limit, 200))]]

    def cancel(self, job_id: str) -> Job | None:
        job = self.get(job_id)
        if job is None:
            return None
        with job.condition:
            if job.status in TERMINAL_STATES:
                return job
            job.cancel_requested = True
            if job.status == "queued":
                job.status = "cancelled"
                job.finished_at = _now()
                _append_persistent_line(
                    job, "[CONSOLE] Task cancelled before execution."
                )
                _finish_pipeline(job, "cancelled")
            job.condition.notify_all()
        self._persist(job)
        return job

    def claim(self, runner_id: str) -> Job | None:
        self.heartbeat(runner_id, None)
        with self.lock:
            if any(job.status == "running" for job in self.jobs.values()):
                return None
            queued = sorted(
                (job for job in self.jobs.values() if job.status == "queued"),
                key=lambda item: item.created_at,
            )
            if not queued:
                return None
            job = queued[0]
            with job.condition:
                job.status = "running"
                job.started_at = _now()
                job.claimed_by = runner_id
                job.commit = str(self.runner_capabilities.get("git", {}).get("commit") or "") or None
                job.phase = "starting"
                job.progress = 0
                job.condition.notify_all()
            self._persist(job)
            return job

    def runner_job(self, job: Job) -> dict[str, Any]:
        return {
            "id": job.id,
            "request": job.request,
            "cancelRequested": job.cancel_requested,
        }

    def append_logs(
        self,
        job_id: str,
        runner_id: str,
        lines: list[str] | None = None,
        *,
        entries: list[dict[str, Any]] | None = None,
        command: str | None = None,
        phase: str | None = None,
        progress: int | None = None,
    ) -> Job | None:
        job = self._claimed_job(job_id, runner_id)
        if job is None:
            return None
        if command:
            job.command = command[:4096]
        has_structured_pipeline = bool(job.pipeline.get("stages"))
        has_structured_phases = bool(job.execution.get("phases"))
        if phase and not has_structured_pipeline and (phase != "running" or not has_structured_phases):
            job.phase = phase[:80]
        if progress is not None and not has_structured_pipeline:
            job.progress = max(job.progress, max(0, min(int(progress), 99)))
        rows: list[dict[str, Any]] = []
        if entries is not None:
            rows = entries[:500]
        elif lines is not None:
            rows = [{"line": line, "stageId": None} for line in lines[:500]]
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with (
            job.log_path.open("a", encoding="utf-8", newline="\n") as log_file,
            job.event_log_path.open("a", encoding="utf-8", newline="\n") as event_file,
        ):
            for row in rows:
                clean = str(row.get("line", "")).rstrip("\r\n")
                stage_id = _log_stage_id(job, row.get("stageId"))
                log_file.write(clean + "\n")
                sequence = job.append(clean, stage_id)
                event_file.write(
                    json.dumps(
                        {"sequence": sequence, "line": clean, "stageId": stage_id},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                _record_execution_line(job, clean)
        self._persist(job)
        return job

    def update_progress(
        self,
        job_id: str,
        runner_id: str,
        event: dict[str, Any],
    ) -> Job | None:
        job = self._claimed_job(job_id, runner_id)
        if job is None:
            return None
        with job.condition:
            _apply_pipeline_event(job, event)
        self._persist(job)
        return job

    def complete(
        self,
        job_id: str,
        runner_id: str,
        *,
        exit_code: int,
        status: str,
        build_id: str | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        execution: dict[str, Any] | None = None,
    ) -> Job | None:
        job = self._claimed_job(job_id, runner_id)
        if job is None:
            return None
        if status not in TERMINAL_STATES:
            status = "failed"
        with job.condition:
            job.exit_code = int(exit_code)
            job.finished_at = _now()
            job.status = "cancelled" if job.cancel_requested else status
            job.phase = job.status
            if build_id:
                job.build_id = build_id[:160]
            if artifacts:
                job.artifacts = artifacts[:50]
            if execution:
                job.execution.update(_safe_execution_result(execution))
            _finish_execution(job)
            _finish_pipeline(job, job.status)
            message = f"[CONSOLE] Task finished: {job.status} (exit {job.exit_code})"
            _append_persistent_line(job, message)
            job.condition.notify_all()
        self._persist(job)
        return job

    def control(self, job_id: str, runner_id: str) -> dict[str, Any] | None:
        job = self._claimed_job(job_id, runner_id)
        if job is None:
            return None
        return {"cancelRequested": job.cancel_requested, "status": job.status}

    def heartbeat(
        self, runner_id: str, capabilities: dict[str, Any] | None
    ) -> dict[str, Any]:
        with self.lock:
            for job in self.jobs.values():
                if job.status == "running" and job.claimed_by != runner_id:
                    message = (
                        "[CONSOLE] Previous host runner did not resume this task; "
                        "the task was marked interrupted."
                    )
                    with job.condition:
                        job.status = "interrupted"
                        job.phase = "interrupted"
                        job.finished_at = _now()
                        _append_persistent_line(job, message)
                        _finish_pipeline(job, "cancelled")
                    self._persist(job)
            self.runner_id = runner_id
            self.runner_last_seen = time.monotonic()
            if isinstance(capabilities, dict):
                self.runner_capabilities = dict(capabilities)
        return self.runner_status()

    def runner_status(self) -> dict[str, Any]:
        with self.lock:
            online = (
                bool(self.runner_id)
                and time.monotonic() - self.runner_last_seen <= RUNNER_STALE_SECONDS
            )
            return {
                "online": online,
                "id": self.runner_id if online else None,
                "capabilities": self.runner_capabilities if online else {},
            }

    def settings(self) -> dict[str, Any]:
        with self.lock:
            return dict(self.console_settings)

    def update_settings(self, *, telemetry_interval_seconds: int) -> dict[str, Any]:
        if telemetry_interval_seconds not in TELEMETRY_INTERVALS:
            raise ValueError("telemetryIntervalSeconds 仅允许 1、2、5、10 或 30。")
        with self.lock:
            self.console_settings = {
                "telemetryIntervalSeconds": telemetry_interval_seconds,
            }
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.settings_path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(self.console_settings, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temporary.replace(self.settings_path)
            return dict(self.console_settings)

    def update_telemetry(
        self, runner_id: str, telemetry: dict[str, Any]
    ) -> dict[str, Any]:
        self.heartbeat(runner_id, telemetry.get("capabilities"))
        with self.telemetry_condition:
            self.telemetry = dict(telemetry)
            self.telemetry_sequence += 1
            self.telemetry_condition.notify_all()
        return self.settings()

    def telemetry_snapshot(self, profile: str) -> dict[str, Any]:
        with self.telemetry_condition:
            telemetry = dict(self.telemetry)
            sequence = self.telemetry_sequence
        containers_by_profile = telemetry.get("containers", {})
        containers = (
            containers_by_profile.get(profile, [])
            if isinstance(containers_by_profile, dict)
            else []
        )
        metrics = telemetry.get("metrics", {})
        metric_rows = metrics.get("containers", []) if isinstance(metrics, dict) else []
        container_ids = {
            str(item.get("id", ""))
            for item in containers
            if isinstance(item, dict)
        }
        filtered_metrics = [
            item
            for item in metric_rows
            if isinstance(item, dict)
            and (
                str(item.get("id", "")) in container_ids
                or any(
                    str(item.get("id", "")).startswith(container_id)
                    or container_id.startswith(str(item.get("id", "")))
                    for container_id in container_ids
                    if container_id
                )
            )
        ]
        sampled_at = telemetry.get("sampledAt")
        return {
            "sequence": sequence,
            "profile": profile,
            "sampledAt": sampled_at,
            "receivedAt": telemetry.get("receivedAt"),
            "docker": telemetry.get("docker", {}),
            "host": telemetry.get("host", {}),
            "storage": telemetry.get("storage", {}),
            "containers": containers,
            "metrics": {
                "sampledAt": metrics.get("sampledAt") if isinstance(metrics, dict) else sampled_at,
                "containers": filtered_metrics,
            },
            "runner": self.runner_status(),
            "settings": self.settings(),
        }

    def telemetry_after(
        self, profile: str, after: int, *, timeout: float = 5.0
    ) -> dict[str, Any]:
        with self.telemetry_condition:
            if self.telemetry_sequence <= after:
                self.telemetry_condition.wait(timeout=timeout)
        return self.telemetry_snapshot(profile)

    def service_container_id(self, profile: str, service: str) -> str | None:
        snapshot = self.telemetry_snapshot(profile)
        for container in snapshot.get("containers", []):
            if (
                isinstance(container, dict)
                and container.get("service") == service
                and container.get("state") == "running"
            ):
                value = str(container.get("id", "")).strip()
                if value:
                    return value
        return None

    def events_after(
        self, job: Job, after: int, *, timeout: float = 15.0
    ) -> dict[str, Any]:
        after = max(0, after)
        with job.condition:
            if job.sequence <= after and job.status not in TERMINAL_STATES:
                job.condition.wait(timeout=timeout)
            sequence = job.sequence
            status = job.status
            memory_start = job.lines[0][0] if job.lines else sequence + 1
            memory_lines = [
                {"sequence": line_sequence, "line": line, "stageId": stage_id}
                for line_sequence, line, stage_id in job.lines
                if line_sequence > after
            ][:1000]
        # The log file is authoritative. Reading a bounded page from disk keeps
        # the complete history replayable after a console restart instead of
        # exposing only the in-memory tail. Live readers remain on the deque so
        # their latency does not grow with the total size of a long build log.
        lines = (
            memory_lines
            if after >= memory_start - 1
            else _read_log_page(
                job.log_path, after, limit=1000, event_path=job.event_log_path
            )
        )
        if not lines and sequence > after:
            lines = memory_lines
        if not lines and sequence <= after and status not in TERMINAL_STATES:
            return {"lines": [], "job": job.public()}
        with job.condition:
            return {"lines": lines, "job": job.public()}

    def shutdown(self) -> None:
        self.closed = True
        with self.telemetry_condition:
            self.telemetry_condition.notify_all()

    def _load_settings(self) -> dict[str, Any]:
        default = {"telemetryIntervalSeconds": 2}
        if not self.settings_path.is_file():
            return default
        try:
            payload = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return default
        interval = payload.get("telemetryIntervalSeconds") if isinstance(payload, dict) else None
        return (
            {"telemetryIntervalSeconds": interval}
            if interval in TELEMETRY_INTERVALS
            else default
        )

    def _claimed_job(self, job_id: str, runner_id: str) -> Job | None:
        job = self.get(job_id)
        if (
            job is None
            or job.claimed_by != runner_id
            or job.status not in {"running", "cancelled"}
        ):
            return None
        self.heartbeat(runner_id, None)
        return job

    def _persist(self, job: Job) -> None:
        self.metadata_dir.mkdir(parents=True, exist_ok=True)
        target = self.metadata_dir / f"{job.id}.json"
        temporary = self.metadata_dir / f"{job.id}.json.tmp"
        payload = {
            **job.public(),
            "request": job.request,
            "claimedBy": job.claimed_by,
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)

    def _load_history(self) -> None:
        paths = sorted(
            self.metadata_dir.glob("*.json"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )[:200]
        for path in paths:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                job_id = str(data["id"])
                if not _valid_job_id(job_id):
                    continue
                status = str(data.get("status", "interrupted"))
                if status not in TERMINAL_STATES and status not in {"queued", "running"}:
                    status = "interrupted"
                log_path = self.log_dir / f"{job_id}.log"
                job = Job(
                    id=job_id,
                    action=str(data.get("action", "unknown")),
                    profile=str(data.get("profile", "local")),
                    request=data.get("request", {}),
                    executor=str(data.get("executor", "host")),
                    command=str(data.get("command", "")),
                    log_path=log_path,
                    status=status,
                    created_at=str(data.get("createdAt", _now())),
                    started_at=data.get("startedAt"),
                    finished_at=data.get("finishedAt"),
                    exit_code=data.get("exitCode"),
                    cancel_requested=bool(data.get("cancelRequested", False)),
                    claimed_by=data.get("claimedBy"),
                    operator=str(data.get("operator", "local-user")),
                    reason=str(data.get("reason", "console")),
                    commit=data.get("commit"),
                    build_id=data.get("buildId"),
                    phase=str(data.get("phase", status)),
                    progress=int(data.get("progress", 100 if status in TERMINAL_STATES else 0)),
                    artifacts=data.get("artifacts", []) if isinstance(data.get("artifacts", []), list) else [],
                    execution=data.get("execution", {}) if isinstance(data.get("execution", {}), dict) else {},
                    pipeline=(
                        data.get("pipeline", {})
                        if isinstance(data.get("pipeline", {}), dict)
                        and isinstance(data.get("pipeline", {}).get("stages"), list)
                        else _legacy_pipeline(data)
                    ),
                )
                if job.event_log_path.is_file():
                    with job.event_log_path.open(
                        "r", encoding="utf-8", errors="replace"
                    ) as event_stream:
                        for line in event_stream:
                            try:
                                event = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            job.append(
                                str(event.get("line", "")),
                                _log_stage_id(job, event.get("stageId")),
                            )
                elif log_path.is_file():
                    with log_path.open(
                        "r", encoding="utf-8", errors="replace"
                    ) as log_stream:
                        for line in log_stream:
                            job.append(line, None)
                self.jobs[job_id] = job
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue

    def _trim_history(self) -> None:
        if len(self.jobs) <= 200:
            return
        removable = sorted(
            (job for job in self.jobs.values() if job.status in TERMINAL_STATES),
            key=lambda item: item.created_at,
        )
        for job in removable[: len(self.jobs) - 200]:
            self.jobs.pop(job.id, None)


def _valid_job_id(value: str) -> bool:
    return len(value) == 32 and all(character in "0123456789abcdef" for character in value)


def _append_persistent_line(
    job: Job, line: str, stage_id: str | None = None
) -> None:
    clean = str(line).rstrip("\r\n")
    sequence = job.append(clean, stage_id)
    job.log_path.parent.mkdir(parents=True, exist_ok=True)
    with (
        job.log_path.open("a", encoding="utf-8", newline="\n") as log_file,
        job.event_log_path.open("a", encoding="utf-8", newline="\n") as event_file,
    ):
        log_file.write(clean + "\n")
        event_file.write(
            json.dumps(
                {"sequence": sequence, "line": clean, "stageId": stage_id},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        )


def _read_log_page(
    path: Path,
    after: int,
    *,
    limit: int,
    event_path: Path | None = None,
) -> list[dict[str, Any]]:
    bounded_limit = max(1, min(limit, 5000))
    if event_path is not None and event_path.is_file():
        rows: list[dict[str, Any]] = []
        try:
            with event_path.open("r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                        sequence = int(event.get("sequence", 0))
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if sequence <= after:
                        continue
                    rows.append(
                        {
                            "sequence": sequence,
                            "line": str(event.get("line", "")),
                            "stageId": event.get("stageId")
                            if isinstance(event.get("stageId"), str)
                            else None,
                        }
                    )
                    if len(rows) >= bounded_limit:
                        break
        except OSError:
            return []
        return rows
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as stream:
            for sequence, line in enumerate(stream, start=1):
                if sequence <= after:
                    continue
                rows.append(
                    {
                        "sequence": sequence,
                        "line": line.rstrip("\r\n"),
                        "stageId": None,
                    }
                )
                if len(rows) >= bounded_limit:
                    break
    except OSError:
        return []
    return rows


def _subtask(identifier: str, label: str) -> dict[str, Any]:
    return {
        "id": identifier,
        "label": label,
        "status": "pending",
        "progress": None,
        "startedAt": None,
        "finishedAt": None,
        "durationMs": None,
        "detail": "",
    }


def _stage(
    identifier: str,
    label: str,
    subtasks: list[tuple[str, str]] | None = None,
    *,
    skipped: bool = False,
) -> dict[str, Any]:
    timestamp = _now() if skipped else None
    children = [_subtask(item_id, item_label) for item_id, item_label in (subtasks or [])]
    if skipped:
        for child in children:
            child["status"] = "skipped"
            child["progress"] = 100
            child["startedAt"] = timestamp
            child["finishedAt"] = timestamp
            child["durationMs"] = 0
    return {
        "id": identifier,
        "label": label,
        "status": "skipped" if skipped else "pending",
        "progress": 100 if skipped else None,
        "startedAt": timestamp,
        "finishedAt": timestamp,
        "durationMs": 0 if skipped else None,
        "detail": "",
        "subtasks": children,
    }


def _initial_pipeline(request: dict[str, Any]) -> dict[str, Any]:
    action = str(request.get("action", "unknown"))
    profile = str(request.get("profile", "local"))
    options = request.get("options", {})
    if not isinstance(options, dict):
        options = {}
    services = [
        str(service)
        for service in options.get("services", [])
        if isinstance(service, str)
    ]
    service_labels = {
        "im-mysql": "MySQL",
        "im-redis": "主 Redis",
        "im-redis-private-hot": "私聊热 Redis",
        "im-redis-group-hot": "群聊热 Redis",
        "im-files-init": "文件存储",
        "im-server": "IM Server",
        "im-api-server": "API Server",
        "im-frontend": "Web 前端",
        "im-admin-server": "Admin Server",
        "im-spring-ai": "Spring AI",
    }
    app_services = [
        (service, service_labels[service])
        for service in (
            "im-server",
            "im-api-server",
            "im-frontend",
            "im-admin-server",
            "im-spring-ai",
        )
        if not (
            service == "im-spring-ai"
            and (profile == "local" or options.get("no_ai") is True)
        )
    ]
    if action == "deploy" and options.get("rebuild") is True:
        infrastructure = [
            (service, service_labels.get(service, service))
            for service in services
            if service in {
                "im-mysql",
                "im-redis",
                "im-redis-private-hot",
                "im-redis-group-hot",
                "im-files-init",
            }
        ]
        applications = [
            (service, service_labels.get(service, service))
            for service in services
            if service not in {item[0] for item in infrastructure}
        ]
        stages = [
            _stage("preflight", "预检"),
            _stage(
                "cleanup",
                "清理选中服务",
                [(service, service_labels.get(service, service)) for service in services],
            ),
            _stage("infrastructure", "重建基础设施", infrastructure, skipped=not infrastructure),
            _stage("database", "SQL 初始化", [("reset", "重建业务数据库")], skipped="im-mysql" not in services),
            _stage("applications", "构建应用", applications, skipped=not applications),
            _stage("health", "健康检查", [(service, service_labels.get(service, service)) for service in services]),
        ]
    elif action == "deploy":
        recompile = profile == "sit" or (
            profile == "local" and options.get("recompile") is True
        )
        stages = [
            _stage("preflight", "环境预检"),
            _stage("compile", "编译应用", app_services, skipped=not recompile),
            _stage("middleware", "启动中间件"),
            _stage("database", "数据库初始化与迁移"),
            _stage("applications", "启动应用服务", app_services),
            _stage("health", "深度健康检查", app_services),
        ]
    elif action == "build":
        components = [] if options.get("docker_only") is True else [
            ("rust", "Rust 服务"),
            ("flutter-web", "Flutter Web"),
            ("flutter-desktop", "Flutter Desktop"),
            ("spring-ai", "Spring AI"),
        ]
        stages = [
            _stage("preflight", "源码隔离与污染检查"),
            _stage("components", "构建组件", components, skipped=not components),
            _stage("docker", "构建 Docker 镜像"),
            _stage("manifest", "生成构建清单"),
        ]
    elif action == "test":
        level = str(options.get("level", "fast"))
        gates = {
            "fast": [("rust", "Rust"), ("flutter", "Flutter"), ("manifest", "Manifest")],
            "full": [("pr-fast", "PR Fast"), ("coverage", "Coverage")],
            "sit": [("sit-gate", "SIT Gate")],
            "release": [("main-full", "Main Full"), ("gray-release", "Gray Release")],
        }.get(level, [])
        stages = [_stage("preflight", "门禁预检"), _stage("gates", "执行门禁", gates), _stage("report", "生成报告")]
    elif action in {"package_android", "package_desktop"}:
        mobile = action == "package_android"
        stages = [
            _stage("preflight", "工具链检查"),
            _stage("ffi", "Rust FFI", [("arm64-v8a", "arm64-v8a"), ("armeabi-v7a", "armeabi-v7a")]) if mobile else _stage("ffi", "Rust Bridge"),
            _stage("client", "客户端构建"),
            _stage("signing", "签名"),
            _stage("verify", "签名与安装包验证"),
            _stage("register", "登记产物"),
        ]
    elif action.startswith("db_"):
        stages = [_stage("preflight", "数据库连接预检")]
        if action == "db_migrate":
            stages.extend([_stage("backup", "迁移前备份"), _stage("database", "执行迁移"), _stage("health", "数据库检查")])
        elif action == "db_reset":
            stages.extend([_stage("database", "重建数据库"), _stage("health", "数据库检查")])
        else:
            stages.append(_stage("health", "数据库检查"))
    elif action.startswith("backup_"):
        stages = [_stage("preflight", "备份预检")]
        if action == "backup_restore":
            stages.extend([_stage("safety", "创建安全备份", skipped=options.get("no_safety_backup") is True), _stage("data", "恢复数据库"), _stage("verify", "校验与健康检查")])
        else:
            stages.extend([_stage("data", "导出备份" if action == "backup_create" else "读取备份"), _stage("verify", "加密与完整性校验")])
    elif action.startswith("release_"):
        stages = [_stage("preflight", "门禁与发布证据"), _stage("manifest", "不可变清单"), _stage("activate", "部署或记录发布"), _stage("health", "健康检查")]
    elif action.startswith("remote_"):
        stages = [_stage("preflight", "SSH 与主机指纹预检"), _stage("transfer", "传输或拉取发布"), _stage("activate", "远程执行"), _stage("health", "远程健康检查")]
    else:
        labels = {
            "doctor": "环境检查",
            "diagnose": "生产诊断",
            "status": "读取服务状态",
            "logs": "读取日志",
            "restart": "重启服务",
            "stop": "停止服务",
            "clean": "清理产物",
        }
        stages = [_stage("preflight", "预检"), _stage("execute", labels.get(action, "执行任务")), _stage("verify", "结果验证")]
    pipeline = {"version": 1, "stages": stages, "completedSubtasks": 0, "totalSubtasks": 0}
    _recalculate_pipeline_value(pipeline)
    return pipeline


def _legacy_pipeline(data: dict[str, Any]) -> dict[str, Any]:
    status = str(data.get("status", "interrupted"))
    stage = _stage("legacy", str(data.get("phase") or "历史任务"))
    stage["status"] = status if status in PIPELINE_STATES else "failed"
    stage["progress"] = 100 if status == "succeeded" else None
    stage["startedAt"] = data.get("startedAt")
    stage["finishedAt"] = data.get("finishedAt")
    pipeline = {"version": 1, "stages": [stage], "completedSubtasks": 0, "totalSubtasks": 1, "legacy": True}
    _recalculate_pipeline_value(pipeline)
    return pipeline


def _find_stage(job: Job, stage_id: str) -> dict[str, Any] | None:
    for stage in job.pipeline.get("stages", []):
        if isinstance(stage, dict) and stage.get("id") == stage_id:
            return stage
    return None


def _log_stage_id(job: Job, value: object) -> str | None:
    if not isinstance(value, str) or PIPELINE_ID_PATTERN.fullmatch(value) is None:
        return None
    return value if _find_stage(job, value) is not None else None


def _set_timing(item: dict[str, Any], status: str) -> None:
    now = _now()
    if status == "running" and not item.get("startedAt"):
        item["startedAt"] = now
    if status in PIPELINE_TERMINAL_STATES and not item.get("finishedAt"):
        if not item.get("startedAt"):
            item["startedAt"] = now
        item["finishedAt"] = now
    started = item.get("startedAt")
    finished = item.get("finishedAt")
    if isinstance(started, str) and isinstance(finished, str):
        try:
            delta = datetime.fromisoformat(finished) - datetime.fromisoformat(started)
            item["durationMs"] = max(0, int(delta.total_seconds() * 1000))
        except ValueError:
            item["durationMs"] = None


def _apply_pipeline_event(job: Job, event: dict[str, Any]) -> None:
    if not isinstance(event, dict) or set(event).difference(
        {"scope", "id", "parentId", "label", "status", "progress", "detail"}
    ):
        raise ValueError("流水线事件字段非法。")
    scope = event.get("scope")
    identifier = event.get("id")
    status = event.get("status")
    if scope not in {"stage", "subtask"}:
        raise ValueError("流水线事件 scope 非法。")
    if not isinstance(identifier, str) or PIPELINE_ID_PATTERN.fullmatch(identifier) is None:
        raise ValueError("流水线事件 id 非法。")
    if not isinstance(status, str) or status not in PIPELINE_STATES:
        raise ValueError("流水线事件状态非法。")
    progress = event.get("progress")
    if progress is not None and (isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100):
        raise ValueError("流水线进度必须为 0 到 100 的整数或 null。")
    detail = event.get("detail", "")
    if not isinstance(detail, str) or len(detail) > 240:
        raise ValueError("流水线详情必须是至多 240 个字符的字符串。")
    label = event.get("label", "")
    if not isinstance(label, str) or len(label) > 120:
        raise ValueError("流水线标签必须是至多 120 个字符的字符串。")
    if scope == "stage":
        if "parentId" in event or "label" in event:
            raise ValueError("已登记阶段不接受 parentId 或动态标签。")
        target = _find_stage(job, identifier)
        if target is None:
            raise ValueError("流水线阶段未登记。")
    else:
        parent_id = event.get("parentId")
        if not isinstance(parent_id, str) or PIPELINE_ID_PATTERN.fullmatch(parent_id) is None:
            raise ValueError("流水线子任务 parentId 非法。")
        parent = _find_stage(job, parent_id)
        if parent is None:
            raise ValueError("流水线子任务阶段未登记。")
        subtasks = parent.setdefault("subtasks", [])
        target = next(
            (item for item in subtasks if isinstance(item, dict) and item.get("id") == identifier),
            None,
        )
        if target is None:
            if not label.strip() or len(subtasks) >= 100:
                raise ValueError("动态子任务未登记或数量超限。")
            target = _subtask(identifier, label.strip()[:120])
            subtasks.append(target)
    current = str(target.get("status", "pending"))
    if current in PIPELINE_TERMINAL_STATES and status != current:
        raise ValueError("已结束的流水线节点不能改变状态。")
    if current == "running" and status == "pending":
        raise ValueError("执行中的流水线节点不能回到等待状态。")
    target["status"] = status
    target["progress"] = 100 if status in {"succeeded", "skipped"} else progress
    target["detail"] = detail
    _set_timing(target, status)
    if scope == "stage":
        if status == "skipped":
            for subtask in target.get("subtasks", []):
                if isinstance(subtask, dict) and subtask.get("status") == "pending":
                    subtask["status"] = "skipped"
                    subtask["progress"] = 100
                    subtask["detail"] = detail
                    _set_timing(subtask, "skipped")
        job.phase = str(target.get("label", identifier))[:80]
    else:
        parent = _find_stage(job, str(event.get("parentId")))
        if parent is not None and parent.get("status") == "pending":
            parent["status"] = "running"
            _set_timing(parent, "running")
            job.phase = str(parent.get("label", "running"))[:80]
    _recalculate_pipeline(job)
    with job.condition:
        job.condition.notify_all()


def _recalculate_pipeline_value(pipeline: dict[str, Any]) -> int:
    leaves: list[dict[str, Any]] = []
    for stage in pipeline.get("stages", []):
        if not isinstance(stage, dict):
            continue
        subtasks = [item for item in stage.get("subtasks", []) if isinstance(item, dict)]
        leaves.extend(subtasks or [stage])
    completed = sum(
        1
        for item in leaves
        if item.get("status") == "succeeded"
        or (item.get("status") == "skipped" and item.get("progress") == 100)
    )
    fractional = sum(
        (int(item.get("progress")) / 100)
        for item in leaves
        if item.get("status") == "running" and isinstance(item.get("progress"), int)
    )
    total = len(leaves)
    pipeline["completedSubtasks"] = completed
    pipeline["totalSubtasks"] = total
    return min(100, int(((completed + fractional) / total) * 100)) if total else 0


def _recalculate_pipeline(job: Job) -> None:
    job.progress = _recalculate_pipeline_value(job.pipeline)


def _finish_pipeline(job: Job, result: str) -> None:
    progress_before_finish = job.progress
    for stage in job.pipeline.get("stages", []):
        if not isinstance(stage, dict):
            continue
        if stage.get("status") == "running":
            stage["status"] = "succeeded" if result == "succeeded" else result if result in {"failed", "cancelled"} else "cancelled"
            _set_timing(stage, str(stage["status"]))
        elif stage.get("status") == "pending":
            stage["status"] = "skipped"
            stage["progress"] = 100 if result == "succeeded" else None
            if result != "succeeded":
                stage["detail"] = "任务结束前未执行。"
            _set_timing(stage, "skipped")
        for subtask in stage.get("subtasks", []):
            if not isinstance(subtask, dict):
                continue
            if subtask.get("status") == "running":
                subtask["status"] = "succeeded" if result == "succeeded" else result if result in {"failed", "cancelled"} else "cancelled"
                _set_timing(subtask, str(subtask["status"]))
            elif subtask.get("status") == "pending":
                subtask["status"] = "skipped"
                subtask["progress"] = 100 if result == "succeeded" else None
                if result != "succeeded":
                    subtask["detail"] = "任务结束前未执行。"
                _set_timing(subtask, "skipped")
    recalculated = _recalculate_pipeline_value(job.pipeline)
    job.progress = 100 if result == "succeeded" else min(progress_before_finish, recalculated)


def _safe_execution_result(value: dict[str, Any]) -> dict[str, Any]:
    """Bound runner-supplied deployment evidence before persisting it."""
    result: dict[str, Any] = {}
    digests = value.get("imageDigests")
    if isinstance(digests, dict):
        cleaned_digests: dict[str, dict[str, str]] = {}
        for phase in ("before", "after"):
            entries = digests.get(phase)
            if not isinstance(entries, dict):
                continue
            cleaned_digests[phase] = {
                str(service)[:80]: str(digest)[:160]
                for service, digest in list(entries.items())[:20]
            }
        result["imageDigests"] = cleaned_digests
    rebuilt = value.get("rebuiltContainers")
    if isinstance(rebuilt, list):
        result["rebuiltContainers"] = [
            {
                "service": str(item.get("service", ""))[:80],
                "before": str(item.get("before") or "")[:160],
                "after": str(item.get("after") or "")[:160],
            }
            for item in rebuilt[:20]
            if isinstance(item, dict)
        ]
    return result


def _initial_execution(request: dict[str, Any]) -> dict[str, Any]:
    options = request.get("options", {})
    services = options.get("services", []) if isinstance(options, dict) else []
    selected = [service for service in services if isinstance(service, str)]
    return {
        "selectedServices": selected,
        "removedContainers": [],
        "sqlFiles": [],
        "phases": [],
        "finalHealth": {},
    }


def _append_unique(values: list[str], value: str) -> None:
    if value and value not in values:
        values.append(value)


def _record_execution_line(job: Job, line: str) -> None:
    phase_match = REBUILD_PHASE_PATTERN.match(line)
    if phase_match:
        phase_index = int(phase_match.group(1))
        phase_total = max(1, int(phase_match.group(2)))
        phases = job.execution.setdefault("phases", [])
        for previous in phases:
            if previous.get("status") == "running":
                previous["status"] = "succeeded"
        phase = {
            "index": phase_index,
            "total": phase_total,
            "name": phase_match.group(3)[:120],
            "status": "running",
        }
        phases.append(phase)
        if not job.pipeline.get("stages"):
            job.phase = phase["name"]
            job.progress = max(job.progress, min(95, int(((phase_index - 1) / phase_total) * 100) + 2))
        return

    removal_match = REMOVED_CONTAINERS_PATTERN.match(line)
    if removal_match:
        removed = job.execution.setdefault("removedContainers", [])
        for container in removal_match.group(1).split(","):
            _append_unique(removed, container.strip()[:160])
        return

    sql_match = SQL_IMPORT_PATTERN.match(line)
    if sql_match:
        sql_files = job.execution.setdefault("sqlFiles", [])
        _append_unique(sql_files, Path(sql_match.group(1)).name[:160])
        return

    migration_match = MIGRATION_PATTERN.match(line)
    if migration_match:
        sql_files = job.execution.setdefault("sqlFiles", [])
        migration = Path(migration_match.group(1)).name
        if not migration.lower().endswith(".sql"):
            migration += ".sql"
        _append_unique(sql_files, migration[:160])
        return

    health_match = REBUILD_HEALTH_PATTERN.match(line)
    if health_match:
        health = job.execution.setdefault("finalHealth", {})
        health[health_match.group(1)] = {
            "status": health_match.group(2),
            "detail": health_match.group(3)[:240],
        }


def _finish_execution(job: Job) -> None:
    phases = job.execution.get("phases", [])
    if not isinstance(phases, list):
        return
    for phase in phases:
        if phase.get("status") == "running":
            phase["status"] = "succeeded" if job.status == "succeeded" else job.status
