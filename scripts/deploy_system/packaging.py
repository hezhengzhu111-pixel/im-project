"""Signed Android and Windows client packaging in the isolated build tree."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from . import paths
from .builder import (
    build_desktop,
    prepare_client_workspace,
    resolve_desktop_build_config,
)
from .progress import running_stage, stage as progress_stage, subtask as progress_subtask
from .source_guard import check_source_pollution


PACKAGE_DIR = paths.DIST_DIR / "packages"
SECRET_DIR = paths.RUNTIME_DIR / "secrets"
ANDROID_TARGETS = (
    ("aarch64-linux-android", "arm64-v8a", "aarch64-linux-android21-clang"),
    ("armv7-linux-androideabi", "armeabi-v7a", "armv7a-linux-androideabi21-clang"),
)


def package_android(*, test_signing: bool = False, install_test: bool = False) -> Path:
    """Build a universal release APK containing both required Rust ABIs."""
    with running_stage("preflight"):
        if os.name != "nt":
            raise SystemExit("Android packaging currently requires the configured Windows host.")
        prepare_client_workspace()
        mobile_dir = paths.FLUTTER_WORK / "apps" / "mobile"
        flutter = _require_tool("flutter")
        if not (mobile_dir / "android" / "app").is_dir():
            _run(
                [flutter, "create", "--platforms=android", "--org=com.improject", "--project-name=im_mobile", "."],
                cwd=mobile_dir,
            )
        signing, signing_status = _android_signing(test_signing=test_signing)
        _configure_android_project(mobile_dir)
    with running_stage("ffi"):
        _build_android_rust_libraries(mobile_dir)
    environment = _package_environment()
    environment.update(
        {
            "IM_ANDROID_KEYSTORE_PATH": str(signing["path"]),
            "IM_ANDROID_KEYSTORE_PASSWORD": signing["storePassword"],
            "IM_ANDROID_KEY_ALIAS": signing["alias"],
            "IM_ANDROID_KEY_PASSWORD": signing["keyPassword"],
        }
    )
    with running_stage("client"):
        _run([flutter, "pub", "get"], cwd=mobile_dir, env=environment)
        _build_android_apk(flutter, mobile_dir, environment)
    source = mobile_dir / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk"
    if not source.is_file():
        raise SystemExit(f"Flutter did not produce the release APK: {paths.relative(source)}")
    with running_stage("signing"):
        pass
    with running_stage("verify"):
        _verify_android_abis(source)
        _verify_apk_signature(source)

    version = _pubspec_version(mobile_dir / "pubspec.yaml")
    commit = _git_commit(short=True)
    destination = PACKAGE_DIR / "android" / f"im-client-{version}-{commit}.apk"
    with running_stage("register"):
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        _write_artifact_metadata(destination, version, commit, signing_status, ["arm64-v8a", "armeabi-v7a"])
        if install_test:
            _probe_android_apk(destination)
        _assert_source_clean()
    print(f"[PACKAGE] Android APK: {paths.relative(destination)}")
    return destination


def package_desktop(
    *,
    environment: str = "local",
    test_signing: bool = False,
    install_dependencies: bool = True,
    install_test: bool = False,
) -> Path:
    """Build the Windows desktop app and a signed Inno Setup installer."""
    with running_stage("preflight"):
        if os.name != "nt":
            raise SystemExit("Desktop packaging requires a Windows host.")
        prepare_client_workspace()
        try:
            client_config = resolve_desktop_build_config(environment, "release")
        except ValueError as exc:
            raise SystemExit(f"Desktop release configuration is invalid: {exc}") from exc
        inno = _find_inno_setup()
        if inno is None and install_dependencies:
            _install_inno_setup()
            inno = _find_inno_setup()
        if inno is None:
            raise SystemExit("Inno Setup 6 is required and automatic installation failed.")
        signtool = _find_signtool()
        if signtool is None:
            raise SystemExit("Windows SDK signtool.exe is required.")
        signing, signing_status = _windows_signing(test_signing=test_signing)
    progress_stage("ffi", "running")
    progress_stage("client", "running")
    try:
        build_desktop(
            "release",
            deployment_environment=environment,
            client_config=client_config,
        )
    except BaseException as exc:
        progress_stage("ffi", "failed", detail=str(exc))
        progress_stage("client", "failed", detail=str(exc))
        raise
    else:
        progress_stage("ffi", "succeeded")
        progress_stage("client", "succeeded")
    desktop_dir = paths.DIST_DIR / "flutter" / "desktop"
    app_exe = desktop_dir / "im_desktop.exe"
    bridge = desktop_dir / "im_rust_bridge.dll"
    if not app_exe.is_file() or not bridge.is_file():
        raise SystemExit("Desktop build is missing im_desktop.exe or im_rust_bridge.dll.")

    version = _pubspec_version(paths.FLUTTER_WORK / "apps" / "desktop" / "pubspec.yaml")
    commit = _git_commit(short=True)
    output_dir = PACKAGE_DIR / "windows"
    output_dir.mkdir(parents=True, exist_ok=True)
    base_name = f"im-client-{version}-{commit}-setup"
    script = paths.WORK_DIR / "deploy-console" / "installer" / "im-client.iss"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        _inno_script(
            desktop_dir,
            output_dir,
            base_name,
            version,
            client_config,
        ),
        encoding="utf-8",
    )
    with running_stage("signing"):
        _sign_windows_file(signtool, app_exe, signing)
        _run([str(inno), str(script)], cwd=script.parent)
        destination = output_dir / f"{base_name}.exe"
        if not destination.is_file():
            raise SystemExit(f"Inno Setup did not produce {paths.relative(destination)}")
        _sign_windows_file(signtool, destination, signing)
    with running_stage("verify"):
        _verify_windows_signature(destination)
        if environment == "prod":
            from .builder import scan_release_artifacts

            scan_release_artifacts(output_dir, production=True)
        if install_test:
            _probe_windows_installer(destination, client_config)
    with running_stage("register"):
        _write_artifact_metadata(
            destination,
            version,
            commit,
            signing_status,
            ["x64", "rust-ffi"],
            client_build=client_config.metadata(),
        )
        _assert_source_clean()
    print(f"[PACKAGE] Windows installer: {paths.relative(destination)}")
    return destination


def package_readiness() -> dict[str, object]:
    android_home = _android_sdk()
    return {
        "flutter": bool(shutil.which("flutter")),
        "cargo": bool(shutil.which("cargo")),
        "androidSdk": android_home.is_dir(),
        "androidNdk": _android_ndk(required=False) is not None,
        "adb": _find_adb() is not None,
        "androidSigning": (SECRET_DIR / "android-signing.env").is_file(),
        "visualStudio": _visual_studio_path() is not None,
        "innoSetup": _find_inno_setup() is not None,
        "signtool": _find_signtool() is not None,
        "windowsSigning": (SECRET_DIR / "windows-signing.env").is_file(),
    }


def _configure_android_project(mobile_dir: Path) -> None:
    groovy = mobile_dir / "android" / "app" / "build.gradle"
    kotlin = mobile_dir / "android" / "app" / "build.gradle.kts"
    if groovy.is_file():
        text = groovy.read_text(encoding="utf-8")
        text = text.replace('namespace = "com.example.im_mobile"', 'namespace = "com.improject.client"')
        text = text.replace('applicationId = "com.example.im_mobile"', 'applicationId = "com.improject.client"')
        text = text.replace("signingConfig = signingConfigs.debug", "signingConfig = signingConfigs.release")
        if "signingConfigs {" not in text:
            marker = "    buildTypes {"
            signing = """    signingConfigs {
        release {
            storeFile file(System.getenv("IM_ANDROID_KEYSTORE_PATH"))
            storePassword System.getenv("IM_ANDROID_KEYSTORE_PASSWORD")
            keyAlias System.getenv("IM_ANDROID_KEY_ALIAS")
            keyPassword System.getenv("IM_ANDROID_KEY_PASSWORD")
        }
    }

