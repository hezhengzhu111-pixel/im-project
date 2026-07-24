#!/usr/bin/env python3
"""Thin wrapper around imctl.py build for backwards compatibility."""
from __future__ import annotations

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))


def build_command(arguments: list[str]) -> list[str]:
    """Build the imctl argv, defaulting this artifact wrapper to SIT/release."""
    arguments = list(arguments)
    has_profile = any(
        value == "--profile" or value.startswith("--profile=")
        for value in arguments
    )
    global_arguments = [] if has_profile else ["--profile", "sit"]
    if has_profile:
        profile_arguments: list[str] = []
        build_arguments: list[str] = []
        index = 0
        while index < len(arguments):
            value = arguments[index]
            if value == "--profile":
                if index + 1 >= len(arguments):
                    raise SystemExit("--profile requires a value")
                profile_arguments.extend(arguments[index:index + 2])
                index += 2
                continue
            if value.startswith("--profile="):
                profile_arguments.append(value)
            else:
                build_arguments.append(value)
            index += 1
        global_arguments = profile_arguments
        arguments = build_arguments
    return [
        sys.executable,
        str(SCRIPTS_DIR / "imctl.py"),
        *global_arguments,
        "build",
        *arguments,
    ]


def main() -> None:
    """Delegate to a reproducible SIT release build by default."""
    import subprocess

    cmd = build_command(sys.argv[1:])
    result = subprocess.run(cmd)
    sys.exit(result.returncode)


if __name__ == "__main__":
    main()
