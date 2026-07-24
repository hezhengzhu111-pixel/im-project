# 部署

部署系统已收敛为一个统一入口：

```sh
python scripts/imctl.py <command> [options]
```

## 常用命令

| 命令 | 说明 |
|---|---|
| `python scripts/imctl.py up` | 完整部署：启动服务、数据库、执行迁移 |
| `python scripts/imctl.py build` | 增量构建所有组件 |
| `python scripts/imctl.py down` | 停止所有服务 |
| `python scripts/imctl.py restart` | 重启服务 |
| `python scripts/imctl.py status` | 查看服务状态 |
| `python scripts/imctl.py logs <service>` | 查看服务日志 |
| `python scripts/imctl.py db reset --yes` | 重置数据库 |
| `python scripts/imctl.py db check` | 检查数据库状态 |
| `python scripts/imctl.py clean all` | 清理所有构建产物 |
| `python scripts/imctl.py console up --build` | 构建并启动本地图形化部署控制台 |

## 图形化部署控制台

部署脚本提供一个运行在 Docker 中的本地 Web 控制平面：

```sh
python scripts/imctl.py console up --build
```

启动命令会生成独立的控制台/宿主代理 Token、检查 Python 依赖、隐藏启动 Windows
宿主白名单代理，再启动非 root 的 Web 容器。浏览器会打开带 URL fragment Token 的
`http://127.0.0.1:8099`；fragment 不会发送到服务器，页面只将 Token 保存在当前 tab。

页面支持 local/SIT/prod 部署，服务深度健康、CPU/内存/网络/Block I/O、宿主与 Docker
磁盘占用、重启次数、镜像 digest，任务与服务游标续传实时日志，构建和发布门禁，数据库迁移/重置，备份校验/恢复，Android/Windows
打包下载，不可变生产发布/回滚以及单台 Linux 目标的白名单远程操作。

首页采样频率可选 `1 / 2 / 5 / 10 / 30` 秒或暂停，默认 2 秒；Docker 存储统计独立缓存
30 秒，不阻塞任务执行、服务日志或快速资源采样。LOCAL 完整部署默认复用现有镜像，
需要重新编译全部启用应用服务时使用：

```sh
python scripts/imctl.py --profile local dev --build
```

SIT 始终重新构建 release，PROD 禁止现场编译并只允许不可变镜像。远程日志可持续跟踪，
取消控制台任务会终止对应 SSH 进程树：

```sh
python scripts/imctl.py remote logs im-api-server --tail 200 --follow
```

```sh
python scripts/imctl.py console status
python scripts/imctl.py console logs -f
python scripts/imctl.py console down
```

控制台只绑定 loopback，不挂载源码或 Docker socket，只能读写 `build/` 中明确登记的
日志、报告、任务和下载目录。容器只负责网页与任务编排；所有 Docker、构建、数据库和
部署操作都由宿主代理重新校验白名单后直接调用 `scripts/imctl.py`，不接受任意 Shell、
路径或可执行文件。除 `/healthz` 和静态页面外，API 强制 Bearer Token、Host、Origin
和同源请求标记；数据库恢复、重置、清理及发布/回滚要求精确二次确认短语。

生产签名、备份加密和 SSH 文件只允许存放在 `build/runtime/secrets/`，不会进入 Git、
API 响应或任务日志。缺少生产凭据或当前 commit 的正式门禁证据时，诊断和页面必须显示
“未就绪”，并阻止生产发布。

详细说明见 `deploy/console/README.md`。

## 客户端、备份与发布命令

```sh
# 先在 build/runtime/env/<profile>.env 设置 IM_CLIENT_API_BASE_URL（HTTPS）、
# IM_CLIENT_WS_BASE_URL（WSS）和 IM_CLIENT_ENDPOINT_ID。
# 正式签名包还需 build/runtime/secrets 中的凭据。
python scripts/imctl.py package android
python scripts/imctl.py --profile prod package desktop

# 测试证书验收；install-test 需要连接的 Android 设备，或在 build/runtime 内安装 Windows 客户端
python scripts/imctl.py package android --test-signing --install-test
python scripts/imctl.py --profile sit package desktop --test-signing --install-test

# 仅在专用交互式 Windows runner 上运行真实商业 UI 门禁
python tests/test.py web-windows-e2e

python scripts/imctl.py --profile prod backup create --reason pre-release
python scripts/imctl.py --profile prod backup verify <backup-id>
python scripts/imctl.py --profile prod backup restore <backup-id> --yes

python scripts/imctl.py --profile prod release prepare
# Production release preparation requires current-commit clean reports from
# deploy-console, manifest, pr-fast, full, sit, and the final release GO/NO-GO gate.
python scripts/imctl.py --profile prod release deploy <release-id> --yes
python scripts/imctl.py --profile prod release rollback <release-id> --yes
python scripts/imctl.py --profile prod release history

python scripts/imctl.py remote check
python scripts/imctl.py remote status
python scripts/imctl.py remote logs im-api-server --tail 200
python scripts/imctl.py remote deploy <release-id> --yes
python scripts/imctl.py remote rollback <release-id> --yes
python scripts/imctl.py diagnose
```

