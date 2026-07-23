"""Shared workspace sync utilities for tests.

Imports exclusion rules from scripts/deploy_system/sync_config so that
tests/test.py and tests/gates/* use the exact same rules as
scripts/imctl.py build, ensuring clean build/work copies without polluting
the source tree.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Make deploy_system packages importable from tests/common.
_DEPLOY_SYSTEM_DIR = ROOT / "scripts" / "deploy_system"
if str(_DEPLOY_SYSTEM_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_SYSTEM_DIR.parent))

from deploy_system.sync import sync_source_tree  # noqa: E402


def sync_source_to_work(source: Path, target: Path) -> None:
    """Sync *source* into *target*, excluding build/cache artifacts.

    Removes stale source files while preserving ignored build/cache outputs.
    """
    sync_source_tree(source, target)


def ensure_work_workspace() -> None:
    """Sync rust/ and flutter/ into build/work/ for test isolation."""
    rust_work = ROOT / "build" / "work" / "rust"
    flutter_work = ROOT / "build" / "work" / "flutter"
    rust_work.parent.mkdir(parents=True, exist_ok=True)
    flutter_work.parent.mkdir(parents=True, exist_ok=True)

    rust_source = ROOT / "rust"
    flutter_source = ROOT / "flutter"

    if rust_source.exists():
        sync_source_to_work(rust_source, rust_work)
    if flutter_source.exists():
        sync_source_to_work(flutter_source, flutter_work)


def setup_isolated_env() -> dict[str, str]:
    """Return an env dict pointing CARGO/PUB_CACHE into build/cache/.

    Paths are kept identical to scripts/deploy_system/paths.py so that
    scripts/imctl.py build and tests/test.py share the same caches and do
    not duplicate work or write into source directories.
    """
    env = os.environ.copy()
    env["CARGO_HOME"] = str(ROOT / "build" / "cache" / "cargo-home")
    env["CARGO_TARGET_DIR"] = str(ROOT / "build" / "cache" / "cargo-target")
    env["PUB_CACHE"] = str(ROOT / "build" / "cache" / "pub-cache")
    return env
