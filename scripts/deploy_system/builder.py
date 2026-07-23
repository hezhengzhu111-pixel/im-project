from __future__ import annotations

import importlib
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from deploy_utils import compose_base_command, DeploymentConfig, fatal, run_command
from . import paths
from .flutter_codegen import generate_flutter_core_code
from .sync import sync_rust_source, sync_flutter_source, sync_spring_ai_source
from .source_guard import check_source_pollution
from .progress import stage as progress_stage, subtask as progress_subtask


@dataclass(frozen=True)
class BuildOptions:
    profile: str = "release"
    clean: bool = False
    skip_rust: bool = False
    skip_web: bool = False
    skip_desktop: bool = False
    skip_spring_ai: bool = False
    docker: bool = False
    package_images: bool = False
    parallel: bool = True


DOCKER_IMAGES = {
    "im-api-server": "im-project-sit/im-api-server:latest",
    "im-server": "im-project-sit/im-server:latest",
    "im-frontend": "im-project-sit/im-frontend:latest",
    "im-admin-server": "im-project-sit/im-admin-server:latest",
    "im-spring-ai": "im-project-sit/im-spring-ai:latest",
}


def _run(command: Sequence[object], *, cwd: Path, env: dict[str, str] | None = None, capture_output: bool = False):
    printable = " ".join(str(part) for part in command)
    print(f"$ {printable} (cwd: {paths.relative(cwd)})")
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [str(part) for part in command],
        cwd=str(cwd),
        env=merged_env,
        check=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture_output,
    )


def _sync_sources(verbose: bool = False, *, skip_spring_ai: bool = False) -> None:
    """Sync source code to work directories with appropriate ignore patterns."""
    print("[SYNC] Syncing source code to work directories...")

    # Sync Rust
    stats = sync_rust_source(paths.RUST_SOURCE, paths.RUST_WORK, verbose=verbose)
    print(f"[SYNC] Rust: {stats}")

    # Sync Flutter
    stats = sync_flutter_source(paths.FLUTTER_SOURCE, paths.FLUTTER_WORK, verbose=verbose)
    print(f"[SYNC] Flutter: {stats}")

    if not skip_spring_ai:
        stats = sync_spring_ai_source(paths.SPRING_AI_SOURCE, paths.SPRING_AI_WORK, verbose=verbose)
        print(f"[SYNC] Spring AI: {stats}")

    # Copy SQL directory (simple copy, no filtering needed)
    if paths.SQL_SOURCE.exists():
        if paths.WORK_DIR / "sql" != paths.SQL_SOURCE:
            shutil.copytree(paths.SQL_SOURCE, paths.WORK_DIR / "sql", dirs_exist_ok=True)
            print("[SYNC] SQL: copied")


def prepare_client_workspace(*, verbose: bool = False) -> None:
    """Prepare the isolated Flutter/Rust workspace for client packaging."""
    print("[PACKAGE] Checking source immutability before client packaging...")
    if check_source_pollution(paths.PROJECT_ROOT, verbose=True):
        fatal("Source directory pollution detected before client packaging.")
    paths.ensure_build_structure()
    _sync_sources(verbose=verbose, skip_spring_ai=True)
    generate_flutter_core_code(
        paths.FLUTTER_WORK / "packages" / "core", env=_flutter_env()
    )


def _ensure_tool(name: str, commands: list[str]) -> str:
    """Ensure a tool is available and return its path."""
    for cmd in commands:
        resolved = shutil.which(cmd) or cmd
        try:
            subprocess.run(
                [resolved, "--version"],
                capture_output=True,
                check=True,
            )
            return resolved
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue

    fatal(f"{name} not found. Please install it and ensure it's in your PATH.")
    return ""  # Never reached, but satisfies type checker


def _rust_env() -> dict[str, str]:
    """Return environment variables for Rust builds."""
    env = os.environ.copy()
    env["CARGO_HOME"] = str(paths.CARGO_HOME)
    env["CARGO_TARGET_DIR"] = str(paths.CARGO_TARGET)
    return env


def _flutter_env() -> dict[str, str]:
    """Return environment variables for Flutter builds."""
    env = os.environ.copy()
    env["PUB_CACHE"] = str(paths.PUB_CACHE)
    return env


