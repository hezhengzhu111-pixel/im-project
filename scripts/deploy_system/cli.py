from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from runtime_paths import DEFAULT_RUNTIME_ENV_FILE, PROJECT_ROOT, RUNTIME_DIR, relative
from .backups import create_backup, restore_backup, verify_backup
from .builder import BuildOptions, build_all, build_docker_images
from .context import RuntimeContext, create_context
from .core import ensure_runtime, load_runtime
from .database import check_database, ensure_database, migrate_database, reset_database
from .diagnostics import diagnose
from .middleware import (
    APPLICATION_REBUILD_SERVICES,
    MIDDLEWARE_REBUILD_SERVICES,
    REBUILDABLE_SERVICES,
    cleanup_forced_local_rebuild,
    down_middleware,
    middleware_status,
    ready_rebuild_services,
    up_middleware,
    validate_rebuild_dependencies,
    verify_rebuild_services,
)
from .packaging import package_android, package_desktop
from .profile import activate_profile_environment, get_available_profiles, load_profile
from .progress import running_stage, skip_stage, stage as progress_stage, subtask as progress_subtask
from .releases import deploy_release, prepare_release, release_history, rollback_release
from .remote import remote_check, remote_deploy, remote_logs, remote_rollback, remote_status
from .services import (
    down_services,
    normalize_services,
    restart_app_services,
    service_logs,
    status_services,
    up_services,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Unified deployment controller for IM Project.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
场景命令:
  python scripts/imctl.py dev              本地开发完整流程
  python scripts/imctl.py sit              SIT 环境部署并验收
  python scripts/imctl.py test fast        快速门控
  python scripts/imctl.py test full        完整门控
  python scripts/imctl.py test sit         SIT 门控
  python scripts/imctl.py test release     发布门控
  python scripts/imctl.py status           查看服务状态
  python scripts/imctl.py logs <服务>      查看服务日志
  python scripts/imctl.py down             停止所有服务

高级命令:
  python scripts/imctl.py advanced db reset --yes    重置数据库
  python scripts/imctl.py advanced clean all --yes   清理所有产物
  python scripts/imctl.py advanced build             高级构建
  python scripts/imctl.py advanced doctor            环境检查
        """
    )
    parser.add_argument("--profile", choices=get_available_profiles(), default="local",
                        help="部署配置文件（默认: local）")
    parser.add_argument("--env-file", help=f"Runtime env file. Defaults to {relative(DEFAULT_RUNTIME_ENV_FILE)}.")
    parser.add_argument("--yes", action="store_true", help="自动确认危险操作")
    parser.add_argument("--verbose", action="store_true", help="输出详细信息")
    parser.add_argument("--dry-run", action="store_true", help="仅显示将要执行的操作，不实际执行")

    sub = parser.add_subparsers(dest="command")

    # ========== Scene-driven commands (new) ==========

    # dev command - Local development
    dev = sub.add_parser("dev", help="本地开发完整流程：启动中间件、初始化数据库、启动服务")
    dev.add_argument("--rebuild", action="store_true", help="强制重新构建")
    dev.add_argument("--build", action="store_true", help="重新编译全部启用的应用服务镜像")
    dev.add_argument(
        "--services",
        nargs="+",
        choices=(*REBUILDABLE_SERVICES, "all"),
        help="强制重建的明确服务列表；使用 all 显式选择全部 LOCAL 服务",
    )
    dev.add_argument("--no-ai", action="store_true", help="不启动 AI 服务")

    # sit command - SIT deployment
    sit = sub.add_parser("sit", help="SIT 环境部署并验收")
    sit.add_argument("--rebuild", action="store_true", help="强制重新构建")
    sit.add_argument("--no-ai", action="store_true", help="不启动 AI 服务")

    # test command - Testing
    test = sub.add_parser("test", help="运行测试")
    test_sub = test.add_subparsers(dest="test_level")
    test_sub.add_parser("fast", help="快速门控：Rust fmt/check/test + Flutter analyze/test + manifest")
    test_sub.add_parser("full", help="完整门控：fast + integration + coverage")
    test_sub.add_parser("sit", help="SIT 门控：deploy + smoke/backend/e2ee + report")
    test_sub.add_parser("release", help="发布门控：full + sit + GO/NO-GO report")

    # down command - Stop services
    sub.add_parser("down", help="停止所有服务")

    # status command - Show status
    sub.add_parser("status", help="查看服务状态")

    # logs command - Show logs
    logs = sub.add_parser("logs", help="查看服务日志")
    logs.add_argument("service", help="服务名称")
    logs.add_argument("--tail", type=int, default=100, help="显示最后N行日志")
    logs.add_argument("-f", "--follow", action="store_true", help="实时跟踪日志")

    # Keep the control plane in a dedicated Compose project.  An IM profile's
    # "down" action must never stop the console that issued that action.
    console = sub.add_parser("console", help="管理本地 Docker 图形化部署控制台")
    console_sub = console.add_subparsers(dest="console_command")
    console_up = console_sub.add_parser("up", help="构建并启动部署控制台")
    console_up.add_argument("--build", action="store_true", help="启动前重新构建控制台镜像")
    console_sub.add_parser("down", help="停止部署控制台")
    console_sub.add_parser("status", help="查看部署控制台状态")
    console_logs = console_sub.add_parser("logs", help="查看部署控制台日志")
    console_logs.add_argument("--tail", type=int, default=200, help="显示末尾日志行数")
    console_logs.add_argument("-f", "--follow", action="store_true", help="持续跟踪日志")
    console_sub.add_parser("build", help="只构建部署控制台镜像")

    package = sub.add_parser("package", help="构建并签名客户端安装包")
    package_sub = package.add_subparsers(dest="package_target", required=True)
    package_android_parser = package_sub.add_parser("android", help="生成通用 Android release APK")
    package_android_parser.add_argument(
        "--test-signing", action="store_true", help="仅用于验收：使用 build/runtime/secrets 下的临时证书"
    )
    package_android_parser.add_argument(
        "--install-test", action="store_true", help="在已授权的 Android 设备上安装并启动验收"
    )
    package_desktop_parser = package_sub.add_parser("desktop", help="生成 Windows Inno Setup EXE")
    package_desktop_parser.add_argument(
        "--test-signing", action="store_true", help="仅用于验收：使用 build/runtime/secrets 下的临时证书"
    )
    package_desktop_parser.add_argument(
        "--no-install", action="store_true", help="缺少 Inno Setup 时不自动安装"
    )
    package_desktop_parser.add_argument(
        "--install-test", action="store_true", help="静默安装到 build/runtime 并执行启动验收"
    )

    backup = sub.add_parser("backup", help="创建、校验和受控恢复数据库备份")
    backup_sub = backup.add_subparsers(dest="backup_command", required=True)
    backup_create = backup_sub.add_parser("create", help="创建并校验数据库备份")
    backup_create.add_argument("--reason", default="manual", help="审计原因")
    backup_create.add_argument("--test-key", action="store_true", help="仅用于验收的临时加密密钥")
    backup_verify = backup_sub.add_parser("verify", help="校验备份完整性和加密")
    backup_verify.add_argument("backup_id")
    backup_verify.add_argument("--test-key", action="store_true")
    backup_restore = backup_sub.add_parser("restore", help="受控恢复数据库备份")
    backup_restore.add_argument("backup_id")
    backup_restore.add_argument("--yes", action="store_true", help="确认恢复")
    backup_restore.add_argument("--test-key", action="store_true")
    backup_restore.add_argument("--no-safety-backup", action="store_true", help="跳过恢复前安全备份")

    release = sub.add_parser("release", help="准备、部署和回滚不可变生产发布")
    release_sub = release.add_subparsers(dest="release_command", required=True)
    release_sub.add_parser("prepare", help="校验 commit、门禁、镜像和产物并准备发布")
    release_deploy = release_sub.add_parser("deploy", help="部署已准备的不可变发布")
    release_deploy.add_argument("release_id")
    release_deploy.add_argument("--yes", action="store_true")
    release_rollback = release_sub.add_parser("rollback", help="应用级回滚")
    release_rollback.add_argument("release_id", nargs="?")
    release_rollback.add_argument("--yes", action="store_true")
    release_sub.add_parser("history", help="查看发布历史")

    remote = sub.add_parser("remote", help="使用固定指纹和命令白名单管理单台 Linux 生产机")
    remote_sub = remote.add_subparsers(dest="remote_command", required=True)
    remote_sub.add_parser("check", help="检查 SSH 指纹、Docker 和 Compose")
    remote_deploy_parser = remote_sub.add_parser("deploy", help="远程部署不可变发布")
    remote_deploy_parser.add_argument("release_id")
    remote_deploy_parser.add_argument("--yes", action="store_true")
    remote_sub.add_parser("status", help="查看远程服务状态")
    remote_logs_parser = remote_sub.add_parser("logs", help="读取白名单服务日志")
    remote_logs_parser.add_argument(
        "service",
        choices=["im-server", "im-api-server", "im-frontend", "im-admin-server", "im-spring-ai"],
    )
    remote_logs_parser.add_argument("--tail", type=int, default=200)
    remote_logs_parser.add_argument("--follow", action="store_true", help="持续跟踪远程日志直到取消")
    remote_rollback_parser = remote_sub.add_parser("rollback", help="远程回滚不可变发布")
    remote_rollback_parser.add_argument("release_id")
    remote_rollback_parser.add_argument("--yes", action="store_true")

    sub.add_parser("diagnose", help="生成可视化部署控制台生产就绪报告")

    # ========== Advanced commands (hidden from main help) ==========

    advanced = sub.add_parser("advanced", help="高级命令（需要 --yes 确认危险操作）")
    advanced_sub = advanced.add_subparsers(dest="advanced_command")

    # advanced build
    adv_build = advanced_sub.add_parser("build", help="高级构建")
    adv_build.add_argument("--clean", action="store_true", help="构建前清理工作目录")
    adv_build.add_argument("--docker-only", action="store_true", help="只构建 Docker 镜像")
    adv_build.add_argument("--skip-desktop", action="store_true", help="在非 Windows runner 跳过桌面端构建")
    adv_build.add_argument("--package-images", action="store_true", help="打包镜像到 build/dist/images")
    adv_build.add_argument("--dry-run", action="store_true", help="仅显示操作")

    # advanced db
    adv_db = advanced_sub.add_parser("db", help="数据库管理")
    adv_db_sub = adv_db.add_subparsers(dest="db_command")
    adv_db_sub.add_parser("check", help="检查数据库状态")
    adv_db_sub.add_parser("migrate", help="执行数据库迁移")
    adv_db_reset = adv_db_sub.add_parser("reset", help="重置数据库（清空后重新初始化）")
    adv_db_reset.add_argument("--yes", action="store_true", help="自动确认危险操作")

    # advanced clean
    adv_clean = advanced_sub.add_parser("clean", help="清理构建产物或运行时文件")
    adv_clean.add_argument("target", choices=["runtime", "work", "dist", "logs", "cache", "all", "source-pollution"],
                           help="清理目标")
    adv_clean.add_argument("--yes", action="store_true", help="自动确认危险操作")

    # advanced doctor
    advanced_sub.add_parser("doctor", help="检查环境和依赖")

    # advanced restart
    adv_restart = advanced_sub.add_parser("restart", help="重启应用服务")
    adv_restart.add_argument("services", nargs="*", help="指定要重启的服务（默认全部）")

    # ========== Legacy commands (backward compatibility) ==========

    # up command - 完整部署 (legacy)
    up = sub.add_parser("up", help="[兼容] 完整部署")
    up_mode = up.add_mutually_exclusive_group()
    up_mode.add_argument("--all", action="store_true", help="重新部署中间件和应用服务")
    up_mode.add_argument("--server", action="store_true", help="只部署应用服务")
    up.add_argument("--no-build", action="store_true", help="不重新构建")
    up.add_argument("--dry-run", action="store_true", help="仅显示操作")

    # build command - 构建 (legacy)
    build = sub.add_parser("build", help="[兼容] 增量构建所有组件")
    build.add_argument("--clean", action="store_true", help="构建前清理")
    build.add_argument("--docker-only", action="store_true", help="只构建 Docker 镜像")
    build.add_argument("--skip-desktop", action="store_true", help="在非 Windows runner 跳过桌面端构建")
    build.add_argument("--package-images", action="store_true", help="打包镜像")
    build.add_argument("--dry-run", action="store_true", help="仅显示操作")

    # restart command - 重启服务 (legacy)
    restart = sub.add_parser("restart", help="[兼容] 重启应用服务")
    restart.add_argument("services", nargs="*", help="指定要重启的服务")

    # db command - 数据库管理 (legacy)
    db = sub.add_parser("db", help="[兼容] 数据库管理")
    db_sub = db.add_subparsers(dest="db_command")
    db_sub.add_parser("check", help="检查数据库状态")
    db_sub.add_parser("migrate", help="执行数据库迁移")
    db_reset = db_sub.add_parser("reset", help="重置数据库")
    db_reset.add_argument("--yes", action="store_true", help="自动确认")

    # clean command - 清理 (legacy)
    clean = sub.add_parser("clean", help="[兼容] 清理构建产物")
    clean.add_argument("target", choices=["runtime", "work", "dist", "logs", "cache", "all", "source-pollution"],
                       help="清理目标")
    clean.add_argument("--yes", action="store_true", help="自动确认")

    # doctor command - 环境检查 (legacy)
    sub.add_parser("doctor", help="[兼容] 环境检查")

    return parser


def _require_yes(args, message: str) -> None:
    if args.yes:
        return
    print(message)
    raise SystemExit("Re-run with --yes to confirm.")


@dataclass
class _DoctorCheck:
    """Result of a single doctor check."""

    name: str
    status: str  # PASS | WARN | FAIL | SKIP
    message: str = ""
    required: bool = True


# ---------------------------------------------------------------------------
# Doctor helpers
# ---------------------------------------------------------------------------

def _is_ci() -> bool:
    """Return True when running in a CI environment."""
    ci = os.environ.get("CI", "").lower()
    return ci in ("1", "true", "yes") or os.environ.get("GITHUB_ACTIONS") == "true"


def _record(checks: list[_DoctorCheck], check: _DoctorCheck) -> None:
    checks.append(check)
    tag = f"[{check.status}]"
    print(f"[DOCTOR] {tag:<6} {check.name}", end="")
    if check.message:
        print(f" - {check.message}")
    else:
        print()


def _check_python_version() -> _DoctorCheck:
    """Verify the Python interpreter is new enough for the deployment scripts."""
    if sys.version_info >= (3, 10):
        return _DoctorCheck("Python version", "PASS", f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")
    return _DoctorCheck(
        "Python version",
        "FAIL",
        f"Python {sys.version_info.major}.{sys.version_info.minor} is too old; >= 3.10 required",
    )


def _check_pyyaml() -> _DoctorCheck:
    try:
        import yaml  # noqa: F401
        return _DoctorCheck("PyYAML", "PASS", "available")
    except ImportError:  # pragma: no cover
        return _DoctorCheck(
            "PyYAML",
            "FAIL",
            "missing; run: pip3 install -r scripts/requirements.txt",
        )


def _check_runtime_files(env_file: str | Path | None) -> _DoctorCheck:
    from deploy_utils import prepare_runtime_files

    try:
        prepare_runtime_files(env_file=env_file)
        return _DoctorCheck("Runtime files", "PASS", "generated")
    except SystemExit as exc:
        return _DoctorCheck("Runtime files", "FAIL", f"could not generate: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _DoctorCheck("Runtime files", "FAIL", str(exc))


def _check_project_layout() -> _DoctorCheck:
    """Check that the repository contains the expected source layout."""
    from . import paths

    required = [
        paths.RUST_SOURCE / "Cargo.toml",
        paths.RUST_SOURCE / "apps" / "api-server" / "Dockerfile",
        paths.RUST_SOURCE / "apps" / "im-server" / "Dockerfile",
        paths.RUST_SOURCE / "apps" / "admin-server" / "Dockerfile",
        paths.SPRING_AI_SOURCE / "Dockerfile",
        paths.FLUTTER_SOURCE / "apps" / "web" / "pubspec.yaml",
        paths.FLUTTER_SOURCE / "apps" / "web" / "Dockerfile",
        paths.FLUTTER_SOURCE / "apps" / "web" / "nginx.conf",
        paths.INIT_SQL,
        paths.GENERATED_COMPOSE_FILE,
    ]
    missing = [relative(path) for path in required if not path.is_file()]
    if not paths.MIGRATIONS_DIR.is_dir():
        missing.append(relative(paths.MIGRATIONS_DIR))
    if missing:
        return _DoctorCheck("Project layout", "FAIL", "missing: " + ", ".join(missing))
    return _DoctorCheck("Project layout", "PASS", "all required files present")


def _check_source_pollution() -> _DoctorCheck:
    from . import paths
    from .source_guard import check_source_pollution

    polluted = check_source_pollution(paths.PROJECT_ROOT, verbose=False)
    if polluted:
        return _DoctorCheck(
            "Source pollution",
            "FAIL",
            "build/dependency artifacts detected in source directories; run 'python scripts/imctl.py clean source-pollution'",
        )
    return _DoctorCheck("Source pollution", "PASS", "source directories clean")


def _check_docker_environment() -> _DoctorCheck:
    from deploy_utils import ensure_docker_environment

    try:
        ensure_docker_environment()
        return _DoctorCheck("Docker environment", "PASS", "docker and docker compose are reachable")
    except SystemExit as exc:
        return _DoctorCheck("Docker environment", "WARN", f"not available: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _DoctorCheck("Docker environment", "WARN", str(exc))


def _check_deployment_config(env_file: str | Path | None) -> _DoctorCheck:
    from deploy_utils import load_config

    try:
        config = load_config(env_file=env_file, require_env_file=False)
        return _DoctorCheck("Deployment config", "PASS", f"loaded {relative(config.env_file)}")
    except SystemExit as exc:
        return _DoctorCheck("Deployment config", "WARN", f"not loadable: {exc}")
    except Exception as exc:  # noqa: BLE001
        return _DoctorCheck("Deployment config", "WARN", str(exc))


def _check_build_contexts() -> _DoctorCheck:
    """Check that Docker build contexts referenced by the generated compose exist."""
    from . import paths

    if not paths.GENERATED_COMPOSE_FILE.is_file():
        return _DoctorCheck("Build contexts", "SKIP", "generated compose not available")

    compose = paths.GENERATED_COMPOSE_FILE.read_text(encoding="utf-8")
    missing_contexts: list[str] = []
    for line in compose.splitlines():
        stripped = line.strip()
        if stripped.startswith("context:"):
            context = stripped.split(":", 1)[1].strip().strip('"').strip("'")
            if context.startswith("/") and not Path(context).exists():
                missing_contexts.append(context)
    if missing_contexts:
        return _DoctorCheck(
            "Build contexts",
            "WARN",
            "missing contexts: " + ", ".join(missing_contexts),
        )
    return _DoctorCheck("Build contexts", "PASS", "all referenced contexts exist")


def _run_doctor(env_file: str | Path | None = None) -> None:
    """Check that the current machine can build/test/deploy the project.

    In CI environments (CI=true or GITHUB_ACTIONS=true), checks that are only
    relevant for local deployment (Docker, deployment credentials, build contexts)
    are reported as WARN/SKIP instead of failing, so that gates can run on
    runners that only need the toolchain.

    Required checks (hard failures in all environments):
      - Python version, PyYAML, runtime files generation, project layout,
        source-pollution guard.
    Optional checks (deployment only):
      - Docker environment, deployment config load, Docker build contexts.
    """
    checks: list[_DoctorCheck] = []
    in_ci = _is_ci()

    print("[DOCTOR] Checking lifecycle prerequisites...")
    if in_ci:
        print("[DOCTOR] CI environment detected; deployment-only checks will be non-fatal")

    # Required checks
    _record(checks, _check_python_version())
    _record(checks, _check_pyyaml())
    _record(checks, _check_runtime_files(env_file))
    _record(checks, _check_project_layout())
    _record(checks, _check_source_pollution())

    # Optional checks (deployment only)
    _record(checks, _check_docker_environment())
    _record(checks, _check_deployment_config(env_file))
    _record(checks, _check_build_contexts())

    # Summary
    counts = {"PASS": 0, "WARN": 0, "FAIL": 0, "SKIP": 0}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1

    print()
    print(
        f"[DOCTOR] Summary: {counts['PASS']} passed, {counts['WARN']} warnings, "
        f"{counts['FAIL']} failed, {counts['SKIP']} skipped"
    )

    required_failures = [c for c in checks if c.required and c.status == "FAIL"]
    if required_failures:
        print("[DOCTOR] Required checks failed:")
        for check in required_failures:
            print(f"  - {check.name}: {check.message}")
        raise SystemExit(1)

    if counts["FAIL"] == 0:
        print("[DOCTOR] All required checks passed. The project is ready to build/test.")
    else:
        print("[DOCTOR] All required checks passed; optional checks reported issues (see above).")


def _clean_docker(paths) -> None:
    """Clean Docker containers, volumes, and networks for the project."""
    import subprocess

    print("[CLEAN] Stopping and removing Docker containers...")

    # First, try using docker compose if compose file exists
    compose_file = paths.COMPOSE_DIR / "docker-compose.generated.yml"
    if compose_file.exists():
        try:
            subprocess.run(
                ["docker", "compose", "-f", str(compose_file), "down", "-v", "--remove-orphans"],
                cwd=str(paths.PROJECT_ROOT),
                capture_output=True,
                check=False,
            )
            print("[CLEAN] Docker containers removed via compose")
        except Exception as e:
            print(f"[WARNING] Failed to clean Docker via compose: {e}")

    # Also remove any containers with project name prefix
    try:
        result = subprocess.run(
            ["docker", "ps", "-a", "-q", "--filter", "name=sit-"],
            capture_output=True,
            text=True,
            check=False,
        )
        container_ids = result.stdout.strip().split('\n')
        container_ids = [cid for cid in container_ids if cid]  # Filter empty strings

        if container_ids:
            subprocess.run(
                ["docker", "rm", "-f"] + container_ids,
                capture_output=True,
                check=False,
            )
            print(f"[CLEAN] Removed {len(container_ids)} Docker containers")
    except Exception as e:
        print(f"[WARNING] Failed to remove Docker containers: {e}")

    # Remove project-scoped Docker volumes (only dangling volumes from this project)
    try:
        result = subprocess.run(
            ["docker", "volume", "ls", "-q", "--filter", "label=com.docker.compose.project"],
            capture_output=True,
            text=True,
            check=False,
        )
        # Only prune if there are compose-managed volumes to avoid affecting other projects
        # docker compose down -v already handles project volumes; skip global prune
        print("[CLEAN] Docker project volumes cleaned via compose down")
    except Exception as e:
        print(f"[WARNING] Failed to list Docker volumes: {e}")

    # Remove project-scoped Docker networks (dangling only)
    try:
        subprocess.run(
            ["docker", "network", "prune", "-f", "--filter", "label=com.docker.compose.project"],
            capture_output=True,
            check=False,
        )
        print("[CLEAN] Docker project networks pruned")
    except Exception as e:
        print(f"[WARNING] Failed to prune Docker networks: {e}")


def _clean(target: str, *, yes: bool) -> None:
    from . import paths
    import subprocess

    destructive = target in {"runtime", "all"}
    if destructive and not yes:
        raise SystemExit("This operation deletes runtime state. Re-run with --yes.")

    # Clean Docker containers and volumes for runtime/all targets
    if target in {"runtime", "all"}:
        _clean_docker(paths)

    targets = []
    if target in {"runtime", "all"}:
        targets.append(paths.RUNTIME_DIR)
    if target in {"work", "all"}:
        targets.append(paths.WORK_DIR)
    if target in {"dist", "all"}:
        targets.append(paths.DIST_DIR)
    if target in {"logs", "all"}:
        targets.append(paths.LOGS_DIR)
    if target in {"cache", "all"}:
        targets.append(paths.CACHE_DIR)
    if target == "source-pollution":
        from .source_guard import clean_source_pollution
        clean_source_pollution(paths.PROJECT_ROOT)
        return

    for path in targets:
        if path.exists():
            shutil.rmtree(path)
            print(f"[CLEAN] removed {relative(path)}")
        else:
            print(f"[CLEAN] absent {relative(path)}")


def _move_global_options(argv: list[str]) -> list[str]:
    """Allow --env-file before or after subcommands for legacy compatibility."""
    normalized = list(argv)
    extracted: list[str] = []
    index = 0
    while index < len(normalized):
        arg = normalized[index]
        if arg == "--env-file":
            if index + 1 >= len(normalized):
                raise SystemExit("--env-file requires a value")
            extracted.extend([arg, normalized[index + 1]])
            del normalized[index : index + 2]
            continue
        if arg.startswith("--env-file="):
            extracted.append(arg)
            del normalized[index]
            continue
        index += 1
    return [*extracted, *normalized]


def _run_progress_group(
    stage_id: str,
    subtask_ids: list[str],
    operation,
) -> None:
    progress_stage(stage_id, "running")
    for identifier in subtask_ids:
        progress_subtask(stage_id, identifier, "running")
    try:
        operation()
    except BaseException as exc:
        for identifier in subtask_ids:
            progress_subtask(
                stage_id, identifier, "failed", detail=str(exc)
            )
        progress_stage(stage_id, "failed", detail=str(exc))
        raise
    else:
        for identifier in subtask_ids:
            progress_subtask(stage_id, identifier, "succeeded")
        progress_stage(stage_id, "succeeded")


def _run_simple_pipeline(operation) -> None:
    progress_stage("preflight", "succeeded")
    with running_stage("execute"):
        operation()
    with running_stage("verify"):
        pass


def _cmd_dev(
    ctx: RuntimeContext,
    *,
    rebuild: bool = False,
    rebuild_services: list[str] | None = None,
    force_build: bool = False,
    no_ai: bool = False,
    assume_yes: bool = False,
    dry_run: bool = False,
) -> None:
    """Local development full cycle."""
    from . import paths

    include_ai = ctx.include_ai and not no_ai
    services = normalize_services(ctx.enabled_services, include_ai=include_ai)
    selected: list[str] = []
    if rebuild:
        if not rebuild_services:
            raise SystemExit(
                "Forced LOCAL rebuild requires --services <service...> or --services all."
            )
        if "all" in rebuild_services:
            if len(rebuild_services) != 1:
                raise SystemExit("Service group 'all' cannot be combined with other services.")
            selected = [*MIDDLEWARE_REBUILD_SERVICES, *services]
        else:
            selected = list(dict.fromkeys(rebuild_services))
        unavailable = [
            service
            for service in selected
            if service not in MIDDLEWARE_REBUILD_SERVICES and service not in services
        ]
        if unavailable:
            raise SystemExit(
                "Services are not enabled for the LOCAL profile: " + ", ".join(unavailable)
            )
        if "im-mysql" in selected and not assume_yes and not dry_run:
            raise SystemExit(
                "Rebuilding im-mysql resets all business databases. "
                "Re-run with global --yes after explicit confirmation."
            )
    elif rebuild_services:
        raise SystemExit("--services is only valid together with --rebuild.")

    if dry_run:
        print("[DRY-RUN] Would run local development cycle:")
        print(f"  Profile: {ctx.profile}")
        print(f"  Services: {services}")
        print(f"  Docker build: {ctx.docker_build or rebuild or force_build}")
        print(f"  Include AI: {include_ai}")
        print(f"  Auto DB init: {ctx.auto_init_db}")
        print(f"  Auto migrate: {ctx.auto_migrate}")
        print(f"  Rebuild services: {selected if rebuild else []}")
        print(f"  Database reset from SQL: {'im-mysql' in selected}")
        return

    if rebuild:
        print("[REBUILD] Phase 1/6: preflight")
        database_dependents = (
            ready_rebuild_services(ctx.config, services)
            if "im-mysql" in selected
            else []
        )
        validate_rebuild_dependencies(ctx.config, selected)
        progress_stage("preflight", "succeeded")
        print("[REBUILD] Phase 2/6: cleanup selected services")
        _run_progress_group(
            "cleanup",
            selected,
            lambda: cleanup_forced_local_rebuild(ctx.config, selected),
        )

        middleware_targets = [
            service for service in selected if service in MIDDLEWARE_REBUILD_SERVICES
        ]
        if middleware_targets:
            print("[REBUILD] Phase 3/6: rebuild infrastructure")
            _run_progress_group(
                "infrastructure",
                middleware_targets,
                lambda: up_middleware(
                    ctx.config,
                    pull=ctx.docker_pull,
                    force_recreate=True,
                    timeout_seconds=ctx.health_timeout,
                    selected_services=middleware_targets,
                ),
            )
        else:
            print("[REBUILD] Phase 3/6: no infrastructure service selected")
            skip_stage("infrastructure", detail="未选择基础设施服务。")

        if "im-mysql" in selected:
            print("[REBUILD] Phase 4/6: reset database from SQL scripts")
            def reset_local_database() -> None:
                reset_database(
                    ctx.config,
                    assume_yes=True,
                    timeout_seconds=ctx.health_timeout,
                )
                check_database(ctx.config, timeout_seconds=ctx.health_timeout)

            _run_progress_group("database", ["reset"], reset_local_database)
        else:
            print("[REBUILD] Phase 4/6: database not selected; skipped")
            skip_stage("database", detail="未选择 MySQL。")

        application_targets = [
            service for service in selected if service in APPLICATION_REBUILD_SERVICES
        ]
        if application_targets:
            print("[REBUILD] Phase 5/6: build selected applications")
            _run_progress_group(
                "applications",
                application_targets,
                lambda: up_services(
                    ctx.config,
                    application_targets,
                    build=True,
                    pull=ctx.docker_pull,
                    force_recreate=True,
                    no_deps=True,
                    include_ai=include_ai,
                    skip_middleware=True,
                    skip_db=True,
                    skip_migrations=True,
                    no_wait=not ctx.wait_for_ready,
                    timeout_seconds=ctx.health_timeout,
                ),
            )
        else:
            print("[REBUILD] Phase 5/6: no application service selected")
            skip_stage("applications", detail="未选择应用服务。")

        print("[REBUILD] Phase 6/6: final health verification")
        health_targets = list(dict.fromkeys([*selected, *database_dependents]))
        _run_progress_group(
            "health",
            selected,
            lambda: verify_rebuild_services(ctx.config, health_targets),
        )
        print("[REBUILD] Complete: " + ", ".join(selected))
        return

    progress_stage("preflight", "succeeded")

    # Step 1: Optionally build application images before mutating the running stack.
    should_build = ctx.docker_build or rebuild or force_build
    if should_build:
        print("[DEV] Building application images...")
        _run_progress_group(
            "compile",
            services,
            lambda: build_docker_images(
                ctx.config, services, package_images=False
            ),
        )
    else:
        skip_stage("compile", detail="复用已有应用镜像。")

    # Step 2: Start middleware.
    print("[DEV] Starting middleware...")
    with running_stage("middleware"):
        up_middleware(
            ctx.config,
            pull=ctx.docker_pull,
            force_recreate=rebuild,
            timeout_seconds=ctx.health_timeout,
        )

    # Step 3: Initialize and migrate database.
    if ctx.auto_init_db:
        print("[DEV] Ensuring database...")
        with running_stage("database"):
            ensure_database(
                ctx.config,
                migrate=ctx.auto_migrate,
                timeout_seconds=ctx.health_timeout,
            )
    else:
        skip_stage("database", detail="当前 profile 未启用自动数据库初始化。")

    # Step 4: Start application services without rebuilding a second time.
    print("[DEV] Starting application services...")
    _run_progress_group(
        "applications",
        services,
        lambda: up_services(
            ctx.config,
            services,
            build=False,
            pull=ctx.docker_pull,
            force_recreate=rebuild,
            no_deps=False,
            include_ai=include_ai,
            skip_middleware=True,
            skip_db=True,
            skip_migrations=True,
            no_wait=not ctx.wait_for_ready,
            timeout_seconds=ctx.health_timeout,
            load_manifest_images=not should_build,
        ),
    )
    _run_progress_group("health", services, lambda: verify_rebuild_services(ctx.config, services))

    # Step 4: Print URLs
    print("\n[DEV] Deployment complete!")
    print(f"  API:     {ctx.api_base}")
    print(f"  WS:      {ctx.ws_base}")
    print(f"  Web:     {ctx.web_base}")
    print(f"  Admin:   {ctx.admin_base}")
    print(f"  Profile: {ctx.profile}")


def _cmd_sit(ctx: RuntimeContext, *, rebuild: bool = False, no_ai: bool = False, dry_run: bool = False) -> None:
    """SIT environment deployment and acceptance."""
    import subprocess

    include_ai = ctx.include_ai and not no_ai
    services = normalize_services(ctx.enabled_services, include_ai=include_ai)

    if dry_run:
        print("[DRY-RUN] Would run SIT deployment:")
        print(f"  Profile: {ctx.profile}")
        print(f"  Services: {services}")
        print(f"  Docker build: True")
        print(f"  Include AI: {include_ai}")
        return

    progress_stage("preflight", "succeeded")

    # Step 1: Build release Docker images
    print("[SIT] Building release Docker images...")
    build_options = BuildOptions(
        profile="release",
        environment=ctx.profile,
        clean=rebuild,
        skip_rust=False,
        skip_web=False,
        skip_desktop=True,
        skip_spring_ai=not include_ai,
        docker=True,
        package_images=False,
        parallel=ctx.parallel_build,
    )
    _run_progress_group(
        "compile",
        services,
        lambda: build_all(ctx.config, build_options, progress_parent="compile"),
    )

    # Step 2: Start middleware
    print("[SIT] Starting middleware...")
    with running_stage("middleware"):
        up_middleware(
            ctx.config,
            pull=True,
            force_recreate=rebuild,
            timeout_seconds=ctx.health_timeout,
        )

    # Step 3: Initialize and migrate database
    print("[SIT] Ensuring database...")
    with running_stage("database"):
        ensure_database(
            ctx.config,
            migrate=True,
            timeout_seconds=ctx.health_timeout,
        )

    # Step 4: Start all application services
    print("[SIT] Starting application services...")
    _run_progress_group(
        "applications",
        services,
        lambda: up_services(
            ctx.config,
            services,
            build=False,
            pull=True,
            force_recreate=rebuild,
            include_ai=include_ai,
            skip_middleware=True,
            skip_db=True,
            skip_migrations=True,
            timeout_seconds=ctx.health_timeout,
            load_manifest_images=False,
        ),
    )

    # Step 5: Run tests
    print("[SIT] Running SIT tests...")
    test_cmd = [sys.executable, str(PROJECT_ROOT / "tests" / "test.py"), "sit"]
    progress_stage("health", "running")
    for service in services:
        progress_subtask("health", service, "running")
    result = subprocess.run(test_cmd, cwd=str(PROJECT_ROOT))

    if result.returncode == 0:
        for service in services:
            progress_subtask("health", service, "succeeded")
        progress_stage("health", "succeeded")
        print("\n[SIT] PASS - All tests passed")
    else:
        for service in services:
            progress_subtask("health", service, "failed")
        progress_stage("health", "failed", detail="SIT 门禁失败。")
        print("\n[SIT] FAIL - Some tests failed")
        raise SystemExit(1)


def _cmd_test(level: str, ctx: RuntimeContext) -> None:
    """Run tests at specified level."""
    import subprocess

    test_script = PROJECT_ROOT / "tests" / "test.py"

    if level == "fast":
        # Rust fmt/check/test + Flutter analyze/test + manifest
        steps = [
            ("Rust", [sys.executable, str(test_script), "rust"]),
            ("Flutter", [sys.executable, str(test_script), "flutter"]),
            ("Manifest", [sys.executable, str(test_script), "manifest"]),
        ]
    elif level == "full":
        # fast + integration + coverage
        steps = [
            ("PR Fast", [sys.executable, str(test_script), "pr-fast"]),
            ("Coverage", [sys.executable, str(test_script), "coverage"]),
        ]
    elif level == "sit":
        # Deploy SIT stack + run SIT tests
        steps = [
            ("SIT Gate", [sys.executable, str(test_script), "sit"]),
        ]
    elif level == "release":
        # Full + SIT + GO/NO-GO report
        steps = [
            ("Main Full", [sys.executable, str(test_script), "main-full"]),
            ("Gray Release", [
                sys.executable, str(test_script), "gray-release",
                "--api-base", ctx.api_base,
                "--db-url", ctx.db_url,
            ]),
        ]
    else:
        raise SystemExit(f"Unknown test level: {level}")

    progress_stage("preflight", "succeeded")
    progress_stage("gates", "running")
    print(f"[TEST] Running {level} tests...")
    for name, cmd in steps:
        gate_id = name.lower().replace(" ", "-")
        progress_subtask("gates", gate_id, "running")
        print(f"\n[TEST] Step: {name}")
        result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
        if result.returncode != 0:
            progress_subtask("gates", gate_id, "failed", detail=f"退出码 {result.returncode}")
            progress_stage("gates", "failed", detail=f"{name} 失败。")
            print(f"\n[TEST] FAIL - {name} failed")
            raise SystemExit(1)
        progress_subtask("gates", gate_id, "succeeded")

    progress_stage("gates", "succeeded")
    with running_stage("report"):
        pass
    print(f"\n[TEST] PASS - All {level} tests passed")


def _cmd_console(args) -> None:
    """Manage the loopback-only web deployment console."""
    compose_file = PROJECT_ROOT / "deploy" / "console" / "docker-compose.yml"
    if not compose_file.is_file():
        raise SystemExit(f"Deployment console compose file is missing: {compose_file}")
    docker = shutil.which("docker")
    if not docker:
        raise SystemExit("Docker CLI is required to manage the deployment console.")

    state_dir = PROJECT_ROOT / "build" / "runtime" / "deploy-console"
    log_dir = PROJECT_ROOT / "build" / "logs" / "deploy-console"
    report_dir = PROJECT_ROOT / "build" / "reports" / "deploy-console"
    state_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    report_dir.mkdir(parents=True, exist_ok=True)
    access_token = _console_token(state_dir / "console.token")
    runner_token = _console_token(state_dir / "runner.token")
    compose_env = dict(os.environ)
    compose_env["DEPLOY_CONSOLE_TOKEN"] = access_token
    compose_env["DEPLOY_RUNNER_TOKEN"] = runner_token
    compose_env["DEPLOY_CONSOLE_RUNTIME_USER"] = (
        f"{os.getuid()}:{os.getgid()}" if os.name != "nt" and hasattr(os, "getuid") else "deploy-console"
    )
    base = [
        docker,
        "compose",
        "--project-name",
        "im-deploy-console",
        "-f",
        str(compose_file),
    ]
    command = args.console_command or "status"
    if command == "up":
        _ensure_console_python_dependencies()
        suffix = ["up", "-d"]
        if args.build:
            suffix.append("--build")
    elif command == "down":
        suffix = ["down", "--remove-orphans"]
    elif command == "status":
        suffix = ["ps"]
    elif command == "build":
        suffix = ["build"]
    elif command == "logs":
        tail = max(1, min(args.tail, 5000))
        suffix = ["logs", "--tail", str(tail)]
        if args.follow:
            suffix.append("--follow")
    else:  # pragma: no cover - argparse constrains the command
        raise SystemExit(f"Unknown deployment console command: {command}")

    if command == "down":
        _stop_console_runner(state_dir)
    result = subprocess.run([*base, *suffix], cwd=str(PROJECT_ROOT), env=compose_env)
    if result.returncode != 0:
        raise SystemExit(result.returncode)
    if command == "up":
        port = os.getenv("DEPLOY_CONSOLE_PORT", "8099")
        _start_console_runner(
            state_dir,
            log_dir,
            port,
            restart=bool(args.build),
        )
        print(f"[CONSOLE] Ready at http://127.0.0.1:{port}/#token={access_token}")
        print(f"[CONSOLE] Token file: {relative(state_dir / 'console.token')}")
    elif command == "status":
        pid = _console_runner_pid(state_dir)
        state = f"online (PID {pid})" if pid else "offline"
        print(f"[CONSOLE] Host runner: {state}")


def _console_token(path: Path) -> str:
    """Load or atomically create a long local console token."""
    if path.is_file():
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    token = secrets.token_urlsafe(48)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(token + "\n", encoding="utf-8")
    temporary.replace(path)
    return token


def _ensure_console_python_dependencies() -> None:
    checks = [
        [sys.executable, "-c", "import yaml"],
        [sys.executable, "-c", "import cryptography"],
    ]
    missing = any(
        subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        != 0
        for command in checks
    )
    if not missing:
        return
    requirements = PROJECT_ROOT / "scripts" / "requirements.txt"
    print("[CONSOLE] Installing missing Python deployment dependencies...")
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", str(requirements)],
        cwd=str(PROJECT_ROOT),
        check=True,
    )


def _console_runner_pid(state_dir: Path) -> int | None:
    pid_file = state_dir / "runner.pid"
    try:
        pid = int(pid_file.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    if pid <= 0:
        return None
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return pid if f'"{pid}"' in result.stdout else None
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return None
    return pid


def _start_console_runner(
    state_dir: Path, log_dir: Path, port: str, *, restart: bool = False
) -> None:
    if restart and _console_runner_pid(state_dir):
        print("[CONSOLE] Restarting host runner for the rebuilt console...")
        _stop_console_runner(state_dir)
    if _console_runner_pid(state_dir):
        return
    runner_script = PROJECT_ROOT / "scripts" / "deploy_console_runner.py"
    if not runner_script.is_file():
        raise SystemExit(f"Host runner is missing: {runner_script}")
    (state_dir / "runner.stop").unlink(missing_ok=True)
    runner_log = log_dir / "runner.log"
    with runner_log.open("ab", buffering=0) as output:
        process = subprocess.Popen(
            [
                sys.executable,
                "-u",
                str(runner_script),
                "--url",
                f"http://127.0.0.1:{port}",
                "--token-file",
                str(state_dir / "runner.token"),
            ],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"},
            creationflags=(
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            ),
        )
    (state_dir / "runner.pid").write_text(str(process.pid) + "\n", encoding="ascii")


def _stop_console_runner(state_dir: Path) -> None:
    pid = _console_runner_pid(state_dir)
    if pid is None:
        (state_dir / "runner.pid").unlink(missing_ok=True)
        return
    stop_file = state_dir / "runner.stop"
    stop_file.write_text("stop\n", encoding="ascii")
    for _ in range(30):
        if _console_runner_pid(state_dir) is None:
            break
        time.sleep(0.5)
    else:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    (state_dir / "runner.pid").unlink(missing_ok=True)
    stop_file.unlink(missing_ok=True)


def _dispatch_advanced(args, profile) -> None:
    """Dispatch advanced commands."""
    env_file = args.env_file

    if args.advanced_command == "doctor":
        _run_doctor(env_file)
        return

    if args.advanced_command == "clean":
        _clean(args.target, yes=args.yes)
        return

    if args.advanced_command == "build":
        runtime = ensure_runtime(env_file)
        options = BuildOptions(
            profile=profile.build_profile,
            environment=profile.profile,
            clean=args.clean,
            skip_rust=args.docker_only,
            skip_web=args.docker_only,
            skip_desktop=args.docker_only or args.skip_desktop,
            skip_spring_ai=not profile.include_ai,
            docker=profile.docker_build,
            package_images=args.package_images,
            parallel=profile.parallel_build,
        )

        if args.dry_run:
            print("[DRY-RUN] Would build with options:")
            print(f"  Profile: {options.profile}")
            print(f"  Docker: {options.docker}")
            print(f"  Docker only: {args.docker_only}")
            print(f"  Package images: {options.package_images}")
            print(f"  Include AI: {profile.include_ai}")
            return

        build_all(runtime.config, options)
        return

    if args.advanced_command == "db":
        runtime = ensure_runtime(env_file)
        config = runtime.config
        if args.db_command in {None, "check"}:
            check_database(config, timeout_seconds=profile.health_timeout)
        elif args.db_command == "reset":
            _require_yes(args, "Database reset will delete all data. Re-run with --yes to confirm.")
            reset_database(config, assume_yes=args.yes, timeout_seconds=profile.health_timeout)
        elif args.db_command == "migrate":
            create_backup(config, profile=profile.profile, reason="pre-migration")
            migrate_database(config, timeout_seconds=profile.health_timeout)
        return

    if args.advanced_command == "restart":
        runtime = ensure_runtime(env_file)
        config = runtime.config
        services = normalize_services(args.services if args.services else profile.default_services, include_ai=profile.include_ai)
        restart_app_services(config, services, no_wait=False, timeout_seconds=profile.health_timeout)
        return

    print("Unknown advanced command. Use 'python scripts/imctl.py advanced --help'")
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    effective_argv = _move_global_options(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(effective_argv)

    if args.command is None:
        parser.print_help()
        raise SystemExit(1)

    if args.command == "console":
        _cmd_console(args)
        return

    if args.command == "package":
        package_profile = load_profile(args.profile)
        activate_profile_environment(package_profile)
        if args.package_target == "android":
            package_android(test_signing=args.test_signing, install_test=args.install_test)
        else:
            package_desktop(
                environment=package_profile.profile,
                test_signing=args.test_signing,
                install_dependencies=not args.no_install,
                install_test=args.install_test,
            )
        return

    if args.command == "diagnose":
        _run_simple_pipeline(diagnose)
        return

    # Load profile
    profile = load_profile(args.profile)
    activate_profile_environment(profile)

    # Override profile settings with CLI flags
    if args.verbose:
        profile.verbose = True

    env_file = args.env_file

    # ========== Scene-driven commands (new) ==========

    if args.command == "dev":
        ctx = create_context(args.profile, env_file, verbose=args.verbose)
        _cmd_dev(
            ctx,
            rebuild=args.rebuild,
            rebuild_services=args.services,
            force_build=args.build,
            no_ai=args.no_ai,
            assume_yes=args.yes,
            dry_run=args.dry_run,
        )
        return

    if args.command == "sit":
        ctx = create_context(args.profile, env_file, verbose=args.verbose)
        _cmd_sit(ctx, rebuild=args.rebuild, no_ai=args.no_ai, dry_run=args.dry_run)
        return

    if args.command == "test":
        if args.test_level is None:
            # Default to fast
            args.test_level = "fast"
        ctx = create_context(args.profile, env_file, verbose=args.verbose)
        _cmd_test(args.test_level, ctx)
        return

    if args.command == "down":
        runtime = ensure_runtime(env_file)
        _run_simple_pipeline(lambda: down_services(runtime.config, None))
        return

    if args.command == "status":
        runtime = ensure_runtime(env_file)
        _run_simple_pipeline(lambda: status_services(runtime.config, None))
        return

    if args.command == "logs":
        runtime = ensure_runtime(env_file)
        service = normalize_services([args.service], include_ai=True)[0]
        _run_simple_pipeline(
            lambda: service_logs(
                runtime.config, service, tail=args.tail, follow=args.follow
            )
        )
        return

    if args.command == "backup":
        runtime = ensure_runtime(env_file)
        progress_stage("preflight", "succeeded")
        if args.backup_command == "create":
            with running_stage("data"):
                create_backup(
                    runtime.config,
                    profile=args.profile,
                    test_key=args.test_key,
                    reason=args.reason,
                )
            with running_stage("verify"):
                pass
        elif args.backup_command == "verify":
            with running_stage("data"):
                pass
            with running_stage("verify"):
                verify_backup(args.backup_id, test_key=args.test_key)
        else:
            _require_yes(
                args,
                "Backup restore will overwrite application databases. Re-run with --yes.",
            )
            if args.no_safety_backup:
                skip_stage("safety", detail="用户明确禁用安全备份。")
            else:
                with running_stage("safety"):
                    pass
            with running_stage("data"):
                restore_backup(
                    runtime.config,
                    args.backup_id,
                    profile=args.profile,
                    test_key=args.test_key,
                    safety_backup=not args.no_safety_backup,
                )
            with running_stage("verify"):
                check_database(runtime.config, timeout_seconds=profile.health_timeout)
        return

    if args.command == "release":
        if args.release_command == "prepare":
            with running_stage("preflight"):
                prepare_release(profile=args.profile)
            with running_stage("manifest"):
                pass
            with running_stage("activate"):
                pass
            skip_stage("health", detail="准备发布不改变运行服务。")
        elif args.release_command == "history":
            with running_stage("preflight"):
                history = release_history()
            skip_stage("manifest", detail="历史查询无需生成清单。")
            with running_stage("activate"):
                for item in history:
                    print(
                        f"{item.get('id')}\t{item.get('status')}\t"
                        f"{item.get('commit')}\t{item.get('createdAt')}"
                    )
            skip_stage("health", detail="历史查询不改变运行服务。")
        else:
            runtime = ensure_runtime(env_file)
            _require_yes(args, "Production release mutation requires --yes.")
            progress_stage("preflight", "succeeded")
            with running_stage("manifest"):
                pass
            if args.release_command == "deploy":
                with running_stage("activate"):
                    deploy_release(
                        runtime.config,
                        args.release_id,
                        timeout_seconds=profile.health_timeout,
                    )
            else:
                with running_stage("activate"):
                    rollback_release(
                        runtime.config,
                        args.release_id,
                        timeout_seconds=profile.health_timeout,
                    )
            with running_stage("health"):
                pass
        return

    if args.command == "remote":
        progress_stage("preflight", "running")
        if args.remote_command == "check":
            remote_check()
            progress_stage("preflight", "succeeded")
            skip_stage("transfer", detail="远程检查无需传输。")
            skip_stage("activate", detail="远程检查不执行变更。")
            skip_stage("health", detail="远程检查已完成。")
        elif args.remote_command == "status":
            progress_stage("preflight", "succeeded")
            skip_stage("transfer", detail="远程状态无需传输。")
            progress_stage("activate", "running")
            remote_status()
            progress_stage("activate", "succeeded")
            skip_stage("health", detail="状态查询已完成。")
        elif args.remote_command == "logs":
            progress_stage("preflight", "succeeded")
            skip_stage("transfer", detail="远程日志无需传输。")
            progress_stage("activate", "running")
            remote_logs(args.service, tail=args.tail, follow=args.follow)
            progress_stage("activate", "succeeded")
            skip_stage("health", detail="日志查询已完成。")
        else:
            _require_yes(args, "Remote production mutation requires --yes.")
            progress_stage("preflight", "succeeded")
            progress_stage("transfer", "running")
            if args.remote_command == "deploy":
                remote_deploy(args.release_id)
            else:
                remote_rollback(args.release_id)
            progress_stage("transfer", "succeeded")
            with running_stage("activate"):
                pass
            with running_stage("health"):
                remote_status()
        return

    # ========== Advanced commands ==========

    if args.command == "advanced":
        _dispatch_advanced(args, profile)
        return

    # ========== Legacy commands (backward compatibility) ==========

    if args.command == "doctor":
        _run_simple_pipeline(lambda: _run_doctor(env_file))
        return

    if args.command == "clean":
        _run_simple_pipeline(lambda: _clean(args.target, yes=args.yes))
        return

    if args.command == "build":
        runtime = ensure_runtime(env_file)
        options = BuildOptions(
            profile=profile.build_profile,
            environment=profile.profile,
            clean=args.clean,
            skip_rust=args.docker_only,
            skip_web=args.docker_only,
            skip_desktop=args.docker_only or args.skip_desktop,
            skip_spring_ai=not profile.include_ai,
            docker=profile.docker_build,
            package_images=args.package_images,
            parallel=profile.parallel_build,
        )

        if args.dry_run:
            print("[DRY-RUN] Would build with options:")
            print(f"  Profile: {options.profile}")
            print(f"  Docker: {options.docker}")
            print(f"  Docker only: {args.docker_only}")
            print(f"  Package images: {options.package_images}")
            print(f"  Include AI: {profile.include_ai}")
            return

        build_all(runtime.config, options)
        return

    runtime = ensure_runtime(env_file)
    config = runtime.config

    if args.command == "up":
        services = normalize_services(profile.default_services, include_ai=profile.include_ai)

        if args.dry_run:
            print("[DRY-RUN] Would deploy with profile:", profile.profile)
            print(f"  Mode: {'all' if args.all else 'server' if args.server else 'normal'}")
            print(f"  Services: {services}")
            print(f"  Docker build: {profile.docker_build and not args.no_build}")
            print(f"  Include AI: {profile.include_ai}")
            print(f"  Middleware: {'skip' if args.server else 'force recreate' if args.all else 'ensure ready'}")
            print(f"  Auto DB init: {False if args.server else profile.auto_init_db}")
            print(f"  Auto migrate: {False if args.server else profile.auto_migrate}")
            print(f"  Health timeout: {profile.health_timeout}s")
            return

        progress_stage("preflight", "succeeded")
        skip_stage("compile", detail="PROD 使用门禁通过的不可变镜像。")

        # Step 1: Start middleware
        if not args.server:
            with running_stage("middleware"):
                up_middleware(
                    config,
                    pull=profile.docker_pull,
                    force_recreate=args.all,
                    timeout_seconds=profile.health_timeout,
                )
        else:
            skip_stage("middleware", detail="server 模式不处理基础设施。")

        # Step 2: Initialize and migrate database
        if not args.server and profile.auto_init_db:
            with running_stage("database"):
                ensure_database(
                    config,
                    migrate=profile.auto_migrate,
                    timeout_seconds=profile.health_timeout,
                )
        else:
            skip_stage("database", detail="当前模式不处理数据库。")

        # Step 3: Start application services
        _run_progress_group(
            "applications",
            services,
            lambda: up_services(
                config,
                services,
                build=profile.docker_build and not args.no_build,
                pull=profile.docker_pull,
                force_recreate=args.all,
                no_deps=args.server,
                include_ai=profile.include_ai,
                skip_middleware=True,
                skip_db=True,
                skip_migrations=True,
                no_wait=not profile.wait_for_ready,
                timeout_seconds=profile.health_timeout,
            ),
        )
        _run_progress_group(
            "health", services, lambda: verify_rebuild_services(config, services)
        )

        print(f"[UP] Deployment complete with profile: {profile.profile}")
        return

    if args.command == "restart":
        services = normalize_services(args.services if args.services else profile.default_services, include_ai=profile.include_ai)
        _run_simple_pipeline(
            lambda: restart_app_services(
                config,
                services,
                no_wait=False,
                timeout_seconds=profile.health_timeout,
            )
        )
        return

    if args.command == "db":
        progress_stage("preflight", "succeeded")
        if args.db_command in {None, "check"}:
            with running_stage("health"):
                check_database(config, timeout_seconds=profile.health_timeout)
        elif args.db_command == "reset":
            _require_yes(args, "Database reset will delete all data. Re-run with --yes to confirm.")
            with running_stage("database"):
                reset_database(config, assume_yes=args.yes, timeout_seconds=profile.health_timeout)
            with running_stage("health"):
                check_database(config, timeout_seconds=profile.health_timeout)
        elif args.db_command == "migrate":
            with running_stage("backup"):
                create_backup(config, profile=profile.profile, reason="pre-migration")
            with running_stage("database"):
                migrate_database(config, timeout_seconds=profile.health_timeout)
            with running_stage("health"):
                check_database(config, timeout_seconds=profile.health_timeout)
        return

    parser.print_help()
    raise SystemExit(1)
