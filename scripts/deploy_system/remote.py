"""Strict single-host Linux deployment with pinned SSH identity and host key."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import paths
from .releases import release_history


SECRET_DIR = paths.RUNTIME_DIR / "secrets"
CONFIG_FILE = SECRET_DIR / "remote-production.json"
HOST_PATTERN = re.compile(r"[A-Za-z0-9.-]{1,253}")
USER_PATTERN = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
PROJECT_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
REMOTE_DIR_PATTERN = re.compile(r"/[A-Za-z0-9_./-]{1,240}")
SERVICES = (
    "im-server",
    "im-api-server",
    "im-frontend",
    "im-admin-server",
    "im-spring-ai",
)


def remote_check() -> None:
    target = _load_target()
    command = (
        "set -eu; command -v docker >/dev/null; "
        "docker version --format '{{.Server.Version}}'; "
        "docker compose version; "
        f"test -d {shlex.quote(target['remoteDir'])} || true"
    )
    _run_ssh(target, command)
    print("[REMOTE] Host key, SSH identity, Docker and Compose checks passed.")


def remote_deploy(release_id: str) -> None:
    target = _load_target()
    release = _release(release_id)
    if release.get("status") not in {"prepared", "deployed", "rolled-back"}:
        raise SystemExit("Remote deployment requires a prepared release.")
    env_file = target["environmentFile"]
    command = [
        sys.executable,
        str(paths.PROJECT_ROOT / "scripts" / "remote_deploy.py"),
        "--host",
        target["host"],
        "--user",
        target["user"],
        "--port",
        str(target["port"]),
        "--identity-file",
        str(target["identityFile"]),
        "--ssh-option",
        f"UserKnownHostsFile={target['knownHostsFile']}",
        "--remote-dir",
        target["remoteDir"],
        "--project-name",
        target["projectName"],
        "--profile",
        "prod",
        "--all",
        "--skip-build",
        "--env-file",
        str(env_file),
    ]
    subprocess.run(command, cwd=str(paths.PROJECT_ROOT), check=True)
    _activate_release(target, release)
    print(f"[REMOTE] Deployed immutable release: {release_id}")


def remote_status() -> None:
    target = _load_target()
    compose = f"{target['remoteDir'].rstrip('/')}/build/runtime/compose/docker-compose.remote.yml"
    command = (
        f"docker compose --project-name {shlex.quote(target['projectName'])} "
        f"-f {shlex.quote(compose)} ps"
    )
    _run_ssh(target, command)


def remote_logs(service: str, *, tail: int = 200, follow: bool = False) -> None:
    if service not in SERVICES:
        raise SystemExit(f"Remote log service is not allowed: {service}")
    tail = max(1, min(int(tail), 5000))
    target = _load_target()
    compose = f"{target['remoteDir'].rstrip('/')}/build/runtime/compose/docker-compose.remote.yml"
    command = (
        f"docker compose --project-name {shlex.quote(target['projectName'])} "
        f"-f {shlex.quote(compose)} logs --no-color --tail {tail} "
        f"{'--follow ' if follow else ''}{shlex.quote(service)}"
    )
    _run_ssh(target, command)


def remote_rollback(release_id: str) -> None:
    target = _load_target()
    release = _release(release_id)
    _activate_release(target, release)
    print(f"[REMOTE] Rolled back to immutable release: {release_id}")


def remote_readiness() -> dict[str, Any]:
    try:
        target = _load_target()
    except SystemExit as exc:
        return {"ready": False, "reason": str(exc)}
    return {
        "ready": True,
        "host": target["host"],
        "user": target["user"],
        "port": target["port"],
        "hostKeyPinned": True,
        "rootForbidden": True,
    }


def _activate_release(target: dict[str, Any], release: dict[str, Any]) -> None:
    images = release.get("images")
    if not isinstance(images, dict) or any(not str(images.get(service, "")).startswith("sha256:") for service in SERVICES):
        raise SystemExit("Release does not contain every immutable application image.")
    work = paths.WORK_DIR / "deploy-console" / "remote"
    work.mkdir(parents=True, exist_ok=True)
    override = work / f"{release['id']}.yml"
    lines = ["services:"]
    for service in SERVICES:
        lines.extend([f"  {service}:", f'    image: "{images[service]}"'])
    override.write_text("\n".join(lines) + "\n", encoding="utf-8")

    remote_release_dir = f"{target['remoteDir'].rstrip('/')}/build/runtime/releases"
    remote_override = f"{remote_release_dir}/{release['id']}.yml"
    remote_temporary = f"/tmp/im-release-{release['id']}-{os.getpid()}.yml"
    _run_scp(target, override, remote_temporary)
    base_compose = f"{target['remoteDir'].rstrip('/')}/build/runtime/compose/docker-compose.remote.yml"
    inspect = " ".join(shlex.quote(str(images[service])) for service in SERVICES)
    services = " ".join(shlex.quote(service) for service in SERVICES)
    command = (
        f"set -eu; install -d -m 0750 {shlex.quote(remote_release_dir)}; "
        f"install -m 0640 {shlex.quote(remote_temporary)} {shlex.quote(remote_override)}; "
        f"rm -f {shlex.quote(remote_temporary)}; "
        f"for image in {inspect}; do docker image inspect \"$image\" >/dev/null; done; "
        f"docker compose --project-name {shlex.quote(target['projectName'])} "
        f"-f {shlex.quote(base_compose)} -f {shlex.quote(remote_override)} "
        f"up -d --no-build --pull never {services}"
    )
    _run_ssh(target, command)


def _load_target() -> dict[str, Any]:
    if not CONFIG_FILE.is_file():
        raise SystemExit("Remote production configuration is missing: build/runtime/secrets/remote-production.json")
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit("Remote production configuration is invalid JSON.") from exc
    allowed = {
        "host", "user", "port", "identityFile", "knownHostsFile", "remoteDir", "projectName", "environmentFile"
    }
    if not isinstance(raw, dict) or set(raw).difference(allowed):
        raise SystemExit("Remote production configuration contains unsupported fields.")
    host = raw.get("host")
    user = raw.get("user")
    port = raw.get("port", 22)
    remote_dir = raw.get("remoteDir")
    project = raw.get("projectName", "prod")
    if not isinstance(host, str) or HOST_PATTERN.fullmatch(host) is None:
        raise SystemExit("Remote host is invalid.")
    if not isinstance(user, str) or USER_PATTERN.fullmatch(user) is None or user == "root":
        raise SystemExit("Remote user must be a dedicated non-root Linux account.")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise SystemExit("Remote SSH port is invalid.")
    if (
        not isinstance(remote_dir, str)
        or REMOTE_DIR_PATTERN.fullmatch(remote_dir) is None
        or ".." in Path(remote_dir).parts
        or remote_dir == "/"
    ):
        raise SystemExit("Remote directory must be a fixed non-root absolute path.")
    if not isinstance(project, str) or PROJECT_PATTERN.fullmatch(project) is None:
        raise SystemExit("Remote Compose project name is invalid.")
    target = {
        "host": host,
        "user": user,
        "port": port,
        "identityFile": _secret_file(raw.get("identityFile"), "identityFile"),
        "knownHostsFile": _secret_file(raw.get("knownHostsFile"), "knownHostsFile"),
        "environmentFile": _secret_file(raw.get("environmentFile"), "environmentFile"),
        "remoteDir": remote_dir.rstrip("/"),
        "projectName": project,
    }
    return target


def _secret_file(value: object, field: str) -> Path:
    if not isinstance(value, str) or not value or Path(value).name != value:
        raise SystemExit(f"{field} must name a file under build/runtime/secrets.")
    path = (SECRET_DIR / value).resolve()
    if path.parent != SECRET_DIR.resolve() or not path.is_file():
        raise SystemExit(f"Remote secret file is missing: {field}")
    return path


def _release(release_id: str) -> dict[str, Any]:
    for release in release_history():
        if release.get("id") == release_id:
            return release
    raise SystemExit(f"Release does not exist: {release_id}")


def _ssh_base(target: dict[str, Any]) -> list[str]:
    ssh = shutil.which("ssh")
    if not ssh:
        raise SystemExit("OpenSSH client is required.")
    return [
        ssh,
        "-p",
        str(target["port"]),
        "-i",
        str(target["identityFile"]),
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={target['knownHostsFile']}",
        "-o",
        "ConnectTimeout=20",
        f"{target['user']}@{target['host']}",
    ]


def _run_ssh(target: dict[str, Any], command: str) -> None:
    subprocess.run([*_ssh_base(target), command], cwd=str(paths.PROJECT_ROOT), check=True)


def _run_scp(target: dict[str, Any], source: Path, remote_path: str) -> None:
    scp = shutil.which("scp")
    if not scp:
        raise SystemExit("OpenSSH scp is required.")
    command = [
        scp,
        "-P",
        str(target["port"]),
        "-i",
        str(target["identityFile"]),
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        f"UserKnownHostsFile={target['knownHostsFile']}",
        str(source),
        f"{target['user']}@{target['host']}:{remote_path}",
    ]
    subprocess.run(command, cwd=str(paths.PROJECT_ROOT), check=True)