def _maven_env() -> dict[str, str]:
    """Return environment variables for Maven builds."""
    env = os.environ.copy()
    env["MAVEN_OPTS"] = f"-Dmaven.repo.local={paths.MAVEN_REPO}"
    return env


def _docker_env() -> dict[str, str]:
    """Return environment variables for Docker builds."""
    env = os.environ.copy()
    env["DOCKER_CONFIG"] = str(paths.DOCKER_CACHE)
    return env


def _cargo_profile_dir(profile: str) -> Path:
    return paths.CARGO_TARGET / ("release" if profile == "release" else "debug")


def build_rust(profile: str) -> None:
    cargo = _ensure_tool("cargo", ["cargo"])
    args = ["build", "-p", "api-server", "-p", "im-server"]
    if profile == "release":
        args.insert(1, "--release")
    elif profile != "debug":
        args.insert(1, profile)
        args.insert(1, "--profile")
    _run([cargo, *args], cwd=paths.RUST_WORK, env=_rust_env())
    exe_suffix = ".exe" if platform.system() == "Windows" else ""
    for name in ("api-server", "im-server"):
        source = _cargo_profile_dir(profile) / f"{name}{exe_suffix}"
        dest = paths.DIST_DIR / "rust" / name / source.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
        print(f"[BUILD] Rust {name}: {paths.relative(dest)}")


def build_spring_ai() -> None:
    # Find pom.xml in spring-ai directory
    pom_file = paths.SPRING_AI_WORK / "pom.xml"
    if not pom_file.exists():
        print("[SKIP] Spring AI pom.xml not found, skipping build")
        return

    mvn = _ensure_tool("Maven", ["mvn", "mvnw"])
    args = [mvn, "package", "-DskipTests"]
    _run(args, cwd=paths.SPRING_AI_WORK, env=_maven_env())

    # Find built JARs
    target_dir = paths.SPRING_AI_WORK / "target"
    jars = sorted(
        path
        for path in target_dir.glob("*.jar")
        if path.is_file() and not path.name.endswith(("-sources.jar", "-javadoc.jar", ".original"))
    )
    if not jars:
        raise RuntimeError("Spring AI build did not produce a jar")

    # Copy to dist
    dist_dir = paths.DIST_DIR / "spring-ai"
    dist_dir.mkdir(parents=True, exist_ok=True)
    for jar in jars:
        shutil.copy2(jar, dist_dir / jar.name)
        print(f"[BUILD] Spring AI: {paths.relative(dist_dir / jar.name)}")


def build_web(profile: str) -> None:
    # Ensure im_core generated code exists before any Flutter web build/analysis.
    generate_flutter_core_code(paths.FLUTTER_WORK / "packages" / "core", env=_flutter_env())

    # Build WASM bridge
    wasm_pack = _ensure_tool("wasm-pack", ["wasm-pack"])
    python_cmd = _ensure_tool("Python", ["python", "python3"])

    wasm_bridge_dir = paths.RUST_WORK / "crates" / "im-flutter-bridge"
    wasm_output_dir = paths.FLUTTER_WORK / "apps" / "web" / "pkg"

    wasm_args = [
        "build",
        "--target",
        "no-modules",
        "--out-dir",
        str(wasm_output_dir),
        "--no-default-features",
    ]

    env = _rust_env()
    env["RUSTFLAGS"] = "-C target-feature=-atomics,-bulk-memory,-mutable-globals"

    _run(
        [wasm_pack, *wasm_args],
        cwd=wasm_bridge_dir,
        env=env,
    )

    # Patch WASM JS
    patch_script = wasm_bridge_dir / "patch_wasm_js.py"
    if patch_script.exists():
        _run(
            [python_cmd, str(patch_script), str(wasm_output_dir / "im_rust_bridge.js")],
            cwd=wasm_bridge_dir,
        )
        # Guard against deploying an unpatched bridge, which panics at runtime
        # with "DataCloneError: #<Memory> could not be cloned".
        _run(
            [python_cmd, str(patch_script), "--verify", str(wasm_output_dir / "im_rust_bridge.js")],
            cwd=wasm_bridge_dir,
        )

    # Build Flutter web
    flutter = _ensure_tool("flutter", ["flutter"])
    web_dir = paths.FLUTTER_WORK / "apps" / "web"
    output_dir = paths.DIST_DIR / "flutter" / "web"
    # Flutter on Windows has trouble writing shaders to a relative output path
    # outside the app directory. Build into the app-local build/web directory and
    # copy the result to the dist location afterwards.
    local_output = web_dir / "build" / "web"

    # Clean and rebuild
    if local_output.exists():
        shutil.rmtree(local_output)
    if output_dir.exists():
        shutil.rmtree(output_dir)

    # Get flutter build help to determine output argument
    help_text = _run(
        [flutter, "build", "web", "-h"],
        cwd=web_dir,
        env=_flutter_env(),
        capture_output=True,
    ).stdout

    output_arg = f"--output={local_output}"
    if "--output" not in help_text:
        output_arg = f"--output-dir={local_output}"

    args = ["build", "web", f"--{profile}", "--pwa-strategy=none", output_arg]
    if "wasm-dry-run" in help_text:
        args.append("--no-wasm-dry-run")

    _run([flutter, "pub", "get"], cwd=web_dir, env=_flutter_env())
    _run([flutter, *args], cwd=web_dir, env=_flutter_env())

    if not (local_output / "index.html").is_file():
        raise RuntimeError(f"Flutter web build did not produce {paths.relative(local_output / 'index.html')}")

    shutil.copytree(local_output, output_dir)
    print(f"[BUILD] Flutter web: {paths.relative(output_dir)}")


