#!/usr/bin/env python3
"""Layered PR/Main/Gray release gates."""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import quote

TESTS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TESTS_DIR / "common"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from gate_common import ROOT, REPORT_DIR, run_step, skip_step, write_gate_reports
from workspace import ensure_work_workspace, setup_isolated_env
from deploy_system.flutter_codegen import generate_flutter_core_code


PYTHON = sys.executable
TESTS_GATES = TESTS_DIR / "gates"
TESTS_SIT = TESTS_DIR / "sit"
TESTS_COVERAGE = TESTS_DIR / "coverage"

# All commands run in build/work isolated copies, never in source directories.
RUST_WORK_DIR = ROOT / "build" / "work" / "rust"
FLUTTER_WORK_DIR = ROOT / "build" / "work" / "flutter"

RUST_PACKAGES = [
    ("api-server", "apps/api-server"),
    ("im-server", "apps/im-server"),
    ("im-common", "crates/im-common"),
    ("im-e2ee-core", "crates/im-e2ee-core"),
    ("im-e2ee-ffi", "crates/im-e2ee-ffi"),
    ("im-flutter-bridge", "crates/im-flutter-bridge"),
    ("im-e2ee-wasm", "crates/im-e2ee-wasm"),
]
FLUTTER_TARGETS = [
    ("core", "packages/core"),
    ("core_flutter", "packages/core_flutter"),
    ("shared_features", "packages/shared_features"),
    ("web", "apps/web"),
    ("mobile", "apps/mobile"),
    ("desktop", "apps/desktop"),
]

# Runtime compose for dependency services (MySQL, Redis, etc.)
RUNTIME_COMPOSE = ROOT / "build" / "runtime" / "compose" / "docker-compose.generated.yml"


def _ensure_runtime_compose() -> list:
    """Ensure the generated runtime compose exists, or return a skip result."""
    if RUNTIME_COMPOSE.is_file():
        return []
    if shutil.which("docker") is None:
        return [
            skip_step(
                "Runtime compose",
                "docker is not available; cannot generate runtime compose",
                critical=True,
            )
        ]
    # Use imctl entry point to generate runtime compose
    result = run_step(
        "Generate runtime compose",
        [
            PYTHON,
            str(ROOT / "scripts" / "imctl.py"),
            "advanced", "doctor",
        ],
        cwd=ROOT,
        timeout=120,
    )
    if result.status != "PASS":
        return [result]
    if not RUNTIME_COMPOSE.is_file():
        return [
            skip_step(
                "Runtime compose",
                f"runtime compose still missing after init: {RUNTIME_COMPOSE}",
                critical=True,
            )
        ]
    return [result]


def _compose_base(env: dict[str, str] | None = None) -> list[str]:
    """Build docker compose base command using generated runtime compose."""
    # Ensure runtime compose exists
    _ensure_runtime_compose()
    return [
        "docker", "compose",
        "-f", str(RUNTIME_COMPOSE),
    ]


def rust_fast(env: dict[str, str] | None = None) -> list:
    if env is None:
        env = setup_isolated_env()
    results = [
        run_step("Rust fmt", ["cargo", "fmt", "--check"], cwd=RUST_WORK_DIR, timeout=300, env=env),
        run_step("Rust check", ["cargo", "check", "--workspace"], cwd=RUST_WORK_DIR, timeout=900, env=env),
        run_step("Rust unit tests", ["cargo", "test", "--workspace"], cwd=RUST_WORK_DIR, timeout=1200, env=env),
    ]
    for package, rel in RUST_PACKAGES:
        package_path = RUST_WORK_DIR / rel
        if not package_path.exists():
            results.append(skip_step(f"Rust clippy {package}", f"missing package path {package_path}", critical=True))
            continue
        results.append(
            run_step(
                f"Rust clippy {package}",
                ["cargo", "clippy", "-p", package, "--all-targets", "--", "-D", "warnings"],
                cwd=RUST_WORK_DIR,
                timeout=900,
                env=env,
            )
        )
    return results


