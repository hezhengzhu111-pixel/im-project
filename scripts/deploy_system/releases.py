"""Immutable release preparation, deployment history, and application rollback."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from deploy_utils import DeploymentConfig, validate_compose_services
from . import paths
from .core import wait_parallel


RELEASE_DIR = paths.RUNTIME_DIR / "deploy-console" / "releases"
CURRENT_FILE = RELEASE_DIR / "current.json"
REQUIRED_GATES = (
    "deploy-console",
    "manifest",
    "pr-fast",
    "scene-full",
    "scene-sit",
    "scene-release",
)
APPLICATION_SERVICES = (
    "im-server",
    "im-api-server",
    "im-frontend",
    "im-admin-server",
    "im-spring-ai",
)


def prepare_release(*, profile: str = "prod") -> dict[str, Any]:
    if profile != "prod":
        raise SystemExit("Immutable release preparation is reserved for the prod profile.")
    manifest = _load_manifest()
    commit = _git_commit()
    if manifest.get("commit") != commit:
        raise SystemExit("Build manifest does not belong to the current Git commit; rebuild before release.")
    gates = _required_gate_evidence(commit)
    failed = [name for name, evidence in gates.items() if not evidence["passed"]]
    if failed:
        raise SystemExit("Production release blocked by gates: " + ", ".join(failed))
    digests = manifest.get("dockerImageDigests")
    if not isinstance(digests, dict):
        raise SystemExit("Build manifest has no immutable Docker image digests.")
    missing = [service for service in APPLICATION_SERVICES if not str(digests.get(service, "")).startswith("sha256:")]
    if missing:
        raise SystemExit("Release is missing immutable images: " + ", ".join(missing))
    _verify_manifest_artifacts(manifest)
    _verify_production_client_packages(commit)

    release_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{commit[:12]}"
    release = {
        "schemaVersion": 1,
        "id": release_id,
        "profile": profile,
        "status": "prepared",
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "commit": commit,
        "buildId": manifest.get("buildId"),
        "images": {service: digests[service] for service in APPLICATION_SERVICES},
        "gates": gates,
        "artifacts": manifest.get("artifacts", []),
        "deployments": [],
    }
    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    _write_json(RELEASE_DIR / f"{release_id}.json", release)
    print(f"[RELEASE] Prepared immutable release: {release_id}")
    return release


def deploy_release(
    config: DeploymentConfig,
    release_id: str,
    *,
    timeout_seconds: int = 600,
) -> dict[str, Any]:
    release = _load_release(release_id)
    if release.get("status") not in {"prepared", "deployed", "rolled-back"}:
        raise SystemExit(f"Release cannot be deployed from status {release.get('status')}.")
    previous = _current_release_id()
    _deploy_images(config, release, timeout_seconds=timeout_seconds)
    event = {
        "deployedAt": datetime.now(timezone.utc).isoformat(),
        "previousRelease": previous,
    }
    release["status"] = "deployed"
    release.setdefault("deployments", []).append(event)
    _write_json(RELEASE_DIR / f"{release_id}.json", release)
    _write_json(CURRENT_FILE, {"releaseId": release_id, **event})
    print(f"[RELEASE] Deployed: {release_id}")
    return release


def rollback_release(
    config: DeploymentConfig,
    release_id: str | None = None,
    *,
    timeout_seconds: int = 600,
) -> dict[str, Any]:
    current_id = _current_release_id()
    if not current_id:
        raise SystemExit("No deployed release is recorded.")
    current = _load_release(current_id)
    target_id = release_id
    if not target_id:
        deployments = current.get("deployments", [])
        if isinstance(deployments, list) and deployments:
            target_id = deployments[-1].get("previousRelease")
    if not isinstance(target_id, str) or not target_id:
        raise SystemExit("No previous release is available for rollback.")
    target = _load_release(target_id)
    _deploy_images(config, target, timeout_seconds=timeout_seconds)
    target["status"] = "deployed"
    target.setdefault("deployments", []).append(
        {"deployedAt": datetime.now(timezone.utc).isoformat(), "rollbackFrom": current_id}
    )
    current["status"] = "rolled-back"
    _write_json(RELEASE_DIR / f"{current_id}.json", current)
    _write_json(RELEASE_DIR / f"{target_id}.json", target)
    _write_json(
        CURRENT_FILE,
        {"releaseId": target_id, "rolledBackAt": datetime.now(timezone.utc).isoformat(), "from": current_id},
    )
    print(f"[RELEASE] Rolled back {current_id} -> {target_id}")
    return target


def release_history() -> list[dict[str, Any]]:
    if not RELEASE_DIR.is_dir():
        return []
    result = []
    for path in sorted(RELEASE_DIR.glob("*.json"), reverse=True):
        if path.name == CURRENT_FILE.name:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            result.append(data)
    return result


def _deploy_images(config: DeploymentConfig, release: dict[str, Any], *, timeout_seconds: int) -> None:
    images = release.get("images")
    if not isinstance(images, dict):
        raise SystemExit("Release image mapping is invalid.")
    services = [service for service in APPLICATION_SERVICES if service in images]
    validate_compose_services(config, services)
    override = RELEASE_DIR / f"compose-{release['id']}.yml"
    override.parent.mkdir(parents=True, exist_ok=True)
    lines = ["services:"]
    for service in services:
        digest = str(images[service])
        if not digest.startswith("sha256:"):
            raise SystemExit(f"Release image for {service} is not immutable.")
        lines.extend([f"  {service}:", f'    image: "{digest}"'])
    override.write_text("\n".join(lines) + "\n", encoding="utf-8")
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker CLI is required for release deployment.")
    command = [
        docker,
        "compose",
        "--project-name",
        config.project_name,
        "--env-file",
        str(config.env_file),
        "-f",
        str(config.compose_file),
        "-f",
        str(override),
        "up",
        "-d",
        "--no-build",
        "--pull",
        "never",
        *services,
    ]
    subprocess.run(command, cwd=str(config.project_dir), check=True)
    wait_parallel(config, services, timeout_seconds=timeout_seconds)


def _required_gate_evidence(commit: str) -> dict[str, dict[str, Any]]:
    evidence: dict[str, dict[str, Any]] = {}
    for name in REQUIRED_GATES:
        path = paths.REPORTS_DIR / "test" / f"test-{name}.json"
        if not path.is_file():
            evidence[name] = {"passed": False, "reason": "missing", "report": paths.relative(path)}
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            evidence[name] = {"passed": False, "reason": "invalid", "report": paths.relative(path)}
            continue
        summary = data.get("summary", {}) if isinstance(data, dict) else {}
        report_commit = data.get("commit") if isinstance(data, dict) else None
        worktree_dirty = data.get("worktree_dirty", True) if isinstance(data, dict) else True
        passed = (
            isinstance(summary, dict)
            and int(summary.get("fail", 1)) == 0
            and int(summary.get("pass", 0)) > 0
            and report_commit == commit
            and worktree_dirty is False
        )
        evidence[name] = {
            "passed": passed,
            "generatedAt": data.get("generated_at") if isinstance(data, dict) else None,
            "commit": report_commit,
            "worktreeDirty": worktree_dirty,
            "report": paths.relative(path),
        }
    return evidence


def _verify_manifest_artifacts(manifest: dict[str, Any]) -> None:
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        raise SystemExit("Build manifest contains no artifacts.")
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise SystemExit("Build manifest artifact entry is invalid.")
        relative = artifact.get("path")
        expected = artifact.get("sha256")
        if not isinstance(relative, str) or not relative.startswith("build/dist/") or not isinstance(expected, str):
            raise SystemExit("Build manifest artifact path/checksum is invalid.")
        path = (paths.PROJECT_ROOT / relative).resolve()
        if paths.DIST_DIR.resolve() not in path.parents or not path.is_file() or _sha256(path) != expected:
            raise SystemExit(f"Build artifact checksum mismatch: {relative}")


def _verify_production_client_packages(commit: str) -> None:
    package_dir = paths.DIST_DIR / "packages"
    required = {
        "Android APK": list(package_dir.glob("android/*.apk")),
        "Windows installer": list(package_dir.glob("windows/*-setup.exe")),
    }
    failures: list[str] = []
    for label, candidates in required.items():
        accepted = False
        for package in candidates:
            metadata_path = package.with_suffix(package.suffix + ".json")
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(metadata, dict):
                continue
            package_commit = metadata.get("commit")
            if (
                metadata.get("name") == package.name
                and metadata.get("signatureStatus") == "production-signed"
                and isinstance(package_commit, str)
                and commit.startswith(package_commit)
                and metadata.get("size") == package.stat().st_size
                and metadata.get("sha256") == _sha256(package)
            ):
                accepted = True
                break
        if not accepted:
            failures.append(label)
    if failures:
        raise SystemExit(
            "Production release requires current-commit, checksum-valid, production-signed client packages: "
            + ", ".join(failures)
        )


def _load_manifest() -> dict[str, Any]:
    if not paths.MANIFEST_FILE.is_file():
        raise SystemExit("Build manifest is missing; run imctl build first.")
    try:
        data = json.loads(paths.MANIFEST_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit("Build manifest is invalid.") from exc
    if not isinstance(data, dict):
        raise SystemExit("Build manifest must be an object.")
    return data


def _load_release(release_id: str) -> dict[str, Any]:
    if not release_id or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for character in release_id):
        raise SystemExit("Invalid release ID.")
    path = (RELEASE_DIR / f"{release_id}.json").resolve()
    if path.parent != RELEASE_DIR.resolve() or not path.is_file():
        raise SystemExit(f"Release does not exist: {release_id}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit("Release record is invalid.") from exc
    if not isinstance(data, dict):
        raise SystemExit("Release record must be an object.")
    return data


def _current_release_id() -> str | None:
    try:
        data = json.loads(CURRENT_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    value = data.get("releaseId") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def _git_commit() -> str:
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(paths.PROJECT_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if result.returncode != 0:
        raise SystemExit("Cannot determine the current Git commit.")
    return result.stdout.strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
