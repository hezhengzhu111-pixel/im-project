from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from deploy_utils import (
    ONE_SHOT_SERVICES,
    DeploymentConfig,
    command_failure_details,
    docker_network_exists,
    ensure_docker_network_exists,
    fatal,
    middleware_services,
    print_service_statuses,
    resolve_executable,
    run_command,
    service_status,
    validate_compose_services,
)
from .core import compose_up, stop_services, wait_parallel


DEPLOY_CONSOLE_PROJECT = "im-deploy-console"
MIDDLEWARE_REBUILD_SERVICES = (
    "im-mysql",
    "im-redis",
    "im-redis-private-hot",
    "im-redis-group-hot",
    "im-files-init",
)
APPLICATION_REBUILD_SERVICES = (
    "im-server",
    "im-api-server",
    "im-frontend",
    "im-admin-server",
    "im-spring-ai",
)
REBUILDABLE_SERVICES = (*MIDDLEWARE_REBUILD_SERVICES, *APPLICATION_REBUILD_SERVICES)
REBUILD_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "im-server": ("im-redis",),
    "im-api-server": (
        "im-mysql",
        "im-redis",
        "im-redis-private-hot",
        "im-redis-group-hot",
        "im-files-init",
        "im-server",
    ),
    "im-frontend": ("im-api-server",),
    "im-admin-server": ("im-mysql", "im-redis", "im-api-server"),
    "im-spring-ai": ("im-redis", "im-api-server"),
}


@dataclass(frozen=True)
class _ContainerRecord:
    container_id: str
    name: str
    image: str
    project: str
    service: str
    config_files: str


def _parse_container_records(output: str) -> list[_ContainerRecord]:
    records: list[_ContainerRecord] = []
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) != 6 or not fields[0].strip():
            continue
        records.append(_ContainerRecord(*(field.strip() for field in fields)))
    return records


def _belongs_to_workspace(record: _ContainerRecord, workspace: Path) -> bool:
    workspace_prefix = str(workspace.resolve()).rstrip("\\/").casefold()
    config_files = record.config_files.replace("/", "\\").casefold()
    workspace_prefix = workspace_prefix.replace("/", "\\")
    return any(
        item.strip().strip('"').startswith(workspace_prefix + "\\")
        for item in config_files.split(",")
    )


def _is_redis_container(record: _ContainerRecord) -> bool:
    image = record.image.casefold().split("@", 1)[0]
    image_name = image.rsplit("/", 1)[-1].split(":", 1)[0]
    return "redis" in record.service.casefold() or image_name == "redis"


def _service_selected(service: str, selected_services: set[str]) -> bool:
    if service in selected_services:
        return True
    return any(
        service.startswith(selected + "-")
        for selected in ("im-redis-private-hot", "im-redis-group-hot")
        if selected in selected_services
    )


def _local_rebuild_cleanup_groups(
    records: list[_ContainerRecord],
    workspace: Path,
    selected_services: Sequence[str],
) -> tuple[list[_ContainerRecord], list[_ContainerRecord]]:
    selected = set(selected_services)
    managed = [
        record
        for record in records
        if record.project != DEPLOY_CONSOLE_PROJECT
        and record.service != "deploy-console"
        and _belongs_to_workspace(record, workspace)
        and _service_selected(record.service, selected)
    ]
    redis = [record for record in managed if _is_redis_container(record)]
    redis_ids = {record.container_id for record in redis}
    remaining = [record for record in managed if record.container_id not in redis_ids]
    return redis, remaining


def validate_rebuild_dependencies(
    config: DeploymentConfig, selected_services: Sequence[str]
) -> None:
    """Fail before cleanup when an unselected dependency is not ready."""
    selected = set(selected_services)
    dependencies = {
        dependency
        for service in selected
        for dependency in REBUILD_DEPENDENCIES.get(service, ())
        if dependency not in selected
    }
    if not dependencies:
        return
    failures: list[str] = []
    for dependency in sorted(dependencies):
        status = service_status(
            config,
            dependency,
            one_shot=dependency in ONE_SHOT_SERVICES,
        )
        if not status.ready:
            failures.append(f"{dependency} ({status.detail})")
    if failures:
        fatal(
            "Selected services have unavailable dependencies. "
            "Select these dependencies for rebuild or start them first:\n"
            + "\n".join(f"  - {failure}" for failure in failures)
        )


def verify_rebuild_services(
    config: DeploymentConfig, selected_services: Sequence[str]
) -> None:
    """Record and enforce the final health of every explicitly selected service."""
    failures: list[str] = []
    for service in selected_services:
        status = service_status(
            config,
            service,
            one_shot=service in ONE_SHOT_SERVICES,
        )
        result = "ready" if status.ready else "failed"
        print(f"[REBUILD] Health {service}: {result} ({status.detail})")
        if not status.ready:
            failures.append(f"{service} ({status.detail})")
    if failures:
        fatal(
            "Selected services failed final health verification:\n"
            + "\n".join(f"  - {failure}" for failure in failures)
        )