def flutter_fast(env: dict[str, str] | None = None) -> list:
    if env is None:
        env = setup_isolated_env()
    results = []

    # All Flutter targets depend on im_core, which requires generated code.
    generate_flutter_core_code(FLUTTER_WORK_DIR / "packages" / "core", env=env)

    for name, rel in FLUTTER_TARGETS:
        target = FLUTTER_WORK_DIR / rel
        if not target.exists():
            results.append(skip_step(f"Flutter {name}", f"missing target path {target}", critical=True))
            continue
        results.extend(
            [
                run_step(f"Flutter pub get {name}", ["flutter", "pub", "get"], cwd=target, timeout=600, env=env),
                run_step(f"Flutter analyze {name}", ["flutter", "analyze"], cwd=target, timeout=600, env=env),
                run_step(f"Flutter test {name}", ["flutter", "test"], cwd=target, timeout=1200, env=env),
            ]
        )
    return results


def manifest_fast() -> list:
    return [
        run_step(
            "Manifest completeness",
            [PYTHON, str(TESTS_GATES / "check_test_manifest.py")],
            cwd=ROOT,
            timeout=300,
        ),
        run_step(
            "Known failures policy",
            [PYTHON, str(TESTS_GATES / "check_known_failures.py")],
            cwd=ROOT,
            timeout=120,
        ),
    ]


def spring_ai_fast() -> list:
    return [
        run_step(
            "Spring AI tests",
            [PYTHON, str(TESTS_DIR / "test.py"), "spring-ai"],
            cwd=ROOT,
            timeout=1200,
        )
    ]


def deploy_console_fast() -> list:
    return [
        run_step(
            "Deploy console tests",
            [PYTHON, str(TESTS_DIR / "test.py"), "deploy-console"],
            cwd=ROOT,
            timeout=300,
        )
    ]


def _available_tcp_ports(count: int) -> list[str]:
    """Select distinct currently available loopback ports for an isolated gate."""
    sockets: list[socket.socket] = []
    try:
        for _ in range(count):
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.bind(("127.0.0.1", 0))
            sockets.append(server)
        return [str(server.getsockname()[1]) for server in sockets]
    finally:
        for server in sockets:
            server.close()


def main_full_dependency_env() -> dict[str, str]:
    # Get runtime context for auto-derived URLs
    ctx = _get_runtime_context()
    default_mysql_port, default_redis_port = _available_tcp_ports(2)
    mysql_port = os.environ.get("IM_MAIN_FULL_MYSQL_PORT", default_mysql_port)
    redis_port = os.environ.get("IM_MAIN_FULL_REDIS_PORT", default_redis_port)
    mysql_password = ctx.mysql_root_password
    redis_password = ctx.redis_password
    mysql_url = f"mysql://root:{mysql_password}@127.0.0.1:{mysql_port}/service_message_service_db"
    redis_url = f"redis://default:{redis_password}@127.0.0.1:{redis_port}/0"
    return {
        "APP_ENV": "test",
        "IM_ENV": "test",
        "IM_VERIFICATION_SMS_WEBHOOK_URL": "",
        "IM_VERIFICATION_EMAIL_WEBHOOK_URL": "",
        "COMPOSE_PROJECT_NAME": os.environ.get("IM_MAIN_FULL_COMPOSE_PROJECT", "im-main-full-gate"),
        "MYSQL_PORT": mysql_port,
        "REDIS_PORT": redis_port,
        "MYSQL_ROOT_PASSWORD": mysql_password,
        "REDIS_PASSWORD": redis_password,
        "DATABASE_URL": mysql_url,
        "MYSQL_URL": mysql_url,
        "REDIS_URL": redis_url,
        "IM_CACHE_REDIS_URL": redis_url,
        "IM_HOT_REDIS_URL": redis_url,
        "IM_PRIVATE_HOT_REDIS_URL": redis_url,
        "IM_PRIVATE_HOT_REDIS_URLS": redis_url,
        "IM_GROUP_HOT_REDIS_URL": redis_url,
        "IM_GROUP_HOT_REDIS_URLS": redis_url,
        "IM_PRIVATE_EVENT_REDIS_URL": redis_url,
        "IM_GROUP_EVENT_REDIS_URL": redis_url,
        "IM_ROUTE_REDIS_URL": redis_url,
    }


