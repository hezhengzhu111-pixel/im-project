"""RuntimeContext — 部署和测试系统共享的运行时上下文。

所有 URL 和凭证从 env 文件 + profile 自动推导，
用户不需要手动传入 db-url、redis-url 等参数。
"""
from __future__ import annotations

import os
from urllib.parse import quote
from dataclasses import dataclass
from pathlib import Path

from deploy_utils import DEFAULT_APP_SERVICES, DeploymentConfig, OPTIONAL_APP_SERVICES


@dataclass(frozen=True)
class RuntimeContext:
    """部署和测试系统共享的运行时上下文。"""

    profile: str
    env_file: Path
    compose_file: Path
    project_name: str

    # 自动推导的 URL
    api_base: str
    ws_base: str
    web_base: str
    admin_base: str
    db_url: str
    redis_url: str

    # 路径
    report_dir: Path

    # 凭证（从 env 自动读取）
    mysql_root_password: str
    redis_password: str

    # 服务配置
    enabled_services: tuple[str, ...]
    include_ai: bool

    # 构建配置
    docker_build: bool
    docker_pull: bool
    parallel_build: bool
    build_profile: str

    # 数据库配置
    auto_init_db: bool
    auto_migrate: bool

    # 健康检查配置
    health_timeout: int
    wait_for_ready: bool

    # 内部引用（不参与 equals/hash）
    config: DeploymentConfig


def build_db_url(
    password: str,
    host: str = "127.0.0.1",
    port: str = "3306",
    database: str = "service_message_service_db",
) -> str:
    """从密码和端口推导 MySQL URL。"""
    return f"mysql://root:{password}@{host}:{port}/{database}"


def build_redis_url(
    password: str,
    host: str = "127.0.0.1",
    port: str = "6379",
    db: int = 0,
) -> str:
    """从密码和端口推导 Redis URL。"""
    encoded_password = quote(password, safe="")
    return f"redis://default:{encoded_password}@{host}:{port}/{db}"


def create_context(
    profile: str = "local",
    env_file: str | Path | None = None,
    *,
    verbose: bool = False,
    force_reload: bool = False,
) -> RuntimeContext:
    """从 profile + env 自动推导所有运行时参数。

    这是 RuntimeContext 的唯一工厂方法。
    部署系统和测试系统都应通过此方法获取运行时上下文。
    """
    from .core import ensure_runtime
    from .profile import activate_profile_environment, load_profile

    profile_config = load_profile(profile)
    activate_profile_environment(profile_config)
    runtime = ensure_runtime(env_file)
    config = runtime.config

    # 加载 profile 配置
    if verbose:
        profile_config.verbose = True

    # 从环境变量推导端口（env 文件已通过 ensure_runtime 加载）
    gateway_port = os.getenv("GATEWAY_PORT", "8082")
    frontend_port = os.getenv("FRONTEND_PORT", "8080")
    admin_port = os.getenv("ADMIN_SERVER_PORT", "9090")
    mysql_port = os.getenv("MYSQL_PORT", "3306")
    redis_port = os.getenv("REDIS_PORT", "6379")

    # 推导 URL
    api_base = f"http://127.0.0.1:{gateway_port}"
    ws_base = f"ws://127.0.0.1:{gateway_port}"
    web_base = f"http://127.0.0.1:{frontend_port}"
    admin_base = f"http://127.0.0.1:{admin_port}"
    db_url = build_db_url(config.mysql_root_password, port=mysql_port)
    redis_url = build_redis_url(
        os.getenv("REDIS_PASSWORD", ""), port=redis_port
    )

    # 确定启用的服务
    services = list(profile_config.default_services)
    if profile_config.include_ai:
        services.extend(OPTIONAL_APP_SERVICES)

    return RuntimeContext(
        profile=profile,
        env_file=config.env_file,
        compose_file=config.compose_file,
        project_name=config.project_name,
        api_base=api_base,
        ws_base=ws_base,
        web_base=web_base,
        admin_base=admin_base,
        db_url=db_url,
        redis_url=redis_url,
        report_dir=config.project_dir / "build" / "reports",
        mysql_root_password=config.mysql_root_password,
        redis_password=os.getenv("REDIS_PASSWORD", ""),
        enabled_services=tuple(services),
        include_ai=profile_config.include_ai,
        docker_build=profile_config.docker_build,
        docker_pull=profile_config.docker_pull,
        parallel_build=profile_config.parallel_build,
        build_profile=profile_config.build_profile,
        auto_init_db=profile_config.auto_init_db,
        auto_migrate=profile_config.auto_migrate,
        health_timeout=profile_config.health_timeout,
        wait_for_ready=profile_config.wait_for_ready,
        config=config,
    )


# 兼容性别名
get_context = create_context


def load_context(
    profile: str = "local",
    env_file: str | Path | None = None,
    *,
    verbose: bool = False,
) -> RuntimeContext:
    """加载已有的运行时上下文（不生成文件）。

    用于测试系统，假设 runtime 文件已通过 imctl 生成。
    """
    from .core import load_runtime
    from deploy_utils import load_env_file, resolve_env_file
    from .profile import activate_profile_environment, load_profile

    profile_config = load_profile(profile)
    activate_profile_environment(profile_config)

    # 加载 env 文件
    from . import paths

    resolved_env = resolve_env_file(paths.PROJECT_ROOT, env_file, require_env_file=False)
    load_env_file(resolved_env, override=False)

    runtime = load_runtime(env_file)
    config = runtime.config

    # 加载 profile 配置
    if verbose:
        profile_config.verbose = True

    # 从环境变量推导端口
    gateway_port = os.getenv("GATEWAY_PORT", "8082")
    frontend_port = os.getenv("FRONTEND_PORT", "8080")
    admin_port = os.getenv("ADMIN_SERVER_PORT", "9090")
    mysql_port = os.getenv("MYSQL_PORT", "3306")
    redis_port = os.getenv("REDIS_PORT", "6379")

    # 推导 URL
    api_base = f"http://127.0.0.1:{gateway_port}"
    ws_base = f"ws://127.0.0.1:{gateway_port}"
    web_base = f"http://127.0.0.1:{frontend_port}"
    admin_base = f"http://127.0.0.1:{admin_port}"
    db_url = build_db_url(config.mysql_root_password, port=mysql_port)
    redis_url = build_redis_url(
        os.getenv("REDIS_PASSWORD", ""), port=redis_port
    )

    # 确定启用的服务
    services = list(profile_config.default_services)
    if profile_config.include_ai:
        services.extend(OPTIONAL_APP_SERVICES)

    return RuntimeContext(
        profile=profile,
        env_file=config.env_file,
        compose_file=config.compose_file,
        project_name=config.project_name,
        api_base=api_base,
        ws_base=ws_base,
        web_base=web_base,
        admin_base=admin_base,
        db_url=db_url,
        redis_url=redis_url,
        report_dir=config.project_dir / "build" / "reports",
        mysql_root_password=config.mysql_root_password,
        redis_password=os.getenv("REDIS_PASSWORD", ""),
        enabled_services=tuple(services),
        include_ai=profile_config.include_ai,
        docker_build=profile_config.docker_build,
        docker_pull=profile_config.docker_pull,
        parallel_build=profile_config.parallel_build,
        build_profile=profile_config.build_profile,
        auto_init_db=profile_config.auto_init_db,
        auto_migrate=profile_config.auto_migrate,
        health_timeout=profile_config.health_timeout,
        wait_for_ready=profile_config.wait_for_ready,
        config=config,
    )
