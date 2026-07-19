"""Verified and optionally encrypted MySQL backups for imctl."""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import os
import secrets
import shutil
import struct
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

from deploy_utils import DeploymentConfig, compose_service_container, resolve_executable
from . import paths
from .database import declared_database_names, ensure_mysql_running


BACKUP_DIR = paths.RUNTIME_DIR / "deploy-console" / "backups"
SECRET_DIR = paths.RUNTIME_DIR / "secrets"
MAGIC = b"IMBAK001"
CHUNK_SIZE = 4 * 1024 * 1024
MAX_BACKUPS = 30


def create_backup(
    config: DeploymentConfig,
    *,
    profile: str,
    test_key: bool = False,
    reason: str = "manual",
) -> dict[str, object]:
    ensure_mysql_running(config, timeout_seconds=180)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    commit = _git_commit()
    backup_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{profile}-{commit[:12]}"
    compressed = BACKUP_DIR / f".{backup_id}.sql.gz.tmp"
    databases = declared_database_names(config.sql_init_file)
    _dump_mysql(config, databases, compressed)
    compressed_hash = _sha256(compressed)

    encrypt = profile == "prod" or test_key
    if encrypt:
        key, key_id = _backup_key(test_key=test_key)
        destination = BACKUP_DIR / f"{backup_id}.sql.gz.enc"
        _encrypt_file(compressed, destination, key)
        compressed.unlink(missing_ok=True)
    else:
        key_id = None
        destination = BACKUP_DIR / f"{backup_id}.sql.gz"
        compressed.replace(destination)

    metadata = {
        "schemaVersion": 1,
        "id": backup_id,
        "profile": profile,
        "reason": reason,
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "commit": commit,
        "databases": databases,
        "file": destination.name,
        "size": destination.stat().st_size,
        "sha256": _sha256(destination),
        "compressedSha256": compressed_hash,
        "encrypted": encrypt,
        "keyId": key_id,
        "verified": False,
    }
    metadata_path = BACKUP_DIR / f"{backup_id}.json"
    _write_json(metadata_path, metadata)
    verify_backup(backup_id, test_key=test_key)
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    _prune_backups()
    print(f"[BACKUP] Created and verified: {paths.relative(destination)}")
    return metadata


def verify_backup(backup_id: str, *, test_key: bool = False) -> dict[str, object]:
    metadata_path, metadata, backup_file = _load_backup(backup_id)
    actual_hash = _sha256(backup_file)
    if actual_hash != metadata.get("sha256"):
        raise SystemExit("Backup checksum mismatch; the backup is damaged.")
    temporary: Path | None = None
    source = backup_file
    try:
        if metadata.get("encrypted"):
            key, key_id = _backup_key(test_key=test_key)
            if metadata.get("keyId") != key_id:
                raise SystemExit("Backup encryption key does not match the recorded key ID.")
            temporary = BACKUP_DIR / f".{backup_id}.verify.tmp"
            _decrypt_file(backup_file, temporary, key)
            source = temporary
        if _sha256(source) != metadata.get("compressedSha256"):
            raise SystemExit("Decrypted backup checksum mismatch.")
        with gzip.open(source, "rb") as stream:
            while stream.read(CHUNK_SIZE):
                pass
    except (OSError, EOFError) as exc:
        raise SystemExit(f"Backup validation failed: {exc}") from exc
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    metadata["verified"] = True
    metadata["verifiedAt"] = datetime.now(timezone.utc).isoformat()
    _write_json(metadata_path, metadata)
    print(f"[BACKUP] Verified: {backup_id}")
    return metadata


def restore_backup(
    config: DeploymentConfig,
    backup_id: str,
    *,
    profile: str,
    test_key: bool = False,
    safety_backup: bool = True,
) -> None:
    verify_backup(backup_id, test_key=test_key)
    if safety_backup:
        create_backup(config, profile=profile, test_key=test_key, reason=f"pre-restore-{backup_id}")
    _metadata_path, metadata, backup_file = _load_backup(backup_id)
    temporary: Path | None = None
    source = backup_file
    if metadata.get("encrypted"):
        key, _key_id = _backup_key(test_key=test_key)
        temporary = BACKUP_DIR / f".{backup_id}.restore.tmp"
        _decrypt_file(backup_file, temporary, key)
        source = temporary
    try:
        _restore_mysql(config, source)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)
    print(f"[BACKUP] Restored: {backup_id}")


