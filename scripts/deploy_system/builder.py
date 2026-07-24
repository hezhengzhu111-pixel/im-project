from __future__ import annotations

import importlib
import hashlib
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import urlsplit

from deploy_utils import compose_base_command, DeploymentConfig, fatal, run_command
from . import paths
from .flutter_codegen import generate_flutter_core_code
from .sync import sync_rust_source, sync_flutter_source, sync_spring_ai_source
from .source_guard import check_source_pollution
from .progress import stage as progress_stage, subtask as progress_subtask


@dataclass(frozen=True)
class BuildOptions:
    profile: str = "release"
    environment: str = "local"
    clean: bool = False
    skip_rust: bool = False
    skip_web: bool = False
    skip_desktop: bool = False
    skip_spring_ai: bool = False
    docker: bool = False
    package_images: bool = False
    parallel: bool = True


@dataclass(frozen=True)
class ClientBuildConfig:
    """Compile-time client configuration safe to record in build metadata."""

    environment: str
    api_base_url: str
    ws_base_url: str
    endpoint_id: str
    app_name: str
    publisher: str
    app_id: str
    app_user_model_id: str
    toast_activator_guid: str
    uri_scheme: str
    window_policy: str
    trace_id: str
    version: str
    commit: str

    def dart_defines(self) -> list[str]:
        return [
            f"--dart-define=APP_ENV={self.environment}",
            f"--dart-define=API_BASE_URL={self.api_base_url}",
            f"--dart-define=WS_BASE_URL={self.ws_base_url}",
            f"--dart-define=BUILD_VERSION={self.version}",
            f"--dart-define=BUILD_COMMIT={self.commit}",
            f"--dart-define=ENDPOINT_ID={self.endpoint_id}",
            f"--dart-define=WINDOWS_APP_NAME={self.app_name}",
            f"--dart-define=WINDOWS_AUMID={self.app_user_model_id}",
            f"--dart-define=WINDOWS_TOAST_GUID={self.toast_activator_guid}",
            f"--dart-define=APP_URI_SCHEME={self.uri_scheme}",
            f"--dart-define=WINDOW_POLICY={self.window_policy}",
            f"--dart-define=CLIENT_TRACE_ID={self.trace_id}",
        ]

    def metadata(self) -> dict[str, str | int]:
        """Return non-secret metadata; endpoint URLs are intentionally omitted."""
        return {
            "schemaVersion": 1,
            "environment": self.environment,
            "version": self.version,
            "commit": self.commit,
            "endpointId": self.endpoint_id,
            "appName": self.app_name,
            "publisher": self.publisher,
            "appId": self.app_id,
            "appUserModelId": self.app_user_model_id,
            "toastActivatorGuid": self.toast_activator_guid,
            "uriScheme": self.uri_scheme,
            "windowPolicy": self.window_policy,
            "traceId": self.trace_id,
        }


_ENDPOINT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_TRACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_WINDOWS_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")
_GUID_RE = re.compile(
    r"^\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-"
    r"[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\}?$"
)
_URI_SCHEME_RE = re.compile(r"^[a-z][a-z0-9+.-]{1,31}$")
_NON_RELEASE_HOST_SUFFIXES = (
    ".example",
    ".example.com",
    ".example.net",
    ".example.org",
    ".invalid",
    ".test",
)
_ARTIFACT_MARKERS = (
    "localhost",
    "127.0.0.1",
    "http://",
    "ws://",
    ".invalid",
    ".test",
    ".example",
)


DOCKER_IMAGES = {
    "im-api-server": "im-project-sit/im-api-server:latest",
    "im-server": "im-project-sit/im-server:latest",
    "im-frontend": "im-project-sit/im-frontend:latest",
    "im-admin-server": "im-project-sit/im-admin-server:latest",
    "im-spring-ai": "im-project-sit/im-spring-ai:latest",
}