def gray_release_env(base_url: str, db_url: str) -> dict[str, str]:
    ctx = _get_runtime_context()
    (
        default_mysql_port,
        default_redis_port,
        default_group_hot_port,
        default_private_hot_port,
        default_api_port,
        default_im_server_port,
        default_spring_ai_port,
        default_frontend_port,
        default_admin_port,
    ) = _available_tcp_ports(9)
    mysql_port = os.environ.get("IM_GRAY_MYSQL_PORT", default_mysql_port)
    redis_port = os.environ.get("IM_GRAY_REDIS_PORT", default_redis_port)
    group_hot_port = os.environ.get("IM_GRAY_GROUP_HOT_PORT", default_group_hot_port)
    private_hot_port = os.environ.get("IM_GRAY_PRIVATE_HOT_PORT", default_private_hot_port)
    api_port = os.environ.get("IM_GRAY_API_PORT", default_api_port)
    im_server_port = os.environ.get("IM_GRAY_IM_SERVER_PORT", default_im_server_port)
    spring_ai_port = os.environ.get("IM_GRAY_SPRING_AI_PORT", default_spring_ai_port)
    frontend_port = os.environ.get("IM_GRAY_FRONTEND_PORT", default_frontend_port)
    admin_port = os.environ.get("IM_GRAY_ADMIN_PORT", default_admin_port)
    mysql_password = os.environ.get("IM_GRAY_MYSQL_ROOT_PASSWORD") or ctx.mysql_root_password
    redis_password = os.environ.get("IM_GRAY_REDIS_PASSWORD") or ctx.redis_password
    project_name = os.environ.get("IM_GRAY_COMPOSE_PROJECT", "im-gray-release-gate")
    internal_secret = (
        os.environ.get("IM_GRAY_INTERNAL_SECRET")
        or os.environ.get("IM_INTERNAL_SECRET")
        or secrets.token_urlsafe(64)
    )
    resolved_base_url = os.environ.get("IM_GRAY_API_BASE", base_url)
    if resolved_base_url in {"http://localhost:8082", "http://127.0.0.1:8082"}:
        resolved_base_url = f"http://127.0.0.1:{api_port}"
    resolved_db_url = os.environ.get(
        "IM_GRAY_DB_URL",
        db_url
        if "127.0.0.1:3306" not in db_url and "localhost:3306" not in db_url
        else f"mysql://root:{mysql_password}@127.0.0.1:{mysql_port}/service_message_service_db",
    )
    encoded_redis_password = quote(redis_password, safe="")
    redis_url = f"redis://default:{encoded_redis_password}@127.0.0.1:{redis_port}/0"
    private_hot_container_url = (
        f"redis://default:{encoded_redis_password}@im-redis-private-hot:6379/0"
    )
    group_hot_container_url = (
        f"redis://default:{encoded_redis_password}@im-redis-group-hot:6379/0"
    )
    return {
        "IM_DEPLOY_PROFILE": "sit",
        "COMPOSE_PROJECT_NAME": project_name,
        "GLOBAL_DOCKER_NETWORK": f"{project_name}-im-network",
        "MYSQL_PORT": mysql_port,
        "REDIS_PORT": redis_port,
        "REDIS_GROUP_HOT_PORT": group_hot_port,
        "REDIS_PRIVATE_HOT_PORT": private_hot_port,
        "GATEWAY_PORT": api_port,
        "IM_SERVER_PORT": im_server_port,
        "SPRING_AI_PORT": spring_ai_port,
        "FRONTEND_PORT": frontend_port,
        "ADMIN_SERVER_PORT": admin_port,
        "MYSQL_ROOT_PASSWORD": mysql_password,
        "REDIS_PASSWORD": redis_password,
        "IM_INTERNAL_SECRET": internal_secret,
        "IM_MYSQL_CONTAINER": f"{project_name}-im-mysql-1",
        "IM_REDIS_CONTAINER": f"{project_name}-im-redis-1",
        "IM_API_BASE": resolved_base_url,
        "IM_DB_URL": resolved_db_url,
        "MYSQL_URL": resolved_db_url,
        "DATABASE_URL": resolved_db_url,
        "REDIS_URL": redis_url,
        "IM_CACHE_REDIS_URL": redis_url,
        "IM_HOT_REDIS_URL": redis_url,
        "IM_PRIVATE_HOT_REDIS_URL": redis_url,
        # These plural URLs are substituted directly into the Compose service
        # environment. They must therefore use Docker DNS, not the host ports
        # consumed by the SIT scripts running on Windows.
        "IM_PRIVATE_HOT_REDIS_URLS": private_hot_container_url,
        "IM_GROUP_HOT_REDIS_URL": redis_url,
        "IM_GROUP_HOT_REDIS_URLS": group_hot_container_url,
        "IM_PRIVATE_EVENT_REDIS_URL": redis_url,
        "IM_GROUP_EVENT_REDIS_URL": redis_url,
        "IM_ROUTE_REDIS_URL": redis_url,
    }