def build_desktop(profile: str) -> None:
    """Build Flutter desktop (Windows) app."""
    flutter = _ensure_tool("flutter", ["flutter"])
    desktop_dir = paths.FLUTTER_WORK / "apps" / "desktop"
    output_dir = paths.DIST_DIR / "flutter" / "desktop"

    if output_dir.exists():
        shutil.rmtree(output_dir)

    # Build Rust bridge native library for desktop
    bridge_dir = paths.RUST_WORK / "crates" / "im-flutter-bridge"
    env = _rust_env()
    _run(["cargo", "build", "--release", "-p", "im-flutter-bridge"],
         cwd=paths.RUST_WORK, env=env)

    # Flutter build output is inside the app directory
    profile_dir = "Release" if profile == "release" else "Debug"
    local_build = desktop_dir / "build" / "windows" / "x64" / "runner" / profile_dir

    _run([flutter, "pub", "get"], cwd=desktop_dir, env=_flutter_env())
    _run([flutter, "build", "windows", f"--{profile}"], cwd=desktop_dir, env=_flutter_env())

    if not local_build.is_dir():
        raise RuntimeError(f"Flutter desktop build did not produce {paths.relative(local_build)}")

    # Copy Rust bridge DLL to desktop output
    bridge_dll = paths.CARGO_TARGET / "release" / "im_rust_bridge.dll"
    if bridge_dll.is_file():
        shutil.copy2(bridge_dll, local_build / "im_rust_bridge.dll")
        print(f"[BUILD] Rust bridge DLL: {paths.relative(local_build / 'im_rust_bridge.dll')}")
    else:
        print(f"[WARNING] Rust bridge DLL not found at {paths.relative(bridge_dll)}")

    shutil.copytree(local_build, output_dir)
    print(f"[BUILD] Flutter desktop: {paths.relative(output_dir)}")


