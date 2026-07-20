# IM Deploy Console

本地 Docker 图形化部署控制台。Docker 容器只提供网页、任务编排、报告和登记产物下载；
Windows 宿主白名单代理负责执行 Docker、数据库、构建、测试、打包和远程发布。网页和
代理都会独立验证请求，不接受任意 Shell、可执行文件或路径。

## 启动

在项目根目录执行：

```bash
python scripts/imctl.py console up --build
```

命令会自动生成两个独立 Token、检查 Python 依赖、隐藏启动宿主代理并打开带 fragment
Token 的 <http://127.0.0.1:8099>。fragment 不会发送给服务器，Token 只存放在当前 tab。

```bash
python scripts/imctl.py console status
python scripts/imctl.py console logs -f
python scripts/imctl.py console down
```

可通过宿主环境变量修改端口：

```bash
DEPLOY_CONSOLE_PORT=18099 \
  python scripts/imctl.py console up --build
```

Token 文件位于 `build/runtime/secrets/`，由启动命令创建，不应复制到源码、报告或日志。

## 能力

- 概览、部署、交付、运维四页任务工作台；当前任务以全局抽屉展示，切页不丢失日志和进度。
- LOCAL 按服务定向重建，默认不选择任何服务，只清理和重建显式选中的 Compose 服务。
- local、SIT、prod profile 部署、停止、状态、服务重启和深度健康检查。
- 服务实时日志、CPU/内存指标、重启次数和镜像 digest。
- 完整构建、fast/full/SIT/release 门禁与 GO/NO-GO 报告。
- Android 通用签名 APK、Windows 签名 Inno Setup EXE、元数据和登记下载。
- 数据库检查、迁移、重置，以及加密备份、损坏检测、下载和受控恢复。
- commit/门禁/digest/校验和绑定的不可变发布、历史和应用回滚。
- 固定主机指纹、专用非 root 用户和命令白名单约束的单台 Linux 远程发布。
- 串行队列、超时、取消、进程树终止、SSE 断线续传及重启后的历史日志回放。
- 报告、产物、备份、发布和 7 天资源指标中心。

LOCAL 定向重建也可以通过 CLI 执行，服务必须显式给出；选择 MySQL 时还必须提供全局
`--yes`，并会删除业务库、导入 `init_all.sql`、重放全部迁移并重建最小权限账户：

```bash
python scripts/imctl.py --profile local dev --rebuild --services im-frontend
python scripts/imctl.py --profile local --yes dev --rebuild --services im-mysql im-api-server
```

未选择的依赖不会被隐式重建；依赖缺失或不健康时，命令会在清理前失败并提示需要补选
的服务。`all` 仅作为 CLI 的显式服务组使用。SIT 和 PROD 不开放定向重建。

## 安全边界

控制台只映射到 `127.0.0.1`，主进程使用非 root 用户，且不挂载 Docker socket 或完整
源码。除无敏感信息的 `/healthz` 和静态页面外，API 强制 Bearer Token；同时拒绝非
localhost Host、跨源请求、缺少同源标记的写请求、未知字段和未登记下载路径。

容器只挂载 `build/` 下必要的持久化目录。宿主代理使用独立 Token，并对来自控制台的
每个任务重新执行字段和命令白名单校验。数据库恢复、重置、清理、生产部署和回滚要求
精确确认短语并记录 operator/reason。生产密钥只从 `build/runtime/secrets/` 读取。

控制台仍是 localhost 单用户工具，不得将端口发布到局域网或公网。缺少正式门禁报告、
生产签名凭据、备份密钥或固定 SSH 目标时，`imctl diagnose` 和页面会显示“未就绪”。