def dependency_steps(env: dict[str, str]) -> list:
    if shutil.which("docker") is None:
        return [
            skip_step(
                "Main Full dependencies",
                "docker is not available; api-server integration dependencies were not started",
                critical=True,
            )
        ]
    init_results = _ensure_runtime_compose()
    if any(r.status == "FAIL" for r in init_results):
        return init_results
    compose = _compose_base(env)
    results = list(init_results)
    cleanup = run_step(
        "Main Full dependencies cleanup",
        [*compose, "down", "--remove-orphans", "--volumes"],
        cwd=ROOT,
        timeout=300,
        env=env,
    )
    results.append(cleanup)
    if cleanup.status == "FAIL":
        return results
    dependencies_up = run_step(
        "Main Full dependencies up",
        [*compose, "up", "-d", "im-mysql", "im-redis"],
        cwd=ROOT,
        timeout=600,
        env=env,
    )
    results.append(dependencies_up)
    if dependencies_up.status == "FAIL":
        return results
    bootstrap = run_step(
        "Main Full mysql bootstrap",
        [PYTHON, str(TESTS_SIT / "sit_mysql_bootstrap.py")],
        cwd=ROOT,
        timeout=180,
        env=env,
    )
    results.append(bootstrap)
    if bootstrap.status == "FAIL":
        return results
    results.append(
        run_step(
            "Main Full migrations",
            [PYTHON, str(ROOT / "scripts" / "imctl.py"), "advanced", "db", "migrate"],
            cwd=ROOT,
            timeout=300,
            env=env,
        )
    )
    return results


def pr_fast() -> list:
    ensure_work_workspace()
    env = setup_isolated_env()
    return (
        rust_fast(env)
        + flutter_fast(env)
        + spring_ai_fast()
        + deploy_console_fast()
        + manifest_fast()
    )


def main_full() -> list:
    ensure_work_workspace()
    env = setup_isolated_env()
    results = (
        rust_fast(env)
        + flutter_fast(env)
        + spring_ai_fast()
        + deploy_console_fast()
        + manifest_fast()
    )
    dep_env = {**env, **main_full_dependency_env()}
    dependencies = dependency_steps(dep_env)
    results.extend(dependencies)
    if any(result.status == "FAIL" for result in dependencies):
        results.append(
            skip_step(
                "api-server integration tests",
                "main-full dependencies failed; integration tests were not run",
                critical=True,
            )
        )
    else:
        results.append(
            run_step(
                "api-server integration tests",
                [
                    "cargo",
                    "test",
                    "-p",
                    "api-server",
                    "--features",
                    "integration-tests",
                    "--tests",
                    "--",
                    "--test-threads=1",
                ],
                cwd=RUST_WORK_DIR,
                timeout=1800,
                env=dep_env,
            )
        )
    results.append(
        run_step(
            "Coverage gate",
            [PYTHON, str(TESTS_GATES / "coverage_gate.py")],
            cwd=ROOT,
            timeout=7200,
        )
    )
    results.append(
        run_step(
            "Main Full dependencies final cleanup",
            [*_compose_base(dep_env), "down", "--remove-orphans", "--volumes"],
            cwd=ROOT,
            timeout=300,
            env=dep_env,
        )
    )
    return results