"""
            text = text.replace(marker, signing + marker)
        if "abiFilters 'arm64-v8a', 'armeabi-v7a'" not in text:
            text = text.replace(
                "        versionName = flutter.versionName",
                "        versionName = flutter.versionName\n        ndk { abiFilters 'arm64-v8a', 'armeabi-v7a' }",
            )
        groovy.write_text(text, encoding="utf-8")
    elif kotlin.is_file():
        text = kotlin.read_text(encoding="utf-8")
        text = text.replace("com.example.im_mobile", "com.improject.client")
        text = text.replace(
            "signingConfig = signingConfigs.getByName(\"debug\")",
            "signingConfig = signingConfigs.getByName(\"release\")",
        )
        if "signingConfigs {" not in text:
            marker = "    buildTypes {"
            signing = """    signingConfigs {
        create("release") {
            storeFile = file(System.getenv("IM_ANDROID_KEYSTORE_PATH"))
            storePassword = System.getenv("IM_ANDROID_KEYSTORE_PASSWORD")
            keyAlias = System.getenv("IM_ANDROID_KEY_ALIAS")
            keyPassword = System.getenv("IM_ANDROID_KEY_PASSWORD")
        }
    }

"""
            text = text.replace(marker, signing + marker)
        if "abiFilters += listOf" not in text:
            text = text.replace(
                "        versionName = flutter.versionName",
                '        versionName = flutter.versionName\n        ndk { abiFilters += listOf("arm64-v8a", "armeabi-v7a") }',
            )
        kotlin.write_text(text, encoding="utf-8")
    else:
        raise SystemExit("Generated Android Gradle application file is missing.")
    manifest = mobile_dir / "android" / "app" / "src" / "main" / "AndroidManifest.xml"
    if manifest.is_file():
        text = manifest.read_text(encoding="utf-8").replace('android:label="im_mobile"', 'android:label="IM"')
        manifest.write_text(text, encoding="utf-8")


def _build_android_rust_libraries(mobile_dir: Path) -> None:
    cargo = _require_tool("cargo")
    rustup = _require_tool("rustup")
    ndk = _android_ndk(required=True)
    assert ndk is not None
    prebuilt = ndk / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin"
    jni_root = mobile_dir / "android" / "app" / "src" / "main" / "jniLibs"
    for target, abi, clang_stem in ANDROID_TARGETS:
        progress_subtask("ffi", abi, "running")
        try:
            _run([rustup, "target", "add", target], cwd=paths.RUST_WORK)
            clang = _first_existing(prebuilt / f"{clang_stem}.cmd", prebuilt / f"{clang_stem}.exe")
            if clang is None:
                raise SystemExit(f"Android NDK linker is missing for {target}.")
            target_key = target.upper().replace("-", "_")
            environment = _package_environment()
            environment[f"CARGO_TARGET_{target_key}_LINKER"] = str(clang)
            environment[f"CC_{target.replace('-', '_')}"] = str(clang)
            environment[f"AR_{target.replace('-', '_')}"] = str(prebuilt / "llvm-ar.exe")
            _run(
                [cargo, "build", "--release", "-p", "im-flutter-bridge", "--target", target],
                cwd=paths.RUST_WORK,
                env=environment,
            )
            library = paths.CARGO_TARGET / target / "release" / "libim_rust_bridge.so"
            if not library.is_file():
                raise SystemExit(f"Rust bridge was not generated for {target}.")
            destination = jni_root / abi / library.name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(library, destination)
        except BaseException as exc:
            progress_subtask("ffi", abi, "failed", detail=str(exc))
            raise
        else:
            progress_subtask("ffi", abi, "succeeded")


def _build_android_apk(flutter: str, mobile_dir: Path, environment: dict[str, str]) -> None:
    """Build from a clean generated directory and recover once from Windows Gradle locks."""
    command = [
        flutter,
        "build",
        "apk",
        "--release",
        "--target-platform=android-arm,android-arm64",
    ]
    _stop_gradle_daemons(mobile_dir)
    _remove_generated_tree(mobile_dir / "build")
    try:
        _run(command, cwd=mobile_dir, env=environment)
    except subprocess.CalledProcessError:
        print("[PACKAGE] Android build failed; stopping Gradle and retrying from a clean generated tree once.")
        _stop_gradle_daemons(mobile_dir)
        _remove_generated_tree(mobile_dir / "build")
        _run(command, cwd=mobile_dir, env=environment)


def _stop_gradle_daemons(mobile_dir: Path) -> None:
    wrapper = mobile_dir / "android" / "gradlew.bat"
    if not wrapper.is_file():
        return
    subprocess.run(
        [str(wrapper), "--stop"],
        cwd=str(wrapper.parent),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if os.name == "nt":
        powershell = shutil.which("powershell")
        if powershell:
            subprocess.run(
                [
                    powershell,
                    "-NoProfile",
                    "-Command",
                    "$items=Get-CimInstance Win32_Process | Where-Object { "
                    "$_.Name -eq 'java.exe' -and $_.CommandLine -match "
                    "'org.gradle.launcher.daemon.bootstrap.GradleDaemon' }; "
                    "foreach ($item in $items) { "
                    "& taskkill.exe /PID $item.ProcessId /T /F | Out-Null }",
                ],
                cwd=str(PROJECT_ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )


def _remove_generated_tree(path: Path) -> None:
    resolved = path.resolve()
    work_root = paths.WORK_DIR.resolve()
    if resolved.name != "build" or work_root not in resolved.parents:
        raise SystemExit("Refusing to clean an Android directory outside build/work.")
    for attempt in range(10):
        try:
            shutil.rmtree(resolved, ignore_errors=False)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 9:
                raise
            time.sleep(0.5)


def _android_signing(*, test_signing: bool) -> tuple[dict[str, str | Path], str]:
    env_file = SECRET_DIR / "android-signing.env"
    if env_file.is_file() and not test_signing:
        values = _read_secret_env(
            env_file,
            {"ANDROID_KEYSTORE_PATH", "ANDROID_KEYSTORE_PASSWORD", "ANDROID_KEY_ALIAS", "ANDROID_KEY_PASSWORD"},
        )
        path = _secret_path(values["ANDROID_KEYSTORE_PATH"])
        return {
            "path": path,
            "storePassword": values["ANDROID_KEYSTORE_PASSWORD"],
            "alias": values["ANDROID_KEY_ALIAS"],
            "keyPassword": values["ANDROID_KEY_PASSWORD"],
        }, "production-signed"
    if not test_signing:
        raise SystemExit(
            "Production Android signing is not ready. Add build/runtime/secrets/android-signing.env "
            "or explicitly use --test-signing for acceptance testing."
        )
    test_dir = SECRET_DIR / "test"
    test_dir.mkdir(parents=True, exist_ok=True)
    keystore = test_dir / "android-release-test.p12"
    password_file = test_dir / "android-release-test.password"
    password = password_file.read_text(encoding="utf-8").strip() if password_file.is_file() else secrets.token_urlsafe(32)
    if not keystore.is_file():
        keytool = _require_tool("keytool")
        command = [
            keytool, "-genkeypair", "-noprompt", "-storetype", "PKCS12", "-keystore", str(keystore),
            "-storepass", password, "-keypass", password, "-alias", "im-test", "-keyalg", "RSA",
            "-keysize", "3072", "-validity", "3650", "-dname", "CN=IM Acceptance Test, O=IM Project, C=CN",
        ]
        _run_secret(command, cwd=PROJECT_ROOT)
        password_file.write_text(password + "\n", encoding="utf-8")
    return {"path": keystore, "storePassword": password, "alias": "im-test", "keyPassword": password}, "test-signed"


def _windows_signing(*, test_signing: bool) -> tuple[dict[str, str | Path], str]:
    env_file = SECRET_DIR / "windows-signing.env"
    if env_file.is_file() and not test_signing:
        values = _read_secret_env(env_file, {"WINDOWS_PFX_PATH", "WINDOWS_PFX_PASSWORD", "WINDOWS_TIMESTAMP_URL"}, optional={"WINDOWS_TIMESTAMP_URL"})
        return {
            "path": _secret_path(values["WINDOWS_PFX_PATH"]),
            "password": values["WINDOWS_PFX_PASSWORD"],
            "timestamp": values.get("WINDOWS_TIMESTAMP_URL", ""),
        }, "production-signed"
    if not test_signing:
        raise SystemExit(
            "Production Windows signing is not ready. Add build/runtime/secrets/windows-signing.env "
            "or explicitly use --test-signing for acceptance testing."
        )
    test_dir = SECRET_DIR / "test"
    test_dir.mkdir(parents=True, exist_ok=True)
    pfx = test_dir / "windows-code-signing-test.pfx"
    password_file = test_dir / "windows-code-signing-test.password"
    password = password_file.read_text(encoding="utf-8").strip() if password_file.is_file() else secrets.token_urlsafe(32)
    if not pfx.is_file():
        openssl = _require_tool("openssl")
        key = test_dir / "windows-code-signing-test.key"
        cert = test_dir / "windows-code-signing-test.crt"
        _run_secret(
            [openssl, "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-nodes", "-days", "3650", "-subj", "/CN=IM Acceptance Test/O=IM Project/C=CN", "-addext", "extendedKeyUsage=codeSigning", "-keyout", str(key), "-out", str(cert)],
            cwd=PROJECT_ROOT,
        )
        _run_secret(
            [openssl, "pkcs12", "-export", "-out", str(pfx), "-inkey", str(key), "-in", str(cert), "-name", "IM Acceptance Test", "-passout", f"pass:{password}"],
            cwd=PROJECT_ROOT,
        )
        password_file.write_text(password + "\n", encoding="utf-8")
    return {"path": pfx, "password": password, "timestamp": ""}, "test-signed"


def _sign_windows_file(signtool: Path, target: Path, signing: dict[str, str | Path]) -> None:
    command = [str(signtool), "sign", "/fd", "SHA256", "/f", str(signing["path"]), "/p", str(signing["password"])]
    timestamp = str(signing.get("timestamp", ""))
    if timestamp:
        command.extend(["/tr", timestamp, "/td", "SHA256"])
    command.append(str(target))
    _run_secret(command, cwd=PROJECT_ROOT)


def _verify_windows_signature(path: Path) -> None:
    powershell = _require_tool("powershell")
    environment = dict(os.environ)
    environment["IM_VERIFY_SIGNATURE_TARGET"] = str(path)
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-Command",
            "$target=[Environment]::GetEnvironmentVariable('IM_VERIFY_SIGNATURE_TARGET'); "
            "(Get-AuthenticodeSignature -LiteralPath $target).Status",
        ],
        cwd=str(PROJECT_ROOT), env=environment, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    status = result.stdout.strip()
    if status in {"NotSigned", "HashMismatch", ""} or result.returncode != 0:
        raise SystemExit(f"Windows signature verification failed: {status or result.stderr.strip()}")


def _verify_apk_signature(path: Path) -> None:
    apksigner = _find_apksigner()
    if apksigner is None:
        raise SystemExit("Android SDK apksigner is required for package verification.")
    _run([str(apksigner), "verify", "--verbose", "--print-certs", str(path)], cwd=PROJECT_ROOT)


def _verify_android_abis(path: Path) -> None:
    required = {
        "lib/arm64-v8a/libim_rust_bridge.so",
        "lib/armeabi-v7a/libim_rust_bridge.so",
    }
    with zipfile.ZipFile(path) as archive:
        missing = sorted(required.difference(archive.namelist()))
    if missing:
        raise SystemExit("APK is missing Rust FFI libraries: " + ", ".join(missing))


def _probe_android_apk(path: Path) -> None:
    """Install and launch an APK on an explicitly connected acceptance device."""
    adb = _find_adb()
    if adb is None:
        raise SystemExit("Android platform-tools adb is required for --install-test.")
    result = subprocess.run(
        [str(adb), "devices"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    devices = [
        line.partition("\t")[0]
        for line in result.stdout.splitlines()[1:]
        if line.rstrip().endswith("\tdevice")
    ]
    if result.returncode != 0 or not devices:
        raise SystemExit(
            "No authorized Android acceptance device is connected; the signed APK was generated "
            "and verified but install/start validation cannot run."
        )
    serial = devices[0]
    _run([adb, "-s", serial, "install", "-r", str(path)], cwd=PROJECT_ROOT)
    _run(
        [
            adb,
            "-s",
            serial,
            "shell",
            "monkey",
            "-p",
            "com.improject.client",
            "-c",
            "android.intent.category.LAUNCHER",
            "1",
        ],
        cwd=PROJECT_ROOT,
    )
    print(f"[PACKAGE] Android install/start probe passed on {serial}.")


def _probe_windows_installer(
    path: Path,
    client_config: ClientBuildConfig,
) -> None:
    """Install and require an in-app UI/bridge/config readiness attestation."""
    install_dir = paths.RUNTIME_DIR / "deploy-console" / "install-tests" / "windows"
    install_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            str(path),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
            "/SP-",
            f"/DIR={install_dir}",
        ],
        cwd=str(PROJECT_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    executable = install_dir / "im_desktop.exe"
    bridge = install_dir / "im_rust_bridge.dll"
    if not executable.is_file() or not bridge.is_file():
        raise SystemExit("Installed desktop client is missing the executable or Rust FFI library.")
    readiness_file = install_dir.parent / (
        f"im-desktop-readiness-{os.getpid()}-{time.time_ns()}.json"
    )
    launch_environment = dict(os.environ)
    launch_environment["IM_DESKTOP_READINESS_FILE"] = str(readiness_file)
    process = subprocess.Popen(
        [str(executable)],
        cwd=str(install_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=launch_environment,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        readiness: dict[str, object] | None = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            return_code = process.poll()
            if return_code is not None:
                raise SystemExit(
                    f"Installed desktop client exited during readiness probe (code {return_code})."
                )
            if readiness_file.is_file():
                try:
                    readiness = json.loads(readiness_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise SystemExit("Desktop readiness report is unreadable.") from exc
                break
            time.sleep(0.25)
        if readiness is None:
            raise SystemExit(
                "Desktop UI/Rust Bridge/config readiness was not reported within 30 seconds."
            )
        expected = {
            "processId": process.pid,
            "uiReady": True,
            "bridgeApiVersion": 1,
            "environment": client_config.environment,
            "endpointId": client_config.endpoint_id,
        }
        mismatches = {
            key: {"expected": value, "actual": readiness.get(key)}
            for key, value in expected.items()
            if readiness.get(key) != value
        }
        if mismatches:
            raise SystemExit(
                "Desktop readiness report failed validation: "
                + json.dumps(mismatches, ensure_ascii=True, sort_keys=True)
            )
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
        readiness_file.unlink(missing_ok=True)
    uninstaller = install_dir / "unins000.exe"
    if not uninstaller.is_file():
        raise SystemExit("Installed desktop client is missing its uninstaller.")
    subprocess.run(
        [
            str(uninstaller),
            "/VERYSILENT",
            "/SUPPRESSMSGBOXES",
            "/NORESTART",
        ],
        cwd=str(install_dir),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    for _ in range(20):
        if not executable.exists():
            break
        time.sleep(0.25)
    if executable.exists():
        raise SystemExit("Desktop client remained installed after the uninstall smoke test.")
    print("[PACKAGE] Windows install/start/uninstall probe passed.")


def _write_artifact_metadata(
    path: Path,
    version: str,
    commit: str,
    signature: str,
    targets: list[str],
    *,
    client_build: dict[str, str | int] | None = None,
) -> None:
    metadata = {
        "schemaVersion": 1,
        "name": path.name,
        "version": version,
        "commit": commit,
        "buildId": f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{commit}",
        "size": path.stat().st_size,
        "sha256": _sha256(path),
        "signatureStatus": signature,
        "targets": targets,
        "createdAt": datetime.now(timezone.utc).isoformat(),
    }
    if client_build is not None:
        metadata["clientBuild"] = client_build
    path.with_suffix(path.suffix + ".json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _inno_script(
    source_dir: Path,
    output_dir: Path,
    base_name: str,
    version: str,
    client_config: ClientBuildConfig,
) -> str:
    source = str(source_dir).replace('"', '""')
    output = str(output_dir).replace('"', '""')
    return f"""[Setup]