def _git_commit() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(paths.PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _pubspec_version(app_dir: Path) -> str:
    pubspec = app_dir / "pubspec.yaml"
    if not pubspec.is_file():
        raise RuntimeError(f"Flutter pubspec is missing: {paths.relative(pubspec)}")
    for raw in pubspec.read_text(encoding="utf-8").splitlines():
        if raw.startswith("version:"):
            value = raw.partition(":")[2].strip()
            if value:
                return value
    raise RuntimeError(f"Flutter pubspec has no version: {paths.relative(pubspec)}")


def _is_loopback_host(host: str) -> bool:
    lowered = host.rstrip(".").lower()
    if lowered in {"localhost", "localhost.localdomain"}:
        return True
    try:
        address = ipaddress.ip_address(lowered)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _validate_client_endpoint(
    name: str,
    value: str,
    *,
    expected_scheme: str,
    release: bool,
) -> str:
    if not value:
        raise ValueError(f"{name} must be configured explicitly")
    parsed = urlsplit(value)
    allowed_schemes = {expected_scheme} if release else {
        expected_scheme,
        "http" if expected_scheme == "https" else "ws",
    }
    if parsed.scheme.lower() not in allowed_schemes:
        expected = expected_scheme.upper() if release else "/".join(sorted(allowed_schemes)).upper()
        raise ValueError(f"{name} must use {expected}")
    if not parsed.hostname:
        raise ValueError(f"{name} must be an absolute URL with a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{name} must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError(f"{name} must not contain a query string or fragment")
    host = parsed.hostname.rstrip(".").lower()
    if release and _is_loopback_host(host):
        raise ValueError(f"{name} must not use localhost, loopback, or an unspecified address")
    if release and (
        host in {"example.com", "example.net", "example.org"}
        or host.endswith(_NON_RELEASE_HOST_SUFFIXES)
    ):
        raise ValueError(f"{name} must not use a reserved example/test domain")
    return value.rstrip("/")


def resolve_desktop_build_config(
    deployment_environment: str,
    build_profile: str,
    *,
    environment: Mapping[str, str] | None = None,
) -> ClientBuildConfig:
    """Resolve and validate Desktop compile-time configuration.

    Release builds are fail-closed: HTTPS/WSS endpoints and a stable endpoint
    identifier must be explicitly supplied through the runtime environment.
    """
    values = os.environ if environment is None else environment
    release = build_profile == "release"
    api_base = values.get("IM_CLIENT_API_BASE_URL", "").strip()
    ws_base = values.get("IM_CLIENT_WS_BASE_URL", "").strip()
    endpoint_id = values.get("IM_CLIENT_ENDPOINT_ID", "").strip()
    app_name = values.get("IM_CLIENT_APP_NAME", "").strip()
    publisher = values.get("IM_CLIENT_PUBLISHER", "").strip()
    app_id = values.get("IM_CLIENT_WINDOWS_APP_ID", "").strip()
    app_user_model_id = values.get("IM_CLIENT_WINDOWS_AUMID", "").strip()
    toast_activator_guid = values.get("IM_CLIENT_TOAST_ACTIVATOR_GUID", "").strip()
    uri_scheme = values.get("IM_CLIENT_URI_SCHEME", "").strip().lower()
    window_policy = values.get("IM_CLIENT_WINDOW_POLICY", "").strip().lower()
    trace_id = values.get("IM_CLIENT_TRACE_ID", "").strip()

    if not release and deployment_environment == "local":
        api_base = api_base or "http://127.0.0.1:8082"
        ws_base = ws_base or "ws://127.0.0.1:8082"
        endpoint_id = endpoint_id or "local-loopback"
        app_name = app_name or "IM Desktop Development"
        publisher = publisher or "Local Development"
        app_id = app_id or "{9D56EE62-DB6E-4EEB-97A7-406A98314F2B}"
        app_user_model_id = app_user_model_id or "local.im.desktop.development"
        toast_activator_guid = (
            toast_activator_guid or "{91ED1D0C-9A30-4F31-94E5-3D7483A4F92A}"
        )
        uri_scheme = uri_scheme or "im"
        window_policy = window_policy or "tray-on-close"

    if release and deployment_environment not in {"sit", "prod"}:
        raise ValueError(
            "Desktop release builds require the explicit sit or prod deployment profile"
        )
    api_base = _validate_client_endpoint(
        "IM_CLIENT_API_BASE_URL",
        api_base,
        expected_scheme="https",
        release=release,
    )
    ws_base = _validate_client_endpoint(
        "IM_CLIENT_WS_BASE_URL",
        ws_base,
        expected_scheme="wss",
        release=release,
    )
    if not _ENDPOINT_ID_RE.fullmatch(endpoint_id):
        raise ValueError(
            "IM_CLIENT_ENDPOINT_ID must be 1-64 characters using letters, digits, '.', '_', ':', or '-'"
        )
    if trace_id and not _TRACE_ID_RE.fullmatch(trace_id):
        raise ValueError(
            "IM_CLIENT_TRACE_ID must be at most 64 safe identifier characters"
        )
    identity_values = {
        "IM_CLIENT_APP_NAME": app_name,
        "IM_CLIENT_PUBLISHER": publisher,
        "IM_CLIENT_WINDOWS_APP_ID": app_id,
        "IM_CLIENT_WINDOWS_AUMID": app_user_model_id,
        "IM_CLIENT_TOAST_ACTIVATOR_GUID": toast_activator_guid,
        "IM_CLIENT_URI_SCHEME": uri_scheme,
        "IM_CLIENT_WINDOW_POLICY": window_policy,
    }
    for name, value in identity_values.items():
        if not value:
            raise ValueError(f"{name} must be configured explicitly")
        if any(character in value for character in ("\r", "\n", '"', ";")):
            raise ValueError(f"{name} contains unsafe installer characters")
    if len(app_name) > 80 or len(publisher) > 80:
        raise ValueError("IM_CLIENT_APP_NAME and IM_CLIENT_PUBLISHER must be at most 80 characters")
    if release and any(
        marker in f"{app_name} {publisher} {app_user_model_id}".lower()
        for marker in ("example", "development", "im client", "im desktop")
    ):
        raise ValueError("Windows release identity must not use example/development product branding")
    if not _GUID_RE.fullmatch(app_id):
        raise ValueError("IM_CLIENT_WINDOWS_APP_ID must be a UUID")
    if not _WINDOWS_ID_RE.fullmatch(app_user_model_id):
        raise ValueError("IM_CLIENT_WINDOWS_AUMID is not a valid AppUserModelID")
    if not _GUID_RE.fullmatch(toast_activator_guid):
        raise ValueError("IM_CLIENT_TOAST_ACTIVATOR_GUID must be a UUID")
    if not _URI_SCHEME_RE.fullmatch(uri_scheme):
        raise ValueError("IM_CLIENT_URI_SCHEME must be a lowercase URI scheme")
    if window_policy not in {
        "exit",
        "tray-on-close",
        "tray-on-close-and-minimize",
    }:
        raise ValueError(
            "IM_CLIENT_WINDOW_POLICY must be exit, tray-on-close, or "
            "tray-on-close-and-minimize"
        )

    app_dir = paths.FLUTTER_WORK / "apps" / "desktop"
    return ClientBuildConfig(
        environment=deployment_environment,
        api_base_url=api_base,
        ws_base_url=ws_base,
        endpoint_id=endpoint_id,
        app_name=app_name,
        publisher=publisher,
        app_id=app_id,
        app_user_model_id=app_user_model_id,
        toast_activator_guid=toast_activator_guid,
        uri_scheme=uri_scheme,
        window_policy=window_policy,
        trace_id=trace_id,
        version=_pubspec_version(app_dir),
        commit=_git_commit(),
    )


def _write_client_build_metadata(output_dir: Path, config: ClientBuildConfig) -> Path:
    metadata_path = output_dir / "build-metadata.json"
    metadata_path.write_text(
        json.dumps(config.metadata(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return metadata_path


def scan_release_artifacts(root: Path, *, production: bool = False) -> None:
    """Fail when a release client artifact contains unsafe endpoint/debug markers."""
    if not root.is_dir():
        raise RuntimeError(f"Artifact scan root is missing: {paths.relative(root)}")
    markers = list(_ARTIFACT_MARKERS)
    markers.extend(
        value
        for value in (str(paths.PROJECT_ROOT), str(paths.WORK_DIR))
        if value
    )
    if production:
        markers.extend(("IM Acceptance Test", "test-signed"))
    encoded_markers: list[tuple[str, bytes]] = []
    for marker in markers:
        lowered = marker.lower()
        encoded_markers.append((marker, lowered.encode("utf-8")))
        encoded_markers.append((marker, lowered.encode("utf-16-le")))

    findings: list[str] = []
    overlap = max(len(encoded) for _label, encoded in encoded_markers) - 1
    for artifact in sorted(path for path in root.rglob("*") if path.is_file()):
        matched: set[str] = set()
        tail = b""
        with artifact.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                content = (tail + chunk).lower()
                matched.update(
                    label
                    for label, encoded in encoded_markers
                    if encoded in content
                )
                tail = content[-overlap:] if overlap > 0 else b""
        matched_labels = sorted(matched)
        if matched_labels:
            findings.append(
                f"{paths.relative(artifact)}: {', '.join(matched_labels)}"
            )
    if findings:
        raise RuntimeError(
            "Release artifact safety scan failed:\n  - " + "\n  - ".join(findings)
        )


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


def build_desktop(
    profile: str,
    *,
    deployment_environment: str = "local",
    client_config: ClientBuildConfig | None = None,
) -> None:
    """Build Flutter desktop (Windows) app."""
    if platform.system() != "Windows":
        raise RuntimeError(
            "Flutter Windows desktop builds must run on a Windows host/runner"
        )
    flutter = _ensure_tool("flutter", ["flutter"])
    desktop_dir = paths.FLUTTER_WORK / "apps" / "desktop"
    output_dir = paths.DIST_DIR / "flutter" / "desktop"
    client_config = client_config or resolve_desktop_build_config(
        deployment_environment,
        profile,
    )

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
    _run(
        [
            flutter,
            "build",
            "windows",
            f"--{profile}",
            *client_config.dart_defines(),
        ],
        cwd=desktop_dir,
        env=_flutter_env(),
    )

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
    _write_client_build_metadata(output_dir, client_config)
    if profile == "release":
        scan_release_artifacts(
            output_dir,
            production=deployment_environment == "prod",
        )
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
                build_desktop(
                    options.profile,
                    deployment_environment=options.environment,
                )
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
    commit = _git_commit()
    build_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{commit[:12]}"
    manifest = {
        "schemaVersion": 2,
        "buildId": build_id,
        "profile": options.profile,
        "environment": options.environment,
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
