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
RUNNER_STALE_SECONDS = 20.0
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
    sequence: int = 0
    lines: deque[tuple[int, str]] = field(
        default_factory=lambda: deque(maxlen=5000), repr=False
    )
    condition: threading.Condition = field(
        default_factory=lambda: threading.Condition(threading.RLock()), repr=False
    )

    def append(self, line: str) -> None:
        clean = str(line).rstrip("\r\n")
        with self.condition:
            self.sequence += 1
            self.lines.append((self.sequence, clean))
            self.condition.notify_all()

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
                job.append("[CONSOLE] Task cancelled before execution.")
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
                job.progress = 1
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
        lines: list[str],
        *,
        command: str | None = None,
        phase: str | None = None,
        progress: int | None = None,
    ) -> Job | None:
        job = self._claimed_job(job_id, runner_id)
        if job is None:
            return None
        if command:
            job.command = command[:4096]
        has_structured_phases = bool(job.execution.get("phases"))
        if phase and (phase != "running" or not has_structured_phases):
            job.phase = phase[:80]
        if progress is not None:
            job.progress = max(job.progress, max(0, min(int(progress), 99)))
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with job.log_path.open("a", encoding="utf-8", newline="\n") as log_file:
            for line in lines[:500]:
                clean = str(line).rstrip("\r\n")
                log_file.write(clean + "\n")
                job.append(clean)
                _record_execution_line(job, clean)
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
            job.progress = 100
            if build_id:
                job.build_id = build_id[:160]
            if artifacts:
                job.artifacts = artifacts[:50]
            _finish_execution(job)
            message = f"[CONSOLE] Task finished: {job.status} (exit {job.exit_code})"
            job.append(message)
            job.condition.notify_all()
        with job.log_path.open("a", encoding="utf-8", newline="\n") as log_file:
            log_file.write(message + "\n")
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
                        job.append(message)
                    with job.log_path.open("a", encoding="utf-8", newline="\n") as log_file:
                        log_file.write(message + "\n")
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

    def events_after(
        self, job: Job, after: int, *, timeout: float = 15.0
    ) -> dict[str, Any]:
        after = max(0, after)
        with job.condition:
            if job.sequence <= after and job.status not in TERMINAL_STATES:
                job.condition.wait(timeout=timeout)
            lines = [
                {"sequence": sequence, "line": line}
                for sequence, line in job.lines
                if sequence > after
            ]
            return {"lines": lines, "job": job.public()}

    def shutdown(self) -> None:
        self.closed = True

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
                )
                if log_path.is_file():
                    for line in deque(
                        log_path.read_text(encoding="utf-8", errors="replace").splitlines(),
                        maxlen=5000,
                    ):
                        job.append(line)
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