def ready_rebuild_services(
    config: DeploymentConfig, candidate_services: Sequence[str]
) -> list[str]:
    """Return candidates that are ready before a destructive dependency rebuild."""
    ready: list[str] = []
    for service in candidate_services:
        status = service_status(
            config,
            service,
            one_shot=service in ONE_SHOT_SERVICES,
        )
        if status.ready:
            ready.append(service)
    return ready


def cleanup_forced_local_rebuild(
    config: DeploymentConfig, selected_services: Sequence[str]
) -> None:
    """Remove workspace containers in a deterministic order while preserving the console."""
    selected = list(dict.fromkeys(selected_services))
    if not selected:
        fatal("Forced LOCAL rebuild requires at least one selected service.")
    unknown = [service for service in selected if service not in REBUILDABLE_SERVICES]
    if unknown:
        fatal("Unknown rebuild services: " + ", ".join(unknown))
    docker_cmd = resolve_executable("Docker", ["docker"])
    format_template = (
        '{{.ID}}\t{{.Names}}\t{{.Image}}\t'
        '{{.Label "com.docker.compose.project"}}\t'
        '{{.Label "com.docker.compose.service"}}\t'
        '{{.Label "com.docker.compose.project.config_files"}}'
    )
    result = run_command(
        [docker_cmd, "ps", "-a", "--format", format_template],
        cwd=config.project_dir,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        fatal(
            "Unable to enumerate Docker containers before local rebuild."
            + command_failure_details(result)
        )

    redis, remaining = _local_rebuild_cleanup_groups(
        _parse_container_records(result.stdout), config.project_dir, selected
    )

    def remove_group(label: str, records: list[_ContainerRecord]) -> None:
        if not records:
            print(f"[{label}] no matching containers")
            return
        names = ", ".join(record.name for record in records)
        print(f"[{label}] removing: {names}")
        removal = run_command(
            [docker_cmd, "rm", "-f", *(record.container_id for record in records)],
            cwd=config.project_dir,
            capture_output=True,
            check=False,
        )
        if removal.returncode != 0:
            fatal(
                f"Failed to remove containers during {label}."
                + command_failure_details(removal)
            )
        print(f"[{label}] removed {len(records)} container(s)")

    # Redis goes first because stale Redis instances are the most common source
    # of 6379/638x collisions. The control plane is explicitly excluded above.
    remove_group("LOCAL-REBUILD REDIS", redis)
    # Other stacks from this workspace expose the same MySQL and application
    # ports. Remove them after Redis so the new LOCAL stack can bind atomically.
    remove_group("LOCAL-REBUILD RUNTIME", remaining)


def middleware_status(config: DeploymentConfig) -> list[str]:
    services = middleware_services()
    validate_compose_services(config, services)
    statuses = [
        service_status(config, service, one_shot=service in ONE_SHOT_SERVICES)
        for service in services
    ]
    print_service_statuses(statuses)
    return services


def up_middleware(
    config: DeploymentConfig,
    *,
    pull: bool = False,
    force_recreate: bool = False,
    no_wait: bool = False,
    timeout_seconds: int = 180,
    selected_services: Sequence[str] | None = None,
) -> None:
    available_services = middleware_services()
    services = (
        list(dict.fromkeys(selected_services))
        if selected_services is not None
        else available_services
    )
    invalid = [service for service in services if service not in available_services]
    if invalid:
        fatal("Unknown middleware services: " + ", ".join(invalid))
    validate_compose_services(config, services)
    statuses = [
        service_status(config, service, one_shot=service in ONE_SHOT_SERVICES)
        for service in services
    ]
    print_service_statuses(statuses)

    network_ready = docker_network_exists(config)
    targets = [
        status.service
        for status in statuses
        if force_recreate or not network_ready or not status.ready
    ]
    if not targets:
        ensure_docker_network_exists(config)
        print("[MIDDLEWARE] already ready")
        return

    recreate_unready = any(status.container_id and not status.ready for status in statuses)
    print("[MIDDLEWARE] starting: " + ", ".join(targets))
    compose_up(
        config,
        targets,
        pull=pull,
        force_recreate=force_recreate or not network_ready or recreate_unready,
    )
    ensure_docker_network_exists(config)

    if not no_wait:
        wait_parallel(
            config,
            targets,
            timeout_seconds=timeout_seconds,
            completed_services=[service for service in targets if service in ONE_SHOT_SERVICES],
        )
    print("[MIDDLEWARE] ready: " + ", ".join(targets))


def down_middleware(config: DeploymentConfig) -> None:
    stop_services(config, middleware_services())
