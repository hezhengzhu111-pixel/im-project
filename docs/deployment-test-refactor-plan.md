# 部署系统和测试系统重构方案

> 目标：从"参数驱动"改为"场景驱动"，减少用户需要理解的内部细节。

---

## 一、当前部署系统完整链路图

```
用户入口: python scripts/imctl.py <command> [options]
    │
    ├── imctl.py (thin entry)
    │   └── deploy_system.cli.main()
    │
    ├── CLI 层 (cli.py)
    │   ├── --profile (local|sit|prod|...)
    │   ├── --env-file
    │   ├── --yes / --verbose / --dry-run
    │   └── 子命令分发
    │
    ├── Profile 层 (profile.py)
    │   └── ProfileConfig: 12 个设置项
    │       ├── default_services
    │       ├── include_ai
    │       ├── docker_build / docker_pull
    │       ├── parallel_build / build_profile
    │       ├── auto_init_db / auto_migrate
    │       ├── health_timeout / wait_for_ready
    │       └── verbose / debug / generate_reports
    │
    ├── Runtime 层 (core.py + deploy_utils.py)
    │   ├── ensure_runtime() → prepare_runtime_files()
    │   │   ├── 确保目录结构
    │   │   ├── 生成 .env (从 .env.example 复制)
    │   │   └── 生成 docker-compose.generated.yml
    │   │       └── rewrite_compose_for_runtime()
    │   │           ├── 移除 im-db-migrate 服务 ⚠️
    │   │           ├── 重写 build context 路径
    │   │           └── 重写 volume mount 路径
    │   └── load_config() → DeploymentConfig
    │       ├── 读取 .env 文件
    │       ├── 验证 MYSQL_ROOT_PASSWORD / REDIS_PASSWORD
    │       └── 返回配置对象
    │
    ├── 中间件层 (middleware.py)
    │   ├── up_middleware() → compose up im-mysql im-redis im-files-init
    │   └── 等待健康检查
    │
    ├── 数据库层 (database.py)
    │   ├── ensure_database()
    │   │   ├── ensure_mysql_running()
    │   │   ├── 检查是否需要 bootstrap
    │   │   ├── import_sql() (如果需要)
    │   │   └── apply_pending_migrations()
    │   │       ├── 发现 migration 文件
    │   │       ├── 验证 checksum
    │   │       └── 通过 docker exec mysql 执行
    │   └── reset_database() / migrate_database() / check_database()
    │
    ├── 服务层 (services.py)
    │   ├── normalize_services() → 解析别名/组
    │   ├── up_services()
    │   │   ├── 配置动态 Redis URL
    │   │   ├── 加载镜像 (如果非 build)
    │   │   ├── compose up 应用服务
    │   │   └── 等待健康检查
    │   └── down/restart/status/logs
    │
    └── 构建层 (builder.py)
        ├── build_all()
        │   ├── 同步源码到 build/work/
        │   ├── build_rust()
        │   ├── build_spring_ai()
        │   ├── build_web() (含 WASM bridge)
        │   ├── build_desktop()
        │   └── build_docker_images()
        └── 写入 manifest.json
```

---

## 二、当前测试系统完整链路图

```
用户入口: python tests/test.py <command> [options]
    │
    ├── test.py (unified entry)
    │   ├── 20+ 命令选择
    │   ├── --api-base / --ws-base / --db-url / --redis-url
    │   ├── --operator / --json / --continue-on-error
    │   └── 源码污染检查 (前后各一次)
    │
    ├── 快速门控
    │   ├── pr-fast → gray_gate.py --mode pr-fast
    │   │   ├── rust_fast() → fmt/check/test/clippy
    │   │   ├── flutter_fast() → pub get/analyze/test
    │   │   └── manifest_fast() → manifest + known_failures
    │   └── main-full → gray_gate.py --mode main-full
    │       ├── pr-fast 全部内容
    │       ├── dependency_steps() → 启动 MySQL/Redis + 迁移
    │       └── integration tests + coverage gate
    │
    ├── 灰度门控
    │   ├── gray-release → gray_gate.py --mode gray-release
    │   │   ├── main-full 全部内容
    │   │   └── P1 SIT gate + Backend API SIT
    │   └── gray-signoff → gray_gate.py --mode gray-signoff
    │       ├── build-info / env-check / manifest
    │       ├── PR Fast / Coverage / Main Full
    │       ├── Gray Release / Frontend / Smoke
    │       └── 最终 GO/NO-GO 报告
    │
    ├── SIT 门控
    │   └── sit → p1_sit_gate.py
    │       ├── 检查先决条件 (docker/flutter/cargo/rustc)
    │       ├── ⚠️ 直接调用 docker compose up im-db-migrate (P0 冲突!)
    │       ├── 等待健康检查
    │       ├── ⚠️ 直接调用 docker compose run im-db-migrate (P0 冲突!)
    │       ├── 构建 Rust E2EE FFI
    │       ├── P0 门控 (pr-fast)
    │       ├── P1 脚本 (opk/multidevice/group/db-scan)
    │       └── 写入 summary
    │
    ├── 专项测试
    │   ├── rust → fmt/check/test + clippy per package
    │   ├── flutter → pub get/analyze/test per target
    │   ├── e2ee-rust → e2ee crates 专项
    │   ├── rust-bridge → flutter bridge 专项
    │   └── coverage → coverage gate
    │
    └── 领域测试
        └── auth/user/message/social/.../domains
            └── tests/domains/{domain}/runner.py --base-url ...
```