def gray_release(base_url: str, db_url: str) -> list:
    results = main_full()
    gray_env = gray_release_env(base_url, db_url)
    gray_base_url = gray_env["IM_API_BASE"]
    gray_db_url = gray_env["IM_DB_URL"]
    if shutil.which("docker") is None:
        results.append(skip_step("Docker compose SIT", "docker is not available; gray-release critical step NOT RUN", critical=True))
        return results
    p1_result = run_step(
        "P1 SIT gate",
        [
            PYTHON,
            str(TESTS_SIT / "p1_sit_gate.py"),
            "--base-url",
            gray_base_url,
            "--db-url",
            gray_db_url,
        ],
        cwd=ROOT,
        timeout=7200,
        env=gray_env,
    )
    results.append(p1_result)
    if p1_result.status == "FAIL":
        results.append(
            skip_step(
                "Backend full API SIT",
                "P1 SIT failed; backend API SIT was not run against an unhealthy stack",
                critical=True,
            )
        )
    else:
        results.append(run_step(
            "Backend full API SIT",
            [
                PYTHON,
                str(TESTS_SIT / "sit_backend_api.py"),
                "--api-base",
                gray_base_url,
                "--internal-secret",
                gray_env["IM_INTERNAL_SECRET"],
                "--mysql-root-password",
                gray_env["MYSQL_ROOT_PASSWORD"],
                "--redis-container",
                gray_env["IM_REDIS_CONTAINER"],
            ],
            cwd=ROOT,
            timeout=3600,
            env=gray_env,
        ))
    results.append(
        run_step(
            "Gray release stack cleanup",
            [*_compose_base(gray_env), "down", "--remove-orphans", "--volumes"],
            cwd=ROOT,
            timeout=600,
            env=gray_env,
        )
    )
    return results


def gray_signoff(
    env: str,
    api_base: str,
    ws_base: str,
    db_url: str,
    redis_url: str,
    operator: str,
    continue_on_error: bool = False,
) -> list:
    """Run full gray release signoff process."""
    results = []

    # Step 1: Generate build info
    results.append(
        run_step(
            "Build info generation",
            [
                PYTHON,
                str(TESTS_GATES / "gray_report.py"),
                "build-info",
                "--env", env,
                "--api-base", api_base,
                "--ws-base", ws_base,
                "--db-url", db_url,
                "--operator", operator,
            ],
            cwd=ROOT,
            timeout=120,
        )
    )

    # Step 2: Environment check
    results.append(
        run_step(
            "Environment pre-check",
            [
                PYTHON,
                str(TESTS_GATES / "gray_env_check.py"),
                "--env", env,
                "--api-base", api_base,
                "--ws-base", ws_base,
                "--db-url", db_url,
                "--redis-url", redis_url,
            ],
            cwd=ROOT,
            timeout=300,
        )
    )

    # Step 3: Manifest check
    results.append(
        run_step(
            "Manifest completeness",
            [PYTHON, str(TESTS_GATES / "check_test_manifest.py")],
            cwd=ROOT,
            timeout=300,
        )
    )

    # Step 4: PR Fast gate
    results.append(
        run_step(
            "PR Fast gate",
            [PYTHON, str(TESTS_GATES / "gray_gate.py"), "--mode", "pr-fast"],
            cwd=ROOT,
            timeout=1800,
        )
    )

    # Step 5: Coverage gate
    results.append(
        run_step(
            "Coverage gate",
            [PYTHON, str(TESTS_GATES / "coverage_gate.py")],
            cwd=ROOT,
            timeout=7200,
        )
    )

    # Step 6: Main Full gate
    results.append(
        run_step(
            "Main Full gate",
            [PYTHON, str(TESTS_GATES / "gray_gate.py"), "--mode", "main-full"],
            cwd=ROOT,
            timeout=7200,
        )
    )

    # Step 7: Gray Release gate (if environment supports it)
    if shutil.which("docker") is not None:
        results.append(
            run_step(
                "Gray Release gate",
                [
                    PYTHON,
                    str(TESTS_GATES / "gray_gate.py"),
                    "--mode", "gray-release",
                    "--base-url", api_base,
                    "--db-url", db_url,
                ],
                cwd=ROOT,
                timeout=7200,
            )
        )
    else:
        results.append(skip_step("Gray Release gate", "docker not available", critical=True))

    # Step 8: Frontend build/test verification
    results.append(
        run_step(
            "Frontend build/test verification",
            [
                PYTHON,
                str(TESTS_GATES / "gray_frontend_check.py"),
                "--env", env,
                "--api-base", api_base,
                "--ws-base", ws_base,
            ],
            cwd=ROOT,
            timeout=3600,
        )
    )

    # Step 9: Smoke tests
    results.append(
        run_step(
            "Gray smoke tests",
            [
                PYTHON,
                str(TESTS_GATES / "gray_smoke.py"),
                "--env", env,
                "--api-base", api_base,
                "--ws-base", ws_base,
                "--db-url", db_url,
            ],
            cwd=ROOT,
            timeout=600,
        )
    )

    # NOTE: final report is generated in main() after write_gate_reports()
    # to ensure gray-gate-report.json exists before finalize reads it.

    return results


