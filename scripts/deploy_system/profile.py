from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import List, Optional

import yaml

PROFILES_DIR = Path(__file__).resolve().parent.parent.parent / "deploy" / "profiles"


@dataclass
class ProfileConfig:
    """Profile-based deployment configuration."""

    profile: str = "local"
    runtime_environment: str = "local"

    # Services
    default_services: List[str] = field(default_factory=lambda: ["im-server", "im-api-server", "im-frontend", "im-admin-server"])
    include_ai: bool = False

    # Build
    docker_build: bool = False
    docker_pull: bool = False
    parallel_build: bool = True
    build_profile: str = "debug"

    # Database
    auto_init_db: bool = True
    auto_migrate: bool = True

    # Health checks
    health_timeout: int = 180
    wait_for_ready: bool = True

    # Logging
    verbose: bool = False
    debug: bool = False

    # Reports
    generate_reports: bool = False


def load_profile(profile_name: str) -> ProfileConfig:
    """Load a profile configuration from YAML file."""
    profile_path = PROFILES_DIR / f"{profile_name}.yml"

    if not profile_path.exists():
        print(f"[WARNING] Profile '{profile_name}' not found at {profile_path}, using defaults")
        return ProfileConfig(profile=profile_name)

    with open(profile_path, 'r', encoding='utf-8') as f:
        data = yaml.safe_load(f)

    config = ProfileConfig(profile=profile_name)
    config.runtime_environment = str(data.get('environment', profile_name)).strip().lower()

    # Load services
    services = data.get('services', {})
    if 'default' in services:
        config.default_services = services['default']
    config.include_ai = services.get('include_ai', False)

    # Load build settings
    build = data.get('build', {})
    config.docker_build = build.get('docker', False)
    config.docker_pull = build.get('pull', False)
    config.parallel_build = build.get('parallel', True)
    config.build_profile = build.get('profile', 'debug')

    # Load database settings
    db = data.get('database', {})
    config.auto_init_db = db.get('auto_init', True)
    config.auto_migrate = db.get('auto_migrate', True)

    # Load health settings
    health = data.get('health', {})
    config.health_timeout = health.get('timeout', 180)
    config.wait_for_ready = health.get('wait', True)

    # Load logging settings
    logging = data.get('logging', {})
    config.verbose = logging.get('verbose', False)
    config.debug = logging.get('debug', False)

    # Load report settings
    reports = data.get('reports', {})
    config.generate_reports = reports.get('generate', False)

    return config


def activate_profile_environment(config: ProfileConfig) -> None:
    """Bind a profile to the environment checks used by every service."""
    environment = config.runtime_environment or config.profile
    previous_profile = os.getenv("IM_DEPLOY_PROFILE", "").strip()
    profile_changed = bool(previous_profile and previous_profile != config.profile)
    # A parent lifecycle process may already have activated another profile.
    # Never inherit that profile's Compose project/network into this one.
    if profile_changed:
        project_name = config.profile
        network_name = f"{project_name}-im-network"
    else:
        project_name = os.getenv("COMPOSE_PROJECT_NAME", config.profile)
        network_name = os.getenv(
            "GLOBAL_DOCKER_NETWORK", f"{project_name}-im-network"
        )
    os.environ["IM_DEPLOY_PROFILE"] = config.profile
    os.environ["APP_ENV"] = environment
    os.environ["IM_ENV"] = environment
    os.environ["ADMIN_ENV"] = environment
    os.environ["COMPOSE_PROJECT_NAME"] = project_name
    # Compose network aliases are only unique inside a network. Reusing a
    # global default across profiles makes DNS return unrelated containers
    # (for example two different `im-redis` instances). Keep the default
    # project-scoped while still allowing an explicit shared network opt-in.
    os.environ["GLOBAL_DOCKER_NETWORK"] = network_name


def validate_active_profile_security(config: ProfileConfig) -> None:
    """Reject known defaults and undersized secrets before a production deploy."""
    if config.runtime_environment != "prod":
        return

    minimum_lengths = {
        "MYSQL_ROOT_PASSWORD": 16,
        "REDIS_PASSWORD": 16,
        "APP_DB_PASSWORD": 32,
        "ADMIN_DB_PASSWORD": 32,
        "JWT_SECRET": 64,
        "AUTH_REFRESH_SECRET": 64,
        "IM_INTERNAL_SECRET": 64,
        "IM_GATEWAY_AUTH_SECRET": 64,
        "ADMIN_JWT_SECRET": 32,
        "IM_AI_ENCRYPTION_KEY": 32,
        "IM_VERIFICATION_PROVIDER_TOKEN": 32,
    }
    weak_markers = (
        "change_me",
        "changeme",
        "placeholder",
        "example",
        "local-dev",
        "im-access-secret",
        "im-refresh-secret",
        "im-internal-secret",
        "im-gateway-auth-secret",
        "admin-jwt-secret",
    )
    failures = []
    for name, minimum in minimum_lengths.items():
        value = os.getenv(name, "").strip()
        lowered = value.lower()
        if not value:
            failures.append(f"{name} is missing")
        elif len(value) < minimum:
            failures.append(f"{name} must contain at least {minimum} characters")
        elif any(marker in lowered for marker in weak_markers):
            failures.append(f"{name} uses an example/default value")
    for name in (
        "IM_VERIFICATION_SMS_WEBHOOK_URL",
        "IM_VERIFICATION_EMAIL_WEBHOOK_URL",
    ):
        value = os.getenv(name, "").strip()
        if not value.startswith("https://"):
            failures.append(f"{name} must be an explicit HTTPS URL")
    for name, expected in (
        ("APP_DB_USERNAME", "im_app"),
        ("ADMIN_DB_USERNAME", "im_admin_reader"),
    ):
        value = os.getenv(name, expected).strip()
        if value != expected:
            failures.append(f"{name} must be {expected!r}")
    if failures:
        raise SystemExit(
            "Production profile security validation failed:\n"
            + "\n".join(f"  - {failure}" for failure in failures)
        )


def get_available_profiles() -> List[str]:
    """List all available profiles."""
    if not PROFILES_DIR.exists():
        return []

    profiles = []
    for profile_file in PROFILES_DIR.glob("*.yml"):
        profiles.append(profile_file.stem)

    return sorted(profiles)