---

## 三、当前参数来源清单

### CLI 参数 (imctl.py)

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--profile` | choice | local | 部署配置文件 |
| `--env-file` | path | build/runtime/env/local.env | 环境变量文件 |
| `--yes` | flag | false | 自动确认 |
| `--verbose` | flag | false | 详细输出 |
| `--dry-run` | flag | false | 仅显示操作 |
| `up --all` | flag | false | 重新部署全部 |
| `up --server` | flag | false | 仅应用服务 |
| `up --no-build` | flag | false | 不重新构建 |
| `build --clean` | flag | false | 构建前清理 |
| `build --docker-only` | flag | false | 仅 Docker |
| `build --package-images` | flag | false | 打包镜像 |
| `logs --tail` | int | 100 | 日志行数 |
| `logs -f` | flag | false | 实时跟踪 |

### 环境变量 (.env.example, 101 行)

| 类别 | 变量 | 说明 |
|------|------|------|
| **用户必须填写** | MYSQL_ROOT_PASSWORD | MySQL 密码 |
| | REDIS_PASSWORD | Redis 密码 |
| | JWT_SECRET | JWT 密钥 |
| | AUTH_REFRESH_SECRET | 刷新密钥 |
| | IM_INTERNAL_SECRET | 内部密钥 |
| | IM_GATEWAY_AUTH_SECRET | 网关密钥 |
| **自动生成/默认** | MYSQL_PORT=3306 | MySQL 端口 |
| | REDIS_PORT=6379 | Redis 端口 |
| | GATEWAY_PORT=8082 | API 端口 |
| | IM_SERVER_PORT=8083 | IM 端口 |
| | FRONTEND_PORT=8080 | 前端端口 |
| | GLOBAL_DOCKER_NETWORK | Docker 网络 |
| **高级调优** | IM_PRIVATE_HOT_SHARDS | 热分片数 |
| | IM_GROUP_HOT_SHARDS | 群热分片数 |
| | AUTH_WS_TICKET_TTL_SECONDS | 票据 TTL |
| | IM_EVENT_STREAM_* | 事件流配置 |
| | IM_PUBLISHER_* | 发布者配置 |
| | IM_WRITER_* | 写入者配置 |
| | IM_FILE_*_MAX_SIZE | 文件大小限制 |
| **AI 配置** | IM_AI_ENABLED | AI 开关 |
| | IM_AI_SPRING_URL | AI 服务 URL |
| | IM_AI_* | AI 各项配置 |
| **前端 Vite** | VITE_APP_ENV | 前端环境 |
| | VITE_API_BASE_URL | API 基础路径 |
| | VITE_GATEWAY_HOST | 网关主机 |
| | VITE_GATEWAY_PORT | 网关端口 |
| **测试默认** | IM_API_BASE | API 测试 URL |
| | IM_MYSQL_CONTAINER | MySQL 容器名 |
| | IM_REDIS_CONTAINER | Redis 容器名 |

### Profile 参数 (ProfileConfig)

| 参数 | 类型 | local默认 | 说明 |
|------|------|-----------|------|
| default_services | list | [mysql8,redis,...] | 默认服务 |
| include_ai | bool | false | 启用 AI |
| docker_build | bool | false | Docker 构建 |
| docker_pull | bool | false | 拉取镜像 |
| parallel_build | bool | true | 并行构建 |
| build_profile | str | debug | 构建配置 |
| auto_init_db | bool | true | 自动初始化 DB |
| auto_migrate | bool | true | 自动迁移 |
| health_timeout | int | 180 | 健康检查超时 |
| wait_for_ready | bool | true | 等待就绪 |
| verbose | bool | false | 详细输出 |
| debug | bool | false | 调试模式 |
| generate_reports | bool | false | 生成报告 |

### 测试参数 (test.py)

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--api-base` | url | http://localhost:8082 | API URL |
| `--ws-base` | url | "" | WebSocket URL |
| `--db-url` | url | "" | 数据库 URL |
| `--redis-url` | url | "" | Redis URL |
| `--operator` | str | USER | 操作者 |
| `--json` | flag | false | JSON 输出 |
| `--continue-on-error` | flag | false | 继续执行 |
| `--env` | str | local-gray | 灰度环境名 |