`web-windows-e2e` 要求 production-signed installer 元数据、HTTPS/WSS SIT、固定版
Playwright、Appium/NovaWindows 和一次性测试账号；缺失任一项都会失败，不会降级为
API 模拟或 SKIP。required-check 定义见
`.github/workflows/commercial-candidate-gate.yml`。真实签名材料必须由 runner/CI 密钥
边界预置，不能提交到仓库。

该门禁使用两个相互隔离的浏览器上下文，并在同一个正式 Windows 客户端中依次建立
用户 A、用户 B 的账号命名空间和稳定设备身份。消息测试开始前，UI 必须分别显示每个
账号的 Web + Windows 两个活跃 E2EE 设备；随后验证双方的 own-device envelope、
账号切换隔离和重登录历史。因此报告代表四个逻辑设备，不把两个 API client 或同一个
全局密钥库伪装成四设备证据。

完整 runner 准备清单见 `tests/e2e/README.md`。

## 配置文件系统

所有部署行为都通过配置文件控制，而不是命令行参数。

配置文件位于：`deploy/profiles/`

| Profile | 说明 |
|---|---|
| `local` | 本地开发环境（默认） |
| `sit` | SIT 测试环境 |
| `prod` | 生产环境 |

切换配置文件：

```sh
python scripts/imctl.py --profile sit up
python scripts/imctl.py --profile prod build
```

## 允许的命令行参数

只保留以下少量必要参数：

| 参数 | 说明 |
|---|---|
| `--profile` | 选择部署配置（local/sit/prod） |
| `--yes` | 自动确认危险操作 |
| `--verbose` | 输出详细信息 |
| `--dry-run` | 显示将要执行的操作，不实际执行 |
| `--env-file` | 指定环境文件 |

其他所有行为（如跳过数据库、跳过中间件、强制重建等）都应该在 profile 配置文件中设置，不作为命令行参数。

## 最小依赖环境

`python scripts/imctl.py up` 只需要宿主机具备以下工具即可完整部署核心服务：

- `python3`（≥ 3.10）
- `pip3` 或系统包管理器（用于安装 PyYAML）
- `docker` 引擎
- `docker compose` 插件（推荐）或独立的 `docker-compose`

不需要在宿主机安装 Rust、Flutter、Node.js、Maven 或 MySQL 客户端，所有编译和数据库操作都在容器内完成。

首次在干净的 Linux 服务器上部署：

```sh
# 1. 安装 Python 依赖（PyYAML 是唯一的非标准库依赖）
pip3 install -r scripts/requirements.txt

# 2. 检查环境是否就绪
python scripts/imctl.py doctor

# 3. 启动完整栈
python scripts/imctl.py up
```

> 注意：默认 `local` profile 会在容器内在线构建业务镜像，因此服务器需要能够拉取 Docker 基础镜像以及访问 crates.io、Maven Central、pub.dev 等依赖仓库。如果服务器处于离线环境，请在联网机器上执行 `python scripts/imctl.py build` 生成镜像 tar，拷贝到服务器后使用 `docker load` 加载，并关闭 profile 中的 `build.docker`。

## 部署流程

### 本地开发环境

前端默认暴露在主机 `8080` 端口（由 `FRONTEND_PORT` 控制）。启动后访问：

- 前端：`http://localhost:8080`
- API：`http://localhost:8082`

如果需要本地 HTTPS，可以手动启动 `im-nginx` 服务（远程部署会自动启动）。

首次启动：

```sh
python scripts/imctl.py up
```

该命令会自动完成：
1. 准备 runtime 环境文件
2. 启动中间件（MySQL、Redis 等）
3. 初始化数据库并执行迁移
4. 启动应用服务
5. 等待服务就绪

日常启动：

```sh
python scripts/imctl.py up
```