def list_backups() -> list[dict[str, object]]:
    if not BACKUP_DIR.is_dir():
        return []
    result = []
    for path in sorted(BACKUP_DIR.glob("*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            result.append(data)
    return result


def _dump_mysql(config: DeploymentConfig, databases: list[str], destination: Path) -> None:
    docker = resolve_executable("Docker", ["docker"])
    container = compose_service_container(config, "im-mysql")
    command = [
        docker,
        "exec",
        "-i",
        "-e",
        f"MYSQL_PWD={config.mysql_root_password}",
        container,
        "mysqldump",
        "-uroot",
        "--single-transaction",
        "--routines",
        "--events",
        "--hex-blob",
        "--set-gtid-purged=OFF",
        "--databases",
        *databases,
    ]
    print(f"[BACKUP] Dumping {len(databases)} application databases from {container}.")
    process = subprocess.Popen(
        command,
        cwd=str(paths.PROJECT_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert process.stdout is not None
    with gzip.open(destination, "wb", compresslevel=6) as stream:
        shutil.copyfileobj(process.stdout, stream, CHUNK_SIZE)
    process.stdout.close()
    stderr = process.stderr.read() if process.stderr is not None else b""
    return_code = process.wait()
    if return_code != 0:
        destination.unlink(missing_ok=True)
        raise SystemExit(f"mysqldump failed ({return_code}): {stderr.decode('utf-8', errors='replace')[:1000]}")


def _restore_mysql(config: DeploymentConfig, source: Path) -> None:
    ensure_mysql_running(config, timeout_seconds=180)
    docker = resolve_executable("Docker", ["docker"])
    container = compose_service_container(config, "im-mysql")
    command = [
        docker,
        "exec",
        "-i",
        "-e",
        f"MYSQL_PWD={config.mysql_root_password}",
        container,
        "mysql",
        "-uroot",
        "--default-character-set=utf8mb4",
    ]
    print(f"[BACKUP] Restoring application databases into {container}.")
    process = subprocess.Popen(
        command,
        cwd=str(paths.PROJECT_ROOT),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert process.stdin is not None
    try:
        with gzip.open(source, "rb") as stream:
            shutil.copyfileobj(stream, process.stdin, CHUNK_SIZE)
        process.stdin.close()
        stdout = process.stdout.read() if process.stdout is not None else b""
        stderr = process.stderr.read() if process.stderr is not None else b""
        return_code = process.wait()
    except BaseException:
        process.kill()
        raise
    if return_code != 0:
        raise SystemExit(
            f"MySQL restore failed ({return_code}): "
            f"{(stderr or stdout).decode('utf-8', errors='replace')[:1000]}"
        )


def _backup_key(*, test_key: bool) -> tuple[bytes, str]:
    path = SECRET_DIR / ("test/backup-encryption.key" if test_key else "backup-encryption.key")
    if not path.is_file() and test_key:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii") + "\n", encoding="ascii")
    if not path.is_file():
        raise SystemExit("Backup encryption key is missing: build/runtime/secrets/backup-encryption.key")
    raw = path.read_bytes().strip()
    try:
        key = base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4))
    except (ValueError, base64.binascii.Error) as exc:
        raise SystemExit("Backup encryption key must be URL-safe base64.") from exc
    if len(key) != 32:
        raise SystemExit("Backup encryption key must decode to exactly 32 bytes.")
    return key, hashlib.sha256(key).hexdigest()[:16]


def _encrypt_file(source: Path, destination: Path, key: bytes) -> None:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise SystemExit("cryptography is required; run: python -m pip install -r scripts/requirements.txt") from exc
    cipher = AESGCM(key)
    with source.open("rb") as plain, destination.open("wb") as encrypted:
        encrypted.write(MAGIC)
        while chunk := plain.read(CHUNK_SIZE):
            nonce = secrets.token_bytes(12)
            ciphertext = cipher.encrypt(nonce, chunk, MAGIC)
            encrypted.write(struct.pack(">I", len(ciphertext)))
            encrypted.write(nonce)
            encrypted.write(ciphertext)
        encrypted.write(struct.pack(">I", 0))


def _decrypt_file(source: Path, destination: Path, key: bytes) -> None:
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        raise SystemExit("cryptography is required; run: python -m pip install -r scripts/requirements.txt") from exc
    cipher = AESGCM(key)
    try:
        with source.open("rb") as encrypted, destination.open("wb") as plain:
            if encrypted.read(len(MAGIC)) != MAGIC:
                raise SystemExit("Encrypted backup header is invalid.")
            while True:
                length_raw = encrypted.read(4)
                if len(length_raw) != 4:
                    raise SystemExit("Encrypted backup is truncated.")
                length = struct.unpack(">I", length_raw)[0]
                if length == 0:
                    if encrypted.read(1):
                        raise SystemExit("Encrypted backup has unexpected trailing data.")
                    break
                if length > CHUNK_SIZE + 16:
                    raise SystemExit("Encrypted backup chunk size is invalid.")
                nonce = encrypted.read(12)
                ciphertext = encrypted.read(length)
                if len(nonce) != 12 or len(ciphertext) != length:
                    raise SystemExit("Encrypted backup is truncated.")
                plain.write(cipher.decrypt(nonce, ciphertext, MAGIC))
    except InvalidTag as exc:
        destination.unlink(missing_ok=True)
        raise SystemExit("Backup decryption failed: wrong key or damaged ciphertext.") from exc


def _load_backup(backup_id: str) -> tuple[Path, dict[str, object], Path]:
    if not backup_id or any(character not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for character in backup_id):
        raise SystemExit("Invalid backup ID.")
    metadata_path = (BACKUP_DIR / f"{backup_id}.json").resolve()
    if metadata_path.parent != BACKUP_DIR.resolve() or not metadata_path.is_file():
        raise SystemExit(f"Backup does not exist: {backup_id}")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit("Backup metadata is invalid.") from exc
    file_name = metadata.get("file")
    if not isinstance(file_name, str) or Path(file_name).name != file_name:
        raise SystemExit("Backup metadata contains an invalid file name.")
    backup_file = (BACKUP_DIR / file_name).resolve()
    if backup_file.parent != BACKUP_DIR.resolve() or not backup_file.is_file():
        raise SystemExit("Backup data file is missing.")
    return metadata_path, metadata, backup_file


def _prune_backups() -> None:
    entries = list_backups()
    for metadata in entries[MAX_BACKUPS:]:
        backup_id = metadata.get("id")
        file_name = metadata.get("file")
        if isinstance(backup_id, str) and isinstance(file_name, str) and Path(file_name).name == file_name:
            (BACKUP_DIR / file_name).unlink(missing_ok=True)
            (BACKUP_DIR / f"{backup_id}.json").unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _git_commit() -> str:
    result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(paths.PROJECT_ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def _write_json(path: Path, payload: dict[str, object]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