### SIT 参数 (p1_sit_gate.py)

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `--base-url` | url | http://localhost:8082 | API URL |
| `--db-url` | url | mysql://root:root123@... | ⚠️ 硬编码! |
| `--compose-file` | path | build/runtime/compose/... | Compose 文件 |
| `--artifact-dir` | path | build/reports/test/p1-sit/... | 产物目录 |
| `--skip-compose` | flag | false | 跳过 compose |
| `--skip-p0-gate` | flag | false | 跳过 P0 |
| `--health-timeout` | int | 180 | 健康超时 |
| `--allow-pending` | flag | false | 允许待定 |

### GitHub Actions 参数 (gray-release-gate.yml)

| 输入 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| environment_name | string | local-gray | 环境名 |
| api_base_url | string | http://localhost:8082 | API URL |
| web_base_url | string | "" | Web URL |
| ws_base_url | string | "" | WS URL |
| db_url | string | mysql://root:root123@... | ⚠️ 硬编码! |
| redis_url | string | "" | Redis URL |
| run_sit | boolean | true | 运行 SIT |
| run_env_check | boolean | true | 环境检查 |
| run_smoke | boolean | true | 冒烟测试 |
| run_frontend_build | boolean | true | 前端构建 |
| upload_artifacts | boolean | true | 上传产物 |
| operator | string | github.actor | 操作者 |

---

## 四、参数保留/隐藏/删除分析

### 应保留（用户必须理解）

| 参数 | 理由 |
|------|------|
| `dev` / `sit` / `test` | 场景入口，用户核心心智模型 |
| `test fast` / `full` / `sit` / `release` | 测试级别，清晰的递进关系 |
| `status` / `logs <service>` | 日常运维必需 |
| `--yes` | 危险操作确认 |
| `--profile` | 仅在 advanced 模式下暴露 |

### 应隐藏（系统自动推导）

| 参数 | 推导方式 |
|------|----------|
| `--env-file` | 从 profile 自动选择 |
| `--verbose` | dev 模式默认开启 |
| `--dry-run` | 仅开发者调试用 |
| `--api-base` / `--ws-base` | 从 RuntimeContext 自动推导 |
| `--db-url` / `--redis-url` | 从 RuntimeContext 自动推导 |
| `--compose-file` | 从 RuntimeContext 自动推导 |
| `--skip-compose` / `--skip-p0-gate` | 移入 advanced 模式 |
| `--allow-pending` | 仅 advanced/debug 模式 |

### 应删除（不必要的暴露）

| 参数 | 理由 |
|------|------|
| `up --all` / `--server` | 用 `dev` / `sit` 场景替代 |
| `build --docker-only` | 用 profile 配置替代 |
| `build --package-images` | 用 profile 配置替代 |
| `--operator` | 从系统 USER 环境变量获取 |
| `--json` | 用 profile 配置替代 |
| `--continue-on-error` | 仅 advanced 模式 |
| `--health-timeout` | 用 profile 配置替代 |

---

## 五、改造任务优先级

### P0：修复不一致和明显错误

1. **修复 im-db-migrate 冲突**
   - `tests/sit/p1_sit_gate.py:337-345` — 移除直接调用 `docker compose up im-db-migrate`
   - `tests/sit/p1_sit_gate.py:349-358` — 移除直接调用 `docker compose run im-db-migrate`
   - 改为调用 `python scripts/imctl.py db migrate` 或使用 RuntimeContext