AppId={client_config.app_id}
AppName={client_config.app_name}
AppVersion={version}
AppPublisher={client_config.publisher}
DefaultDirName={{autopf}}\\{client_config.app_name}
DefaultGroupName={client_config.app_name}
OutputDir={output}
OutputBaseFilename={base_name}
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
UninstallDisplayIcon={{app}}\\im_desktop.exe
WizardStyle=modern

[Files]
Source: "{source}\\*"; DestDir: "{{app}}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{{autoprograms}}\\{client_config.app_name}"; Filename: "{{app}}\\im_desktop.exe"; AppUserModelID: "{client_config.app_user_model_id}"
Name: "{{autodesktop}}\\{client_config.app_name}"; Filename: "{{app}}\\im_desktop.exe"; Tasks: desktopicon; AppUserModelID: "{client_config.app_user_model_id}"

[Registry]
Root: HKCU; Subkey: "Software\\Classes\\{client_config.uri_scheme}"; ValueType: string; ValueName: ""; ValueData: "URL:{client_config.app_name} Protocol"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\\Classes\\{client_config.uri_scheme}"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\\Classes\\{client_config.uri_scheme}\\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{{app}}\\im_desktop.exe,0"
Root: HKCU; Subkey: "Software\\Classes\\{client_config.uri_scheme}\\shell\\open\\command"; ValueType: string; ValueName: ""; ValueData: \"\"\"{{app}}\\im_desktop.exe\"\" \"\"%1\"\"\"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"