### 测试环境

```sh
python scripts/imctl.py --profile sit up
```

重新部署中间件和应用服务：

```sh
python scripts/imctl.py --profile sit up --all
```

只部署应用服务，不处理中间件和数据库：

```sh
python scripts/imctl.py --profile sit up --server
```

### 生产环境

```sh
python scripts/imctl.py --profile prod build
python scripts/imctl.py --profile prod up
```

## 数据库管理

### 检查数据库状态

```sh
python scripts/imctl.py db check
```

### 重置数据库

```sh
python scripts/imctl.py db reset --yes
```

### 执行迁移

```sh
python scripts/imctl.py db migrate
```

## 构建

### 增量构建

```sh
python scripts/imctl.py build
```

### 清理后构建

```sh
python scripts/imctl.py build --clean
```

### 预览构建

```sh
python scripts/imctl.py build --dry-run
```

## 清理

### 清理所有构建产物

```sh
python scripts/imctl.py clean all --yes
```

### 清理特定目录

```sh
python scripts/imctl.py clean runtime --yes
python scripts/imctl.py clean cache
python scripts/imctl.py clean logs
```

### 清理源码污染

```sh
python scripts/imctl.py clean source-pollution
```

## 环境检查

```sh
python scripts/imctl.py doctor
```

## 目录结构说明

所有编译产物、中间文件、缓存、运行时文件都在 `build/` 目录下：

```
build/
├── cache/          # Rust、Dart、Maven 缓存
├── dist/           # 编译产物
├── logs/           # 运行时日志
├── reports/        # 构建报告
├── runtime/        # 运行时配置和数据
│   ├── compose/    # 生成的 Docker Compose 文件
│   ├── env/        # 环境配置文件
│   ├── mysql/      # MySQL 数据
│   ├── redis/      # Redis 数据
│   └── files/      # 文件存储
└── work/           # 构建工作目录
```

源码目录绝不应该出现 `target/`、`.dart_tool/`、`node_modules/` 等编译产物。

在 Linux 服务器上，MySQL/Redis 数据按上表绑定到 `build/runtime/`。在 Windows Docker Desktop 上，InnoDB 与 Redis AOF 无法可靠地在大小写不敏感的 NTFS bind mount 上初始化，因此 `imctl` 会改用当前 Compose 项目名下的 Docker-managed Linux volumes；`python scripts/imctl.py clean runtime --yes` 仍会随 Compose 生命周期删除这些数据卷。

每个 profile 默认使用独立网络（例如 `sit-im-network`），避免不同环境中同名的 `im-redis`、`im-server` 被 Docker DNS 混合解析。只有确实需要跨项目发现服务时，才应显式设置 `GLOBAL_DOCKER_NETWORK`，并确保共享网络中不存在重复服务别名。

## Profile 配置文件

配置文件位于 `scripts/deploy/profiles/` 目录下，格式为 YAML：

```yaml
# 本地开发环境配置
profile: local

# 服务配置
services:
  default:
    - im-server
    - im-api-server
    - im-frontend
    - im-admin-server

  include_ai: false

# 构建配置
build:
  docker: true
  pull: false
  parallel: true
  profile: debug

# 数据库配置
database:
  auto_init: true
  auto_migrate: true

# 健康检查
health:
  timeout: 180
  wait: true
```

## 常见问题

### 提示 `PyYAML is required`

`scripts/imctl.py` 唯一依赖的非标准库是 PyYAML，安装后即可：

```sh
pip3 install -r scripts/requirements.txt
```

### 提示 `Docker Compose was not found`

现代 Docker 安装通常会自带 `docker compose` 插件。如果缺失，请安装：

```sh
# Debian/Ubuntu
apt-get install -y docker-compose-plugin

# 或使用独立二进制
curl -L "https://github.com/docker/compose/releases/latest/download/docker-compose-$(uname -s)-$(uname -m)" \
  -o /usr/local/bin/docker-compose
chmod +x /usr/local/bin/docker-compose
```

### 数据库重装后需要重新初始化

如果 runtime MySQL 数据目录被清空，只需运行：

```sh
python scripts/imctl.py db reset --yes
```

### 源码目录出现编译产物

检查并清理：

```sh
python scripts/imctl.py clean source-pollution
```

### 查看服务日志

```sh
python scripts/imctl.py logs im-service
python scripts/imctl.py logs im-gateway --tail 200
python scripts/imctl.py logs im-service -f  # 实时跟踪
```