2. **移除 root123 默认 DB URL**
   - `tests/sit/p1_sit_gate.py:294-298` — 移除硬编码默认值
   - `tests/gates/gray_gate.py:525-531` — 移除硬编码默认值
   - `.github/workflows/gray-release-gate.yml:27` — 移除硬编码默认值
   - 改为从 RuntimeContext 自动推导

3. **修复 gray_gate.py 旧引用**
   - `tests/gates/gray_gate.py:64-84` — `_ensure_runtime_compose()` 直接调用 `deploy_utils.prepare_runtime_files()`
   - 虽然能工作，但应统一通过 imctl.py 入口

4. **统一 runtime compose 生成入口**
   - 所有需要 compose 的地方都通过 RuntimeContext 获取

5. **SIT 测试不再直接管理 compose 迁移**
   - `p1_sit_gate.py` 改为调用部署系统提供的统一能力

### P1：新增简单入口

1. **新增 `imctl dev`** — 本地开发完整流程
2. **新增 `imctl sit`** — SIT 环境部署并验收
3. **新增 `imctl test fast/full/sit/release`** — 测试入口
4. **保留旧命令作为兼容入口** — 但从 help 的常用命令中隐藏
5. **高级命令放到 `advanced` 下** — `advanced db reset --yes`

### P2：收敛配置

1. **精简 .env.example** — 拆分为三层
2. **自动生成密钥和默认端口**
3. **拆分 .env / .env.generated / .env.advanced**
4. **profile 真正成为场景配置**

### P3：收敛 CI

1. **精简 gray-release-gate.yml** — 压缩 inputs
2. **workflow 只调用 `imctl test release`**
3. **workflow inputs 压缩为 profile / run_level / upload_artifacts**
4. **final report 由脚本统一生成**

---

## 六、推荐的新 CLI 设计

```
python scripts/imctl.py <场景> [选项]

场景命令:
  dev                    本地开发完整流程
    --rebuild            强制重新构建
    --no-ai              不启动 AI 服务

  sit                    SIT 环境部署并验收
    --rebuild            强制重新构建
    --no-ai              不启动 AI 服务

  test <级别>            运行测试
    fast                 快速门控 (Rust fmt/check/test + Flutter analyze/test + manifest)
    full                 完整门控 (fast + integration + coverage)
    sit                  SIT 门控 (deploy + smoke/backend/e2ee + report)
    release              发布门控 (full + sit + GO/NO-GO report)

  status                 查看服务状态
  logs <服务> [--tail N] [-f]  查看服务日志
  down                   停止所有服务

高级命令 (需要 --yes 确认):
  advanced db check      检查数据库状态
  advanced db migrate    执行数据库迁移
  advanced db reset --yes  重置数据库
  advanced clean <目标> --yes  清理构建产物
  advanced build [--clean] [--docker-only] [--package-images]  高级构建
  advanced doctor        环境检查

选项:
  --profile <name>       部署配置 (默认: local)
  --yes                  自动确认危险操作
  --verbose              详细输出
  --dry-run              仅显示操作

服务别名:
  api / api-server / gateway  → im-api-server
  im / im-server / chat       → im-server
  frontend / web              → im-frontend
  ai / spring-ai              → im-spring-ai
  admin / admin-server        → im-admin-server

服务组:
  all       → 所有服务
  default   → 默认服务 (不含 AI)
  backend   → im-server + im-api-server + im-admin-server
  core      → im-server + im-api-server
```

---

## 七、RuntimeContext 设计

