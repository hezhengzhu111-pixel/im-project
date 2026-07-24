"""Strict command policy for the IM deployment console.

The browser never supplies an executable or free-form argument.  Every process
is assembled here from an allow-list and is launched without a shell.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any


PROFILES = ("local", "sit", "prod")
APP_SERVICES = (
    "im-server",
    "im-api-server",
    "im-frontend",
    "im-admin-server",
    "im-spring-ai",
)
REBUILD_SERVICES: tuple[dict[str, Any], ...] = (
    {
        "id": "im-mysql",
        "label": "MySQL 数据库",
        "group": "infrastructure",
        "profiles": ["local"],
        "dependsOn": [],
        "destructive": True,
        "port": 3306,
    },
    {
        "id": "im-redis",
        "label": "主 Redis",
        "group": "infrastructure",
        "profiles": ["local"],
        "dependsOn": [],
        "destructive": False,
        "port": 6379,
    },
    {
        "id": "im-redis-private-hot",
        "label": "私聊热 Redis",
        "group": "infrastructure",
        "profiles": ["local"],
        "dependsOn": [],
        "destructive": False,
        "port": 6384,
    },
    {
        "id": "im-redis-group-hot",
        "label": "群聊热 Redis",
        "group": "infrastructure",
        "profiles": ["local"],
        "dependsOn": [],
        "destructive": False,
        "port": 6383,
    },
    {
        "id": "im-files-init",
        "label": "文件目录初始化",
        "group": "infrastructure",
        "profiles": ["local"],
        "dependsOn": [],
        "destructive": False,
        "port": None,
    },
    {
        "id": "im-server",
        "label": "IM Server",
        "group": "application",
        "profiles": ["local"],
        "dependsOn": ["im-redis"],
        "destructive": False,
        "port": 8083,
    },
    {
        "id": "im-api-server",
        "label": "API Server",
        "group": "application",
        "profiles": ["local"],
        "dependsOn": [
            "im-mysql",
            "im-redis",
            "im-redis-private-hot",
            "im-redis-group-hot",
            "im-files-init",
            "im-server",
        ],
        "destructive": False,
        "port": 8082,
    },
    {
        "id": "im-frontend",
        "label": "Web 前端",
        "group": "application",
        "profiles": ["local"],
        "dependsOn": ["im-api-server"],
        "destructive": False,
        "port": 8080,
    },
    {
        "id": "im-admin-server",
        "label": "Admin Server",
        "group": "application",
        "profiles": ["local"],
        "dependsOn": ["im-mysql", "im-redis", "im-api-server"],
        "destructive": False,
        "port": 9090,
    },
)
REBUILD_SERVICE_IDS = tuple(service["id"] for service in REBUILD_SERVICES)
SERVICE_TOPOLOGY: tuple[dict[str, Any], ...] = (
    {"id": "im-mysql", "label": "MySQL", "layer": "infrastructure", "group": None, "dependsOn": [], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-redis", "label": "主 Redis", "layer": "infrastructure", "group": None, "dependsOn": [], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-redis-private-hot", "label": "私聊热 Redis", "layer": "infrastructure", "group": "im-redis-private-hot", "dependsOn": [], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-redis-group-hot", "label": "群聊热 Redis", "layer": "infrastructure", "group": "im-redis-group-hot", "dependsOn": [], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-files-init", "label": "文件存储", "layer": "infrastructure", "group": None, "dependsOn": [], "profiles": list(PROFILES), "loggable": False},
    {"id": "im-server", "label": "IM Server", "layer": "core", "group": None, "dependsOn": ["im-redis"], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-api-server", "label": "API Server", "layer": "core", "group": None, "dependsOn": ["im-mysql", "im-redis", "im-redis-private-hot", "im-redis-group-hot", "im-files-init", "im-server"], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-admin-server", "label": "Admin Server", "layer": "core", "group": None, "dependsOn": ["im-mysql", "im-redis", "im-api-server"], "profiles": list(PROFILES), "loggable": True},
    {"id": "im-spring-ai", "label": "Spring AI", "layer": "core", "group": None, "dependsOn": ["im-redis", "im-api-server"], "profiles": list(PROFILES), "loggable": True, "optional": True},
    {"id": "im-frontend", "label": "Web 前端", "layer": "access", "group": None, "dependsOn": ["im-api-server"], "profiles": list(PROFILES), "loggable": True},
)
LOG_SERVICES = (
    *APP_SERVICES,
    "im-mysql",
    "im-redis",
    "im-redis-group-hot",
    "im-redis-private-hot",
)
TEST_LEVELS = ("fast", "full", "sit", "release")
CLEAN_TARGETS = ("runtime", "work", "dist", "logs", "cache", "all", "source-pollution")
BACKUP_ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,160}")
RELEASE_ID_PATTERN = BACKUP_ID_PATTERN
REASON_PATTERN = re.compile(r"[A-Za-z0-9 _.:-]{1,160}")


ACTION_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "doctor",
        "label": "环境检查",
        "description": "检查 Python、Docker、配置、路径与源码污染。",
        "category": "inspect",
        "icon": "stethoscope",
    },
    {
        "id": "diagnose",
        "label": "生产诊断",
        "description": "汇总工具链、密钥、门禁、清单、远程目标和生产就绪状态。",
        "category": "inspect",
        "icon": "stethoscope",
    },
    {
        "id": "status",
        "label": "服务状态",
        "description": "读取当前 profile 的 Compose 服务状态。",
        "category": "inspect",
        "icon": "activity",
    },
    {
        "id": "deploy",
        "label": "部署环境",
        "description": "按 local、SIT 或 prod 场景执行完整部署。",
        "category": "lifecycle",
        "icon": "rocket",
        "options": ("rebuild", "services", "no_ai", "no_build", "recompile"),
    },
    {
        "id": "restart",
        "label": "重启服务",
        "description": "重启选中的应用服务并等待健康。",
        "category": "lifecycle",
        "icon": "rotate",
        "options": ("services",),
    },
    {
        "id": "stop",
        "label": "停止环境",
        "description": "停止当前 profile 的运行服务，保留数据卷。",
        "category": "lifecycle",
        "icon": "square",
        "danger": True,
    },
    {
        "id": "build",
        "label": "构建交付物",
        "description": "构建后端、Flutter、AI 与 Docker 交付物。",
        "category": "delivery",
        "icon": "package",
        "options": ("clean", "docker_only", "package_images"),
    },
    {
        "id": "package_android",
        "label": "打包 Android",
        "description": "生成包含 arm64-v8a / armeabi-v7a Rust FFI 的签名通用 APK。",
        "category": "delivery",
        "icon": "smartphone",
        "options": ("test_signing",),
    },
    {
        "id": "package_desktop",
        "label": "打包 Windows",
        "description": "构建桌面端并生成签名的 Inno Setup EXE 安装器。",
        "category": "delivery",
        "icon": "monitor",
        "options": ("test_signing",),
    },
    {
        "id": "test",
        "label": "运行门禁",
        "description": "运行 fast、full、SIT 或 release 统一门禁。",
        "category": "delivery",
        "icon": "shield-check",
        "options": ("level",),
    },
    {
        "id": "logs",
        "label": "读取日志",
        "description": "读取白名单服务的最近日志。",
        "category": "inspect",
        "icon": "terminal",
        "options": ("service", "tail"),
    },
    {
        "id": "db_check",
        "label": "数据库检查",
        "description": "检查 MySQL、schema、迁移与最小权限账户。",
        "category": "database",
        "icon": "database",
    },
    {
        "id": "db_migrate",
        "label": "执行迁移",
        "description": "应用尚未执行的数据库迁移。",
        "category": "database",
        "icon": "arrow-up",
    },
    {
        "id": "db_reset",
        "label": "重置数据库",
        "description": "删除当前 profile 数据并重新初始化。",
        "category": "database",
        "icon": "triangle-alert",
        "danger": True,
    },
    {
        "id": "backup_create",
        "label": "创建备份",
        "description": "导出应用数据库、校验完整性；生产环境强制加密。",
        "category": "database",
        "icon": "archive",
        "options": ("reason", "test_key"),
    },
    {
        "id": "backup_verify",
        "label": "校验备份",
        "description": "校验文件哈希、加密认证标签和 gzip 完整性。",
        "category": "database",
        "icon": "shield-check",
        "options": ("backup_id", "test_key"),
    },
    {
        "id": "backup_restore",
        "label": "恢复备份",
        "description": "恢复数据库；默认先自动创建安全备份。",
        "category": "database",
        "icon": "rotate",
        "danger": True,
        "options": ("backup_id", "test_key", "no_safety_backup"),
    },
    {
        "id": "release_prepare",
        "label": "准备发布",
        "description": "绑定 commit、门禁证据、镜像 digest 与产物校验和。",
        "category": "delivery",
        "icon": "tag",
    },
    {
        "id": "release_history",
        "label": "发布历史",
        "description": "查看不可变发布、部署和回滚审计记录。",
        "category": "inspect",
        "icon": "history",
    },
    {
        "id": "release_deploy",
        "label": "生产发布",
        "description": "仅部署门禁通过且镜像 digest 固定的发布。",
        "category": "delivery",
        "icon": "rocket",
        "danger": True,
        "options": ("release_id",),
    },
    {
        "id": "release_rollback",
        "label": "应用回滚",
        "description": "将生产应用服务切换到指定不可变历史发布。",
        "category": "delivery",
        "icon": "rotate",
        "danger": True,
        "options": ("release_id",),
    },
    {
        "id": "remote_check",
        "label": "远程预检",
        "description": "校验固定主机指纹、专用用户、Docker 和 Compose。",
        "category": "remote",
        "icon": "network",
    },
    {
        "id": "remote_status",
        "label": "远程状态",
        "description": "通过固定命令读取单台 Linux 生产机 Compose 状态。",
        "category": "remote",
        "icon": "activity",
    },
    {
        "id": "remote_logs",
        "label": "远程日志",
        "description": "读取白名单应用服务的有限行日志。",
        "category": "remote",
        "icon": "terminal",
        "options": ("service", "tail", "follow"),
    },
    {
        "id": "remote_deploy",
        "label": "远程发布",
        "description": "上传并激活指定不可变发布。",
        "category": "remote",
        "icon": "network",
        "danger": True,
        "options": ("release_id",),
    },
    {
        "id": "remote_rollback",
        "label": "远程回滚",
        "description": "在固定 Linux 目标激活历史不可变镜像。",
        "category": "remote",
        "icon": "rotate",
        "danger": True,
        "options": ("release_id",),
    },
    {
        "id": "clean",
        "label": "清理产物",
        "description": "清理指定 build/runtime 产物；部分目标会删除数据。",
        "category": "database",
        "icon": "trash",
        "danger": True,
        "options": ("target",),
    },
)


ACTION_OPTIONS = {
    action["id"]: frozenset(action.get("options", ())) for action in ACTION_CATALOG
}


class CommandValidationError(ValueError):
    """Raised when a browser request is outside the command allow-list."""


@dataclass(frozen=True)
class PreparedCommand:
    action: str
    profile: str
    argv: tuple[str, ...]
    confirmation: str | None = None
    executor: str = "host"
    request: dict[str, Any] | None = None


def public_catalog() -> dict[str, Any]:
    return {
        "profiles": list(PROFILES),
        "services": list(APP_SERVICES),
        "rebuildServices": [dict(service) for service in REBUILD_SERVICES],
        "serviceTopology": [dict(service) for service in SERVICE_TOPOLOGY],
        "logServices": list(LOG_SERVICES),
        "testLevels": list(TEST_LEVELS),
        "cleanTargets": list(CLEAN_TARGETS),
        "actions": [dict(action) for action in ACTION_CATALOG],
    }


def required_confirmation(action: str, profile: str, options: dict[str, Any]) -> str | None:
    if action == "deploy" and profile == "prod":
        return "DEPLOY PROD"
    if (
        action == "deploy"
        and profile == "local"
        and _boolean(options, "rebuild")
        and "im-mysql" in _service_list(options.get("services"), REBUILD_SERVICE_IDS)
    ):
        return "RESET LOCAL DATABASE"
    if action == "db_reset":
        return f"RESET {profile.upper()} DATABASE"
    if action == "backup_restore":
        backup_id = _text(options, "backup_id", BACKUP_ID_PATTERN)
        return f"RESTORE {backup_id}"
    if action == "release_deploy":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        return f"DEPLOY RELEASE {release_id}"
    if action == "release_rollback":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        return f"ROLLBACK RELEASE {release_id}"
    if action == "remote_deploy":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        return f"REMOTE DEPLOY {release_id}"
    if action == "remote_rollback":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        return f"REMOTE ROLLBACK {release_id}"
    if action == "clean":
        target = _choice(options, "target", CLEAN_TARGETS, default="work")
        return f"CLEAN {target.upper()}"
    return None


def prepare_command(
    payload: dict[str, Any],
    *,
    workspace: Path,
    python_executable: str,
    require_script: bool = True,
) -> PreparedCommand:
    if not isinstance(payload, dict):
        raise CommandValidationError("请求必须是 JSON 对象。")
    allowed_top_level = {
        "action",
        "profile",
        "options",
        "confirmation",
        "envFile",
        "operator",
        "reason",
    }
    unknown_top_level = set(payload) - allowed_top_level
    if unknown_top_level:
        raise CommandValidationError(f"不支持的请求字段: {', '.join(sorted(unknown_top_level))}")

    action = payload.get("action")
    if not isinstance(action, str) or action not in ACTION_OPTIONS:
        raise CommandValidationError("未知或缺失的部署动作。")
    profile = payload.get("profile", "local")
    if not isinstance(profile, str) or profile not in PROFILES:
        raise CommandValidationError("profile 必须是 local、sit 或 prod。")
    options = payload.get("options", {})
    if not isinstance(options, dict):
        raise CommandValidationError("options 必须是 JSON 对象。")
    unknown_options = set(options) - ACTION_OPTIONS[action]
    if unknown_options:
        raise CommandValidationError(
            f"动作 {action} 不支持参数: {', '.join(sorted(unknown_options))}"
        )

    script = workspace / "scripts" / "imctl.py"
    if require_script and not script.is_file():
        raise CommandValidationError(f"找不到部署入口: {script}")
    argv = [python_executable, "-u", str(script), "--profile", profile]
    env_file = payload.get("envFile")
    if env_file is not None:
        argv.extend(["--env-file", str(_validated_env_file(workspace, env_file))])

    if action == "doctor":
        argv.append("doctor")
    elif action == "diagnose":
        argv.append("diagnose")
    elif action == "status":
        argv.append("status")
    elif action == "deploy":
        if profile == "local":
            rebuild = _boolean(options, "rebuild")
            recompile = _boolean(options, "recompile")
            selected_services: list[str] = []
            if rebuild:
                selected_services = _service_list(
                    options.get("services"), REBUILD_SERVICE_IDS
                )
                if not selected_services:
                    raise CommandValidationError(
                        "LOCAL 强制重建必须显式提供非空 services 数组。"
                    )
                if "im-mysql" in selected_services:
                    argv.append("--yes")
            elif "services" in options:
                raise CommandValidationError("services 仅可用于 LOCAL 强制重建。")
            argv.append("dev")
            if rebuild:
                argv.extend(["--rebuild", "--services", *selected_services])
            elif recompile:
                argv.append("--build")
            if _boolean(options, "no_ai"):
                argv.append("--no-ai")
        elif profile == "sit":
            if "recompile" in options and not _boolean(options, "recompile"):
                raise CommandValidationError("SIT 完整部署必须重新编译应用服务。")
            if "services" in options:
                raise CommandValidationError("按服务重建首期仅支持 LOCAL 环境。")
            argv.append("sit")
            if _boolean(options, "rebuild"):
                argv.append("--rebuild")
            if _boolean(options, "no_ai"):
                argv.append("--no-ai")
        else:
            if _boolean(options, "recompile"):
                raise CommandValidationError("PROD 禁止现场编译，必须使用不可变发布镜像。")
            if "services" in options:
                raise CommandValidationError("按服务重建首期仅支持 LOCAL 环境。")
            argv.extend(["up", "--all", "--no-build"])
    elif action == "stop":
        argv.append("down")
    elif action == "restart":
        argv.append("restart")
        argv.extend(_service_list(options.get("services"), APP_SERVICES))
    elif action == "build":
        argv.append("build")
        for option, flag in (
            ("clean", "--clean"),
            ("docker_only", "--docker-only"),
            ("package_images", "--package-images"),
        ):
            if _boolean(options, option):
                argv.append(flag)
    elif action == "test":
        argv.extend(["test", _choice(options, "level", TEST_LEVELS, default="fast")])
    elif action == "package_android":
        argv.extend(["package", "android"])
        if _boolean(options, "test_signing"):
            argv.append("--test-signing")
    elif action == "package_desktop":
        argv.extend(["package", "desktop"])
        if _boolean(options, "test_signing"):
            argv.append("--test-signing")
    elif action == "logs":
        service = _choice(options, "service", LOG_SERVICES, default="im-api-server")
        tail = _integer(options, "tail", default=200, minimum=1, maximum=5000)
        argv.extend(["logs", service, "--tail", str(tail)])
    elif action == "db_check":
        argv.extend(["db", "check"])
    elif action == "db_migrate":
        argv.extend(["db", "migrate"])
    elif action == "db_reset":
        argv.extend(["db", "reset", "--yes"])
    elif action == "backup_create":
        reason = _text(options, "reason", REASON_PATTERN, default="console")
        argv.extend(["backup", "create", "--reason", reason])
        if _boolean(options, "test_key"):
            argv.append("--test-key")
    elif action == "backup_verify":
        backup_id = _text(options, "backup_id", BACKUP_ID_PATTERN)
        argv.extend(["backup", "verify", backup_id])
        if _boolean(options, "test_key"):
            argv.append("--test-key")
    elif action == "backup_restore":
        backup_id = _text(options, "backup_id", BACKUP_ID_PATTERN)
        argv.extend(["backup", "restore", backup_id, "--yes"])
        if _boolean(options, "test_key"):
            argv.append("--test-key")
        if _boolean(options, "no_safety_backup"):
            argv.append("--no-safety-backup")
    elif action == "release_prepare":
        argv.extend(["release", "prepare"])
    elif action == "release_history":
        argv.extend(["release", "history"])
    elif action == "release_deploy":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        argv.extend(["release", "deploy", release_id, "--yes"])
    elif action == "release_rollback":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        argv.extend(["release", "rollback", release_id, "--yes"])
    elif action == "remote_check":
        argv.extend(["remote", "check"])
    elif action == "remote_status":
        argv.extend(["remote", "status"])
    elif action == "remote_logs":
        service = _choice(options, "service", APP_SERVICES, default="im-api-server")
        tail = _integer(options, "tail", default=200, minimum=1, maximum=5000)
        argv.extend(["remote", "logs", service, "--tail", str(tail)])
        if _boolean(options, "follow"):
            argv.append("--follow")
    elif action == "remote_deploy":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        argv.extend(["remote", "deploy", release_id, "--yes"])
    elif action == "remote_rollback":
        release_id = _text(options, "release_id", RELEASE_ID_PATTERN)
        argv.extend(["remote", "rollback", release_id, "--yes"])
    elif action == "clean":
        target = _choice(options, "target", CLEAN_TARGETS, default="work")
        argv.extend(["clean", target, "--yes"])
    else:  # pragma: no cover - catalog and policy are kept together
        raise CommandValidationError(f"动作尚未实现: {action}")

    expected = required_confirmation(action, profile, options)
    supplied = payload.get("confirmation")
    if expected is not None and supplied != expected:
        raise CommandValidationError(f"危险操作确认不匹配，请准确输入: {expected}")
    normalized_request: dict[str, Any] = {
        "action": action,
        "profile": profile,
        "options": dict(options),
        "operator": _top_level_text(payload, "operator", default="local-user"),
        "reason": _top_level_text(payload, "reason", default="console"),
    }
    if env_file is not None:
        normalized_request["envFile"] = str(env_file)
    if expected is not None:
        normalized_request["confirmation"] = expected
    return PreparedCommand(
        action,
        profile,
        tuple(argv),
        expected,
        "host",
        normalized_request,
    )


def _validated_env_file(workspace: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value or Path(value).name != value:
        raise CommandValidationError("envFile 只能是 build/runtime/env 下的文件名。")
    if not value.endswith(".env"):
        raise CommandValidationError("envFile 必须以 .env 结尾。")
    env_dir = (workspace / "build" / "runtime" / "env").resolve()
    candidate = (env_dir / value).resolve()
    if candidate.parent != env_dir or not candidate.is_file():
        raise CommandValidationError(f"运行时环境文件不存在: {value}")
    return candidate


def _boolean(options: dict[str, Any], name: str) -> bool:
    value = options.get(name, False)
    if not isinstance(value, bool):
        raise CommandValidationError(f"参数 {name} 必须是布尔值。")
    return value


def _choice(
    options: dict[str, Any],
    name: str,
    allowed: tuple[str, ...],
    *,
    default: str,
) -> str:
    value = options.get(name, default)
    if not isinstance(value, str) or value not in allowed:
        raise CommandValidationError(f"参数 {name} 必须是: {', '.join(allowed)}")
    return value


def _integer(
    options: dict[str, Any],
    name: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = options.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise CommandValidationError(f"参数 {name} 必须是整数。")
    if value < minimum or value > maximum:
        raise CommandValidationError(f"参数 {name} 必须在 {minimum} 到 {maximum} 之间。")
    return value


def _text(
    options: dict[str, Any],
    name: str,
    pattern: re.Pattern[str],
    *,
    default: str | None = None,
) -> str:
    value = options.get(name, default)
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise CommandValidationError(f"参数 {name} 格式非法。")
    return value


def _top_level_text(payload: dict[str, Any], name: str, *, default: str) -> str:
    value = payload.get(name, default)
    if not isinstance(value, str) or REASON_PATTERN.fullmatch(value) is None:
        raise CommandValidationError(f"字段 {name} 格式非法。")
    return value


def _service_list(value: Any, allowed: tuple[str, ...]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        raise CommandValidationError("services 必须是非空数组。")
    if len(value) > len(allowed):
        raise CommandValidationError("services 数量超出允许范围。")
    result: list[str] = []
    for service in value:
        if not isinstance(service, str) or service not in allowed:
            raise CommandValidationError(f"非法服务名称: {service!r}")
        if service in result:
            raise CommandValidationError(f"服务名称重复: {service}")
        result.append(service)
    return result