def _get_runtime_context():
    """Get runtime context from deployment system."""
    sys.path.insert(0, str(ROOT / "scripts"))
    from deploy_system.context import load_context
    return load_context()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["pr-fast", "main-full", "gray-release", "gray-signoff"], required=True)
    parser.add_argument("--write-report", default=str(ROOT / "build" / "reports" / "gray-gate-report.md"))
    parser.add_argument("--base-url", default=None, help="API base URL (auto-derived if not set)")
    parser.add_argument("--db-url", default=None, help="Database URL (auto-derived if not set)")
    parser.add_argument("--env", default="local-gray", help="Gray environment name")
    parser.add_argument("--ws-base", default=None, help="WebSocket base URL (auto-derived if not set)")
    parser.add_argument("--redis-url", default=None, help="Redis URL (auto-derived if not set)")
    parser.add_argument("--operator", default=os.environ.get("USER", "unknown"), help="Operator name")
    parser.add_argument("--continue-on-error", action="store_true", help="Continue on error")
    args = parser.parse_args()

    # Auto-derive URLs from runtime context if not provided
    ctx = _get_runtime_context()
    base_url = args.base_url or ctx.api_base
    db_url = args.db_url or ctx.db_url
    ws_base = args.ws_base or ctx.ws_base
    redis_url = args.redis_url or ctx.redis_url

    if args.mode == "pr-fast":
        results = pr_fast()
    elif args.mode == "main-full":
        results = main_full()
    elif args.mode == "gray-release":
        results = gray_release(base_url, db_url)
    elif args.mode == "gray-signoff":
        results = gray_signoff(
            env=args.env,
            api_base=base_url,
            ws_base=ws_base,
            db_url=db_url,
            redis_url=redis_url,
            operator=args.operator,
            continue_on_error=args.continue_on_error,
        )
    else:
        parser.print_help()
        return 1

    report_md = Path(args.write_report)
    report_base = report_md.with_suffix("")
    exit_code = write_gate_reports("gray-gate-report", args.mode, results, report_base=report_base)

    # For gray-signoff, generate final report after gate report is written
    if args.mode == "gray-signoff":
        import subprocess
        finalize_result = subprocess.run(
            [
                PYTHON,
                str(TESTS_GATES / "gray_report.py"),
                "finalize",
                "--build-info", str(REPORT_DIR / "gray-build-info.json"),
                "--env-check", str(REPORT_DIR / "gray-env-check.json"),
                "--gate-summary", str(REPORT_DIR / "gray-gate-report.json"),
                "--smoke", str(REPORT_DIR / "gray-smoke.json"),
                "--coverage", str(REPORT_DIR / "coverage" / "coverage-summary.json"),
                "--manifest", str(REPORT_DIR / "manifest" / "test-manifest-check.json"),
                "--frontend-build", str(REPORT_DIR / "gray-frontend-build.json"),
                "--out", str(REPORT_DIR / "gray-release-report.md"),
            ],
            cwd=str(ROOT),
            timeout=120,
        )
        if finalize_result.returncode != 0:
            print(f"Final report generation failed: {finalize_result.returncode}", file=sys.stderr)
            return 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