```python
@dataclass(frozen=True)
class RuntimeContext:
    """统一的运行时上下文，供部署系统和测试系统共同使用。"""

    # 基础配置
    profile: str                    # local / sit / prod
    env_file: Path                  # 运行时环境变量文件
    compose_file: Path              # 生成的 compose 文件
    project_name: str               # Docker Compose 项目名
    project_dir: Path               # 项目根目录

    # 服务 URL (自动推导)
    api_base: str                   # http://localhost:8082
    ws_base: str                    # ws://localhost:8083
    web_base: str                   # http://localhost:8080
    admin_base: str                 # http://localhost:8081

    # 数据库/缓存 (自动推导)
    db_url: str                     # mysql://root:***@127.0.0.1:3306/service_message_service_db
    redis_url: str                  # redis://default:***@127.0.0.1:6379/0
    mysql_root_password: str        # 从环境变量获取
    redis_password: str             # 从环境变量获取

    # 路径
    report_dir: Path                # build/reports/
    runtime_dir: Path               # build/runtime/
    work_dir: Path                  # build/work/
    dist_dir: Path                  # build/dist/

    # 服务配置
    enabled_services: list[str]     # 当前启用的服务列表
    include_ai: bool                # 是否包含 AI 服务
    docker_build: bool              # 是否 Docker 构建
    docker_pull: bool               # 是否拉取镜像
    auto_init_db: bool              # 是否自动初始化数据库
    auto_migrate: bool              # 是否自动迁移
    health_timeout: int             # 健康检查超时
    wait_for_ready: bool            # 是否等待就绪

    # 构建配置
    build_profile: str              # debug / release
    parallel_build: bool            # 是否并行构建

    # 网络
    network_name: str               # Docker 网络名

    @classmethod
    def create(cls, profile: str = "local", env_file: Path | None = None) -> RuntimeContext:
        """从 profile 和环境变量创建 RuntimeContext。"""
        # 1. 加载 profile
        profile_config = load_profile(profile)

        # 2. 准备运行时文件
        prepare_runtime_files(env_file=env_file)

        # 3. 加载环境变量
        load_env_file(env_file or DEFAULT_RUNTIME_ENV_FILE)

        # 4. 自动推导 URL
        mysql_port = os.getenv("MYSQL_PORT", "3306")
        redis_port = os.getenv("REDIS_PORT", "6379")
        gateway_port = os.getenv("GATEWAY_PORT", "8082")
        im_server_port = os.getenv("IM_SERVER_PORT", "8083")
        frontend_port = os.getenv("FRONTEND_PORT", "8080")

        mysql_password = os.getenv("MYSQL_ROOT_PASSWORD")
        redis_password = os.getenv("REDIS_PASSWORD")

        api_base = f"http://localhost:{gateway_port}"
        ws_base = f"ws://localhost:{im_server_port}"
        web_base = f"http://localhost:{frontend_port}"
        db_url = f"mysql://root:{mysql_password}@127.0.0.1:{mysql_port}/service_message_service_db"
        redis_url = f"redis://default:{redis_password}@127.0.0.1:{redis_port}/0"

        # 5. 构建服务列表
        services = normalize_services(
            profile_config.default_services,
            include_ai=profile_config.include_ai,
        )

        return cls(
            profile=profile,
            env_file=env_file or DEFAULT_RUNTIME_ENV_FILE,
            compose_file=GENERATED_COMPOSE_FILE,
            project_name=os.getenv("COMPOSE_PROJECT_NAME", "sit"),
            project_dir=PROJECT_ROOT,
            api_base=api_base,
            ws_base=ws_base,
            web_base=web_base,
            admin_base=f"http://localhost:8081",
            db_url=db_url,
            redis_url=redis_url,
            mysql_root_password=mysql_password,
            redis_password=redis_password,
            report_dir=PROJECT_ROOT / "build" / "reports",
            runtime_dir=RUNTIME_DIR,
            work_dir=WORK_DIR,
            dist_dir=DIST_DIR,
            enabled_services=services,
            include_ai=profile_config.include_ai,
            docker_build=profile_config.docker_build,
            docker_pull=profile_config.docker_pull,
            auto_init_db=profile_config.auto_init_db,
            auto_migrate=profile_config.auto_migrate,
            health_timeout=profile_config.health_timeout,
            wait_for_ready=profile_config.wait_for_ready,
            build_profile=profile_config.build_profile,
            parallel_build=profile_config.parallel_build,
            network_name=os.getenv("GLOBAL_DOCKER_NETWORK", "im-sit-network"),
        )
```

---

## 八、需要修改的文件列表

| 文件 | 修改类型 | 说明 |
|------|----------|------|
| `scripts/deploy_system/context.py` | **新增** | RuntimeContext 实现 |
| `scripts/deploy_system/cli.py` | **重构** | 新增 dev/sit/test 命令，隐藏旧命令 |
| `scripts/deploy_system/core.py` | **修改** | 使用 RuntimeContext |
| `scripts/deploy_system/database.py` | **修改** | 使用 RuntimeContext |
| `scripts/deploy_system/services.py` | **修改** | 使用 RuntimeContext |
| `scripts/deploy_system/middleware.py` | **修改** | 使用 RuntimeContext |
| `scripts/deploy_system/builder.py` | **修改** | 使用 RuntimeContext |
| `scripts/deploy_utils.py` | **修改** | 添加 RuntimeContext 支持 |
| `tests/test.py` | **重构** | 新增 test fast/full/sit/release |
| `tests/sit/p1_sit_gate.py` | **修复** | 移除 im-db-migrate 直接调用 |
| `tests/gates/gray_gate.py` | **修复** | 移除 root123 硬编码 |
| `.github/workflows/gray-release-gate.yml` | **精简** | 压缩 inputs |
| `.env.example` | **拆分** | 分为三层配置 |

