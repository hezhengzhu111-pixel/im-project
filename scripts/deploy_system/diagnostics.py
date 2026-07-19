"""Production-readiness diagnostics and evidence report generation."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import paths
from .packaging import package_readiness
from .remote import remote_readiness
from .source_guard import check_source_pollution


REPORT_DIR = paths.REPORTS_DIR / "deploy-console"


def diagnose() -> dict[str, Any]:
    docker = shutil.which("docker")
    docker_result = (
        subprocess.run(
            [docker, "info", "--format", "{{.ServerVersion}}"],
            cwd=str(paths.PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if docker
        else None
    )
    source_clean = not check_source_pollution(paths.PROJECT_ROOT, verbose=True)
    manifest = _manifest_readiness()
    gates = _gate_readiness()
    packages = package_readiness()
    remote = remote_readiness()
    secrets = _secret_readiness()
    checks = {
        "sourceClean": source_clean,
        "docker": bool(docker_result and docker_result.returncode == 0),
        "manifestCurrent": manifest["current"],
        "deployConsoleGate": gates.get("deploy-console", {}).get("passed", False),
        "manifestGate": gates.get("manifest", {}).get("passed", False),
        "prFastGate": gates.get("pr-fast", {}).get("passed", False),
        "fullGate": gates.get("scene-full", {}).get("passed", False),
        "sitGate": gates.get("scene-sit", {}).get("passed", False),
        "releaseGate": gates.get("scene-release", {}).get("passed", False),
        "androidProductionSigning": packages["androidSigning"],
        "desktopProductionSigning": packages["windowsSigning"],
        "backupEncryption": secrets["backupEncryption"],
        "remoteProduction": remote.get("ready", False),
    }
    report = {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "status": "ready" if all(checks.values()) else "not-ready",
        "checks": checks,
        "dockerVersion": docker_result.stdout.strip() if docker_result and docker_result.returncode == 0 else None,
        "manifest": manifest,
        "gates": gates,
        "packages": packages,
        "secrets": secrets,
        "remote": remote,
    }
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "readiness.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (REPORT_DIR / "readiness.md").write_text(_markdown(report), encoding="utf-8")
    print(f"[DIAGNOSE] {report['status'].upper()}")
    for name, passed in checks.items():
        print(f"  {'PASS' if passed else 'NOT READY'} {name}")
    print(f"[DIAGNOSE] Report: {paths.relative(REPORT_DIR / 'readiness.json')}")
    return report


def _manifest_readiness() -> dict[str, Any]:
    try:
        manifest = json.loads(paths.MANIFEST_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"current": False, "reason": "missing-or-invalid"}
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(paths.PROJECT_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    commit = result.stdout.strip() if result.returncode == 0 else "unknown"
    return {
        "current": manifest.get("commit") == commit,
        "commit": manifest.get("commit"),
        "currentCommit": commit,
        "buildId": manifest.get("buildId"),
        "imageDigests": manifest.get("dockerImageDigests", {}),
    }


def _gate_readiness() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    commit_result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(paths.PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    commit = commit_result.stdout.strip() if commit_result.returncode == 0 else "unknown"
    for name in (
        "deploy-console",
        "manifest",
        "pr-fast",
        "scene-full",
        "scene-sit",
        "scene-release",
    ):
        path = paths.REPORTS_DIR / "test" / f"test-{name}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            result[name] = {"passed": False, "reason": "missing-or-invalid"}
            continue
        summary = data.get("summary", {}) if isinstance(data, dict) else {}
        report_commit = data.get("commit") if isinstance(data, dict) else None
        worktree_dirty = data.get("worktree_dirty", True) if isinstance(data, dict) else True
        result[name] = {
            "passed": (
                isinstance(summary, dict)
                and int(summary.get("fail", 1)) == 0
                and int(summary.get("pass", 0)) > 0
                and report_commit == commit
                and worktree_dirty is False
            ),
            "generatedAt": data.get("generated_at") if isinstance(data, dict) else None,
            "commit": report_commit,
            "worktreeDirty": worktree_dirty,
            "report": paths.relative(path),
        }
    return result


def _secret_readiness() -> dict[str, bool]:
    root = paths.RUNTIME_DIR / "secrets"
    return {
        "androidSigning": (root / "android-signing.env").is_file(),
        "windowsSigning": (root / "windows-signing.env").is_file(),
        "backupEncryption": (root / "backup-encryption.key").is_file(),
        "remoteConfiguration": (root / "remote-production.json").is_file(),
    }


def _markdown(report: dict[str, Any]) -> str:
    lines = [
        "# Deploy Console Production Readiness",
        "",
        f"- Generated: `{report['generatedAt']}`",
        f"- Overall: **{report['status'].upper()}**",
        "",
        "| Check | Result |",
        "| --- | --- |",
    ]
    for name, passed in report["checks"].items():
        lines.append(f"| {name} | {'PASS' if passed else 'NOT READY'} |")
    lines.append("")
    return "\n".join(lines)