def build_docker_images(config: DeploymentConfig, services: Sequence[str], *, package_images: bool) -> None:
    cmd = [*compose_base_command(config), "build", "--parallel", *services]
    run_command(cmd, cwd=config.project_dir)

    generated: dict[str, str] = {}
    if package_images:
        docker = _ensure_tool("Docker", ["docker"])
        dist_images_dir = paths.DIST_DIR / "images"
        dist_images_dir.mkdir(parents=True, exist_ok=True)
        for service in services:
            image = DOCKER_IMAGES.get(service)
            if not image:
                continue

            tar_path = dist_images_dir / f"{service}.tar"
            _run([docker, "save", "-o", str(tar_path), image], cwd=paths.PROJECT_ROOT, env=_docker_env())
            generated[service] = paths.relative(tar_path)
            print(f"[BUILD] Docker image: {paths.relative(tar_path)}")

    # Update manifest
    manifest = {}
    if paths.MANIFEST_FILE.is_file():
        try:
            manifest = json.loads(paths.MANIFEST_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[BUILD] [WARNING] Failed to read manifest file, will overwrite: {exc}", file=sys.stderr)

    manifest["docker_image_names"] = DOCKER_IMAGES
    manifest["docker_image_tar_paths"] = generated

    paths.MANIFEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    paths.MANIFEST_FILE.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def build_all(
    config: DeploymentConfig,
    options: BuildOptions,
    *,
    progress_parent: str | None = None,
) -> None:
    labels = {
        "preflight": "源码隔离与污染检查",
        "components": "构建组件",
        "rust": "Rust 服务",
        "spring-ai": "Spring AI",
        "flutter-web": "Flutter Web",
        "flutter-desktop": "Flutter Desktop",
        "docker": "Docker 镜像",
        "manifest": "构建清单",
    }

    def report(identifier: str, status: str, *, detail: str | None = None) -> None:
        if progress_parent:
            progress_subtask(
                progress_parent,
                identifier,
                status,
                label=labels.get(identifier, identifier),
                detail=detail,
            )
        else:
            progress_stage(identifier, status, detail=detail)

    active = "preflight"
    report(active, "running")
    try:
        # Check for source pollution before build
        print("[BUILD] Checking for source pollution...")
        if check_source_pollution(paths.PROJECT_ROOT, verbose=True):
            fatal(
                "Source directory pollution detected! "
                "Run 'python scripts/imctl.py clean source-pollution' to clean."
            )

        if options.clean:
            print("[BUILD] Cleaning work, dist, and logs directories...")
            for dir_path in [paths.WORK_DIR, paths.DIST_DIR, paths.LOGS_DIR]:
                if dir_path.exists():
                    shutil.rmtree(dir_path)

        # Ensure build directory structure
        paths.ensure_build_structure()

        # Sync source code to work directories
        _sync_sources(verbose=options.profile == "debug", skip_spring_ai=options.skip_spring_ai)
        report("preflight", "succeeded")

        # Build tasks
        tasks: list[tuple[str, callable]] = []
        if not options.skip_rust:
            tasks.append(("rust", lambda: build_rust(options.profile)))
        if not options.skip_spring_ai:
            tasks.append(("spring-ai", build_spring_ai))

        component_ids = [name for name, _fn in tasks]
        if not options.skip_web:
            component_ids.append("flutter-web")
        if not options.skip_desktop:
            component_ids.append("flutter-desktop")
        active = "components"
        report(active, "running" if component_ids else "skipped")
        for identifier in component_ids:
            if progress_parent:
                continue
            progress_subtask("components", identifier, "running")

        if options.parallel and len(tasks) > 1:
            failures: list[str] = []
            with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                futures = {pool.submit(fn): name for name, fn in tasks}
                for future in as_completed(futures):
                    name = futures[future]
                    try:
                        future.result()
                        if not progress_parent:
                            progress_subtask("components", name, "succeeded")
                    except Exception as exc:
                        if not progress_parent:
                            progress_subtask("components", name, "failed", detail=str(exc))
                        failures.append(f"{name}: {exc}")
            if failures:
                fatal("Build failed:\n" + "\n".join(f"  - {item}" for item in failures))
        else:
            for name, fn in tasks:
                try:
                    fn()
                except BaseException as exc:
                    if not progress_parent:
                        progress_subtask("components", name, "failed", detail=str(exc))
                    raise
                else:
                    if not progress_parent:
                        progress_subtask("components", name, "succeeded")

        if not options.skip_web:
            try:
                build_web(options.profile)
            except BaseException as exc:
                if not progress_parent:
                    progress_subtask("components", "flutter-web", "failed", detail=str(exc))
                raise
            else:
                if not progress_parent:
                    progress_subtask("components", "flutter-web", "succeeded")

        if not options.skip_desktop:
            try:
                build_desktop(options.profile)
            except BaseException as exc:
                if not progress_parent:
                    progress_subtask("components", "flutter-desktop", "failed", detail=str(exc))
                raise
            else:
                if not progress_parent:
                    progress_subtask("components", "flutter-desktop", "succeeded")
        if component_ids:
            report("components", "succeeded")

        active = "docker"
        if options.docker:
            report("docker", "running")
            services = [
                "im-api-server",
                "im-server",
                "im-frontend",
                "im-admin-server",
                *([] if options.skip_spring_ai else ["im-spring-ai"]),
            ]
            build_docker_images(config, services, package_images=options.package_images)
            report("docker", "succeeded")
        else:
            report("docker", "skipped", detail="当前构建未启用 Docker 镜像。")

        # Write build manifest
        active = "manifest"
        report("manifest", "running")
        _write_manifest(options)

        # Check for source pollution after build
        print("[BUILD] Post-build pollution check...")
        if check_source_pollution(paths.PROJECT_ROOT, verbose=True):
            print("[WARNING] Source pollution detected after build!")
        report("manifest", "succeeded")

        print("[BUILD] Build complete!")

    except subprocess.CalledProcessError as exc:
        report(active, "failed", detail=f"退出码 {exc.returncode}")
        fatal(f"Build command failed with exit code {exc.returncode}: {' '.join(str(part) for part in exc.cmd)}")
    except Exception as exc:
        report(active, "failed", detail=str(exc))
        fatal(f"Build failed: {exc}")


def _write_manifest(options: BuildOptions) -> None:
    """Write build manifest with metadata."""
    generated_at = datetime.now(timezone.utc).isoformat()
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
    build_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{commit[:12]}"
    manifest = {
        "schemaVersion": 2,
        "buildId": build_id,
        "profile": options.profile,
        "buildTime": generated_at,
        "commit": commit,
        "paths": {
            "work": paths.relative(paths.WORK_DIR),
            "dist": paths.relative(paths.DIST_DIR),
            "logs": paths.relative(paths.LOGS_DIR),
            "runtime": paths.relative(paths.RUNTIME_DIR),
        },
    }

    # Preserve image metadata written earlier in the build, then overwrite
    # identity fields with this build's immutable values.
    if paths.MANIFEST_FILE.is_file():
        try:
            existing = json.loads(paths.MANIFEST_FILE.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                existing.update(manifest)
                manifest = existing
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[BUILD] [WARNING] Failed to read existing manifest, will overwrite: {exc}", file=sys.stderr)

    manifest["artifacts"] = _manifest_artifacts()
    manifest["gates"] = _manifest_gates(commit)
    manifest["dockerImageDigests"] = _manifest_image_digests(
        manifest.get("docker_image_names", {})
    )

    paths.MANIFEST_FILE.parent.mkdir(parents=True, exist_ok=True)
    paths.MANIFEST_FILE.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"[BUILD] Manifest: {paths.relative(paths.MANIFEST_FILE)}")


def _manifest_artifacts() -> list[dict[str, object]]:
    artifacts: list[dict[str, object]] = []
    if not paths.DIST_DIR.is_dir():
        return artifacts
    for path in paths.DIST_DIR.rglob("*"):
        if not path.is_file():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
        artifacts.append(
            {
                "path": paths.relative(path),
                "size": path.stat().st_size,
                "sha256": digest.hexdigest(),
            }
        )
    return sorted(artifacts, key=lambda item: str(item["path"]))


def _manifest_gates(commit: str) -> dict[str, dict[str, object]]:
    report_dir = paths.REPORTS_DIR / "test"
    gates: dict[str, dict[str, object]] = {}
    if not report_dir.is_dir():
        return gates
    for path in report_dir.glob("test-*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        summary = data.get("summary", {}) if isinstance(data, dict) else {}
        if not isinstance(summary, dict):
            continue
        report_commit = data.get("commit")
        worktree_dirty = data.get("worktree_dirty", True)
        gates[path.stem.removeprefix("test-")] = {
            "passed": (
                int(summary.get("fail", 1)) == 0
                and int(summary.get("pass", 0)) > 0
                and report_commit == commit
                and worktree_dirty is False
            ),
            "pass": int(summary.get("pass", 0)),
            "fail": int(summary.get("fail", 0)),
            "generatedAt": data.get("generated_at"),
            "commit": report_commit,
            "worktreeDirty": worktree_dirty,
            "report": paths.relative(path),
        }
    return gates


def _manifest_image_digests(image_names: object) -> dict[str, str]:
    if not isinstance(image_names, dict):
        return {}
    docker = shutil.which("docker")
    if not docker:
        return {}
    digests: dict[str, str] = {}
    for service, image in image_names.items():
        if not isinstance(service, str) or not isinstance(image, str):
            continue
        result = subprocess.run(
            [docker, "image", "inspect", "--format", "{{.Id}}", image],
            cwd=str(paths.PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip().startswith("sha256:"):
            digests[service] = result.stdout.strip()
    return digests