[Run]
Filename: "{{app}}\\im_desktop.exe"; Description: "Launch {client_config.app_name}"; Flags: nowait postinstall skipifsilent
"""


def _install_inno_setup() -> None:
    winget = _require_tool("winget")
    print("[PACKAGE] Installing Inno Setup 6 with winget...")
    _run(
        [winget, "install", "--id", "JRSoftware.InnoSetup", "--exact", "--silent", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"],
        cwd=PROJECT_ROOT,
    )


def _find_inno_setup() -> Path | None:
    return _first_existing(
        shutil.which("iscc"),
        Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.getenv("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    )


def _find_signtool() -> Path | None:
    direct = shutil.which("signtool")
    if direct:
        return Path(direct)
    root = Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    candidates = sorted(root.glob("*/x64/signtool.exe"), reverse=True) if root.is_dir() else []
    return candidates[0] if candidates else None


def _find_apksigner() -> Path | None:
    root = _android_sdk() / "build-tools"
    candidates = sorted(root.glob("*/apksigner.bat"), reverse=True) if root.is_dir() else []
    return candidates[0] if candidates else None


def _find_adb() -> Path | None:
    return _first_existing(shutil.which("adb"), _android_sdk() / "platform-tools" / "adb.exe")


def _visual_studio_path() -> Path | None:
    vswhere = Path(os.getenv("ProgramFiles(x86)", "C:/Program Files (x86)")) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if not vswhere.is_file():
        return None
    result = subprocess.run([str(vswhere), "-latest", "-property", "installationPath"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    path = Path(result.stdout.strip())
    return path if result.returncode == 0 and path.is_dir() else None


def _android_sdk() -> Path:
    return Path(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or Path.home() / "AppData" / "Local" / "Android" / "Sdk")


def _android_ndk(*, required: bool) -> Path | None:
    root = _android_sdk() / "ndk"
    candidates = sorted((path for path in root.glob("*") if path.is_dir()), reverse=True) if root.is_dir() else []
    if candidates:
        return candidates[0]
    if required:
        raise SystemExit("Android NDK is required.")
    return None


def _read_secret_env(path: Path, required: set[str], *, optional: set[str] | None = None) -> dict[str, str]:
    optional = optional or set()
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or key not in required:
            raise SystemExit(f"Unsupported signing secret field in {path.name}: {key}")
        values[key] = value.strip()
    missing = sorted(required.difference(optional).difference(key for key, value in values.items() if value))
    if missing:
        raise SystemExit(f"Missing signing fields in {path.name}: {', '.join(missing)}")
    return values


def _secret_path(value: str) -> Path:
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = SECRET_DIR / candidate
    resolved = candidate.resolve()
    secret_root = SECRET_DIR.resolve()
    if resolved != secret_root and secret_root not in resolved.parents:
        raise SystemExit("Signing files must be stored under build/runtime/secrets.")
    if not resolved.is_file():
        raise SystemExit(f"Signing file does not exist: {resolved.name}")
    return resolved


def _pubspec_version(path: Path) -> str:
    match = re.search(r"^version:\s*([^+\s]+)", path.read_text(encoding="utf-8"), re.MULTILINE)
    return match.group(1) if match else "0.0.0"


def _git_commit(*, short: bool) -> str:
    command = ["git", "rev-parse", "--short=12" if short else "HEAD", "HEAD"] if short else ["git", "rev-parse", "HEAD"]
    if short:
        command = ["git", "rev-parse", "--short=12", "HEAD"]
    result = subprocess.run(command, cwd=str(PROJECT_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _package_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment["CARGO_HOME"] = str(paths.CARGO_HOME)
    environment["CARGO_TARGET_DIR"] = str(paths.CARGO_TARGET)
    environment["PUB_CACHE"] = str(paths.PUB_CACHE)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def _run(command: Sequence[str | Path], *, cwd: Path, env: dict[str, str] | None = None) -> None:
    print("$ " + " ".join(str(part) for part in command) + f" (cwd: {paths.relative(cwd)})")
    merged = dict(os.environ)
    if env:
        merged.update(env)
    subprocess.run([str(part) for part in command], cwd=str(cwd), env=merged, check=True)


def _run_secret(command: Sequence[str | Path], *, cwd: Path) -> None:
    print(f"[PACKAGE] Running credential-bearing signing command ({Path(str(command[0])).name}).")
    subprocess.run([str(part) for part in command], cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _require_tool(name: str) -> str:
    tool = shutil.which(name)
    if not tool:
        raise SystemExit(f"Required tool is not installed: {name}")
    return tool


def _first_existing(*candidates: str | Path | None) -> Path | None:
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _assert_source_clean() -> None:
    if check_source_pollution(PROJECT_ROOT, verbose=True):
        raise SystemExit("Client packaging polluted a source directory.")


PROJECT_ROOT = paths.PROJECT_ROOT
