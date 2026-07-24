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
使用 `--build` 更新 Web 控制台时也会安全重启宿主 runner，避免前后端版本不一致。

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
- 首页服务摘要使用健康环图和由服务元数据生成的分层依赖拓扑；Redis 分片默认聚合，节点
  实时显示 CPU、内存与上游异常，点击可直接进入对应服务日志。
- LOCAL 按服务定向重建，默认不选择任何服务，只清理和重建显式选中的 Compose 服务。
- local、SIT、prod profile 部署、停止、状态、服务重启和深度健康检查。
- 任务输出以不超过 100ms 的批次实时推送；任务 SSE 提供事件序号、5 秒心跳、断线退避
  和按游标续传，完整历史从持久化日志分页回放。
- 服务实时日志支持初始 tail、暂停显示、自动滚动、文件游标和容器切换；容器重建后自动
  接管新容器日志，不重复回放已消费内容。
- 首页按 `1 / 2 / 5 / 10 / 30` 秒采集 Docker Engine、宿主磁盘、Docker 存储以及每个容器
  的 CPU、内存、网络、Block I/O、PID、重启次数、端口、镜像 digest 与深度健康延迟；
  “暂停”只暂停当前页面，Docker 存储使用独立的 30 秒慢速缓存。
- 完整构建、fast/full/SIT/release 门禁与 GO/NO-GO 报告。
- Android 通用签名 APK、Windows 签名 Inno Setup EXE、元数据和登记下载。
- 数据库检查、迁移、重置，以及加密备份、损坏检测、下载和受控恢复。
- commit/门禁/digest/校验和绑定的不可变发布、历史和应用回滚。
- 固定主机指纹、专用非 root 用户和命令白名单约束的单台 Linux 远程发布。
- 串行队列、超时、取消、进程树终止、SSE 断线续传及重启后的历史日志回放。
- 所有任务在入队时生成完整流水线；阶段和子任务只展示脚本上报的真实状态、可计数进度、
  耗时与阶段日志，不使用超时时间估算百分比。失败与取消不会把未执行步骤伪装成已完成。
- 报告、产物、备份、发布和 7 天资源指标中心。

LOCAL 定向重建也可以通过 CLI 执行，服务必须显式给出；选择 MySQL 时还必须提供全局
`--yes`，并会删除业务库、导入 `init_all.sql`、重放全部迁移并重建最小权限账户：

```bash
python scripts/imctl.py --profile local dev --rebuild --services im-frontend
python scripts/imctl.py --profile local --yes dev --rebuild --services im-mysql im-api-server
python scripts/imctl.py --profile local dev --build
python scripts/imctl.py remote logs im-api-server --tail 200 --follow
```

未选择的依赖不会被隐式重建；依赖缺失或不健康时，命令会在清理前失败并提示需要补选
的服务。`all` 仅作为 CLI 的显式服务组使用。SIT 和 PROD 不开放定向重建。

完整部署的编译策略与定向重建相互独立：LOCAL 默认快速复用现有镜像，可在页面勾选
“重新编译应用服务”或使用 `dev --build`；SIT 始终重新生成本次 release 镜像；PROD
拒绝现场编译，只启动门禁通过且 digest 固定的不可变发布镜像。

## 实时接口

- `GET /api/telemetry?profile=<profile>`：当前 Docker、宿主磁盘、存储和服务指标快照。
- `GET /api/telemetry/events?profile=<profile>&after=<sequence>`：指标 SSE 增量流。
- `GET/PUT /api/settings`：读取或设置全局采样间隔，只接受 `1/2/5/10/30`。
- `GET /api/service-logs?...&tail=<n>&after=<cursor>`：服务日志 tail 与游标续传。
- `GET /api/jobs/<id>/events?after=<sequence>`：任务日志与状态 SSE。
- `POST /api/runner/jobs/<id>/progress`：宿主 runner 上报受模板和状态机约束的阶段/子任务事件。

`/api/catalog` 的 `serviceTopology` 提供服务层级、逻辑分组和明确依赖；任务对象的
`pipeline.stages[]` 保存阶段、子任务、真实进度与耗时。任务日志 SSE 的 `log` 事件携带
`stageId`，历史回放使用同目录下的结构化 sidecar 索引恢复阶段过滤。

上述 API 除 `/healthz` 外均需要控制台 Bearer Token；写接口还要求 localhost Origin 和
同源请求标记。`POST /api/runner/telemetry` 只接受独立宿主代理 Token。

## 安全边界

控制台只映射到 `127.0.0.1`，主进程使用非 root 用户，且不挂载 Docker socket 或完整
源码。除无敏感信息的 `/healthz` 和静态页面外，API 强制 Bearer Token；同时拒绝非
localhost Host、跨源请求、缺少同源标记的写请求、未知字段和未登记下载路径。

容器只挂载 `build/` 下必要的持久化目录。宿主代理使用独立 Token，并对来自控制台的
每个任务重新执行字段和命令白名单校验。数据库恢复、重置、清理、生产部署和回滚要求
精确确认短语并记录 operator/reason。生产密钥只从 `build/runtime/secrets/` 读取。

控制台仍是 localhost 单用户工具，不得将端口发布到局域网或公网。缺少正式门禁报告、
生产签名凭据、备份密钥或固定 SSH 目标时，`imctl diagnose` 和页面会显示“未就绪”。