---

## 九、每个文件的具体修改建议

### 1. `scripts/deploy_system/context.py` (新增)

- 实现 RuntimeContext 数据类
- 实现 `create()` 工厂方法
- 自动推导所有 URL
- 提供 `db_url`、`redis_url`、`api_base` 等属性

### 2. `scripts/deploy_system/cli.py` (重构)

- 新增 `dev` 命令：调用 `ensure_runtime()` → `up_middleware()` → `ensure_database()` → `up_services()`
- 新增 `sit` 命令：调用 `ensure_runtime()` → `build_all()` → `up_middleware()` → `ensure_database()` → `up_services()` → 运行测试
- 新增 `test` 命令：分发到 fast/full/sit/release
- 保留旧命令但从 help 中隐藏
- 新增 `advanced` 子命令组

### 3. `tests/sit/p1_sit_gate.py` (修复)

- 移除 `compose_cmd()` 函数
- 移除 `--compose-file` 参数
- 移除 `--skip-compose` 参数
- 移除 `--skip-p0-gate` 参数
- 移除 `--allow-pending` 参数
- 移除直接调用 `docker compose up im-db-migrate`
- 移除直接调用 `docker compose run im-db-migrate`
- 改为：
  - 使用 RuntimeContext 获取 db_url
  - 调用 `python scripts/imctl.py db migrate` 执行迁移
  - 或者直接使用 `database.apply_pending_migrations()`

### 4. `tests/gates/gray_gate.py` (修复)

- 移除 `--db-url` 参数的 root123 默认值
- 改为从 RuntimeContext 自动推导
- 移除 `_ensure_runtime_compose()` 中的直接 deploy_utils 调用
- 改为通过 imctl.py 入口

### 5. `.github/workflows/gray-release-gate.yml` (精简)

- 移除 `db_url` 输入（自动推导）
- 移除 `redis_url` 输入（自动推导）
- 移除 `run_sit` / `run_env_check` / `run_smoke` / `run_frontend_build` 输入
- 改为：
  ```yaml
  inputs:
    profile:
      description: 部署配置
      type: choice
      options: [local, sit, prod]
      default: sit
    run_level:
      description: 测试级别
      type: choice
      options: [fast, full, sit, release]
      default: release
    upload_artifacts:
      description: 上传产物
      type: boolean
      default: true
  ```
- 工作流步骤简化为：
  ```yaml
  - name: Run release gate
    run: python scripts/imctl.py test ${{ inputs.run_level }} --profile ${{ inputs.profile }}
  ```

### 6. `.env.example` (拆分)

分为三个文件：
- `.env.example` — 用户必须填写的最小配置（密码、密钥）
- `.env.generated` — 自动生成的配置（端口、URL）
- `.env.advanced` — 高级调优配置（热分片、事件流等）

---

## 十、P0+P1 最小可用版本

### P0 修复 (5 个文件)

1. `scripts/deploy_system/context.py` — 新增 RuntimeContext
2. `tests/sit/p1_sit_gate.py` — 修复 im-db-migrate 冲突
3. `tests/gates/gray_gate.py` — 移除 root123 硬编码
4. `.github/workflows/gray-release-gate.yml` — 移除 root123 硬编码
5. `scripts/deploy_system/cli.py` — 添加 RuntimeContext 集成

### P1 新增 (2 个文件)

1. `scripts/deploy_system/cli.py` — 新增 dev/sit/test 命令
2. `tests/test.py` — 新增 test fast/full/sit/release 命令

### 实现顺序

1. 先实现 RuntimeContext (context.py)
2. 修改 cli.py 集成 RuntimeContext
3. 修改 p1_sit_gate.py 使用 RuntimeContext
4. 修改 gray_gate.py 使用 RuntimeContext
5. 修改 gray-release-gate.yml 精简 inputs
6. 新增 dev/sit/test 命令
7. 测试验证
