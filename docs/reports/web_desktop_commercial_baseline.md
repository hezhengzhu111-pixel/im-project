# Web / Windows 商业化基线审计与执行报告

审计与实施日期：2026-07-23～2026-07-24（Asia/Shanghai）

## 1. 基准

- 分支：`master`
- 开始 SHA：`e239134850a32b39a9b187b3acc0d0ffa2b15d17`
- 远端：`origin = https://github.com/hezhengzhu111-pixel/im-project.git`
- 开始工作树：仅用户提供的 `im-project-web-desktop-commercial-codex-prompt.md` 未跟踪；无其他未提交修改。
- 本轮没有创建提交、推送分支、创建 PR、连接生产环境或写入真实凭据。因此尚无“发布候选 SHA”，当前结果仍是工作树候选改动。
- 所有 Flutter/Rust/构建脚本验证均通过 `scripts/imctl.py` 或 `tests/test.py`，产物只写入 `build/`。

## 2. 基线事实与原问题

| 区域 | 审计结论 |
| --- | --- |
| Web 生产消息路径 | 已实例化共享 `ChatNotifier`，但 Web 目录仍保存第二套 `ChatNotifierWithOutbox`、本地 Message API/State/Widget 及大量只覆盖死代码的测试。 |
| Desktop 认证 | 启动时没有可靠的 session restore gate；refresh 失败只清 token，没有统一使 AuthState 失效并断开 WS。 |
| Desktop 消息恢复 | 共享 notifier 没有注入持久化 outbox；强杀、断网和重启无法形成可验证恢复链。 |
| Desktop E2EE | Key/Session/Meta/Sent cache 缺少完整账号命名空间；发送端没有为同账号其他活跃设备生成 own-device envelope。 |
| Desktop 发布配置 | 默认 localhost，release 构建未注入经过校验的 HTTPS/WSS、endpoint ID、Windows App 身份。 |
| Windows 原生能力 | 通知错误使用 Android details；没有已验证的 AUMID/toast GUID、协议激活、单实例参数转发和 Bridge ABI 自检。 |
| CI | Linux job 混合尝试 Windows Desktop；多个 workflow 使用浮动工具链。 |
| 最终 E2E | 现有 API/浏览器模拟不足以证明两个真实 UI 客户端、四设备 E2EE、安装/卸载和 Toast 冷启动。 |

Flutter `pubspec.lock` 未加入源码：项目 `AGENTS.md`、source guard 和同步规则明确禁止它出现在 Flutter 源码目录，这一仓库约束优先于提示词中的通用锁文件建议。

## 3. P0/P1/P2 完成矩阵

| 工作包 | 实现状态 | 本地证据 | 仍需真实验收/决策 |
| --- | --- | --- | --- |
| P0-1 生产端点、构建、Windows CI | 已实现本地代码与门禁 | release HTTPS/WSS/endpoint/Windows 身份 fail-closed；dart-define、脱敏元数据、危险标记扫描；Linux/Windows workflow 分离；工具链固定；打包负向测试通过 | 正式 SIT 域名、批准的产品身份、签名证书、真实 Windows runner 生成和安装包验收 |
| P0-2 认证启动和 HTTP 生命周期 | 已实现并通过本地测试 | splash/restore、single-flight refresh、refresh/revoke 统一失效、WS 断开、并发 401 和冷启动恢复测试 | 真实 SIT token 过期、服务端撤销、睡眠唤醒验收 |
| P0-3 持久化 Outbox/网络恢复 | 已实现并通过本地测试 | 加密 SQLite、账号隔离、唯一 clientMessageId、20 并发消息、强杀式重建、超过旧重试上限继续恢复、WS 有界退避 | 真机断网/强杀/重启/睡眠唤醒矩阵 |
| P0-4 同账号多设备 E2EE | 本地实现和协议 SIT 完成，真实 UI 验收待执行 | Web/Desktop Key/Session/Meta/Sent cache/Outbox 均按账号隔离并经安全存储；own-device envelope；OTK ID 单调且数据库唯一；Argon2id + AES-256-GCM 备份、恢复、设备列表/撤销 UI 与后端级联；Rust/Flutter 测试全绿；P1 SIT 的单设备、多设备扇出、OPK、群聊和 DB 明文扫描 15/15 全绿 | 旧全局 key 无法安全推断归属，故不自动认领；仍缺 production-signed 客户端上的两用户各 Web+Desktop 四逻辑设备 UI、真实撤销/重装恢复证据 |
| P0-5 统一运行时并清理重复实现 | 已完成本地实现 | Web 生产只用共享 `ChatNotifier` + `WebOutboxPort`；删除重复 API/state/notifier/widget、4 个共享 `.old` 文件与死测试；共享行为/语义/深链测试；结构门禁禁止回流 | PR 审查删除范围 |
| P0-6 Windows 通知、深链、启动可靠性 | 本地实现完成，真实验收待执行 | Windows Toast、隐私安全通知、协议/通知/第二实例激活缓冲、动态聊天路由、单实例、Bridge DLL/API 自检、首帧 readiness；托盘、关闭/最小化策略、未读角标；失败重试、脱敏诊断导出和安装修复指引均有测试 | 真实 AUMID/Toast/托盘/冷启动、第二实例、安装/修复/卸载仍需生产签名包和交互式 Windows runner |
| P0-7 真实 Web↔Windows E2E 门禁 | 四逻辑设备门禁实现完成，真实商业运行未通过 | 新增 `web-windows-e2e`：两个隔离 Web context + 正式 Windows 安装包账号切换，在发消息前为 A/B 各验证 Web+Windows 两个设备；覆盖双方 own-device envelope、账号隔离、注册/登录、好友、私聊、E2EE、已读、撤回、文件、Toast、群聊、历史、注销；结构化脱敏证据；生产签名 fail-closed；`release/**` 上固定 check 名 `commercial-web-windows-e2e` | 本机运行按设计 FAIL `required_environment_missing`；仍需批准的 HTTPS/WSS SIT、产品身份、生产签名元数据、一次性账号、预置 Appium/NovaWindows 的交互式 self-hosted runner；仓库管理员仍须在 ruleset 中把该 check 设为 required |
| P1-1～P1-5 | 未开始 | 无 | 提示词要求 P0 全绿后才开始；当前 P0-4/P0-6/P0-7 未绿 |
| P2 | 未开始 | 无 | 必须在 P0/P1、外部审计、合规、压测与运维资源就绪后开始 |

## 4. 实现内容

### P0-1

- `scripts/deploy_system/builder.py` 新增客户端 release 配置模型、HTTPS/WSS/loopback/示例值/凭据校验、Windows 产品身份校验、dart define、脱敏构建元数据和 release 产物扫描。
- `scripts/deploy_system/packaging.py` 的 Inno 安装脚本使用显式 AppName/Publisher/AppId/AUMID/协议身份；安装 smoke 等待应用首帧、Bridge API 和配置证明，再卸载。
- 新增 `.github/workflows/windows-desktop-release.yml`；Linux build job 跳过 Windows Desktop；各 Rust workflow 和 `rust-toolchain.toml` 固定 Rust `1.95.0`，Flutter 固定 `3.44.0`。
- `.env.example` 仅声明非密钥配置占位，不写真实生产身份或凭据。

### P0-2/P0-3

- 共享 Auth 失效路径原子清理认证状态并断开 WS；Desktop HTTP refresh 使用 single-flight，并把最终失败回传到共享 AuthState。
- Desktop 启动先恢复认证，再渲染受保护页面；生命周期恢复触发认证/实时连接校正。
- 新增账号隔离、加密 SQLite `DesktopPersistentOutbox`，持久化消息、重试状态和 clientMessageId；重连后恢复，不因固定最大重试次数静默丢弃。
- Desktop WS 使用有界抖动退避，队列行为可观测且不静默丢弃。

### P0-4/P0-5

- Desktop KeyStore、SessionStore、E2eeMetaStore 和 SentMessageCache 使用账号命名空间；缓存和 outbox 数据落在加密 SQLite。
- Web KeyStore、SessionStore、MetaStore、SentMessageCache 和 Outbox 改为账号哈希命名空间并统一经 Web Crypto 安全存储；删除旧的全局 IndexedDB 生产实现和重复 ARB。切换账号时不会枚举、读取或清理另一个账号的数据。
- `E2eeManager` 为目标用户的活跃设备及发送者同账号其他活跃设备生成 envelope；API server 接受发送者 own-device envelope。
- OTK 补充不再复用 Rust 新批次从 1 开始的 ID，而是在该设备全部历史已发布 ID 之后单调分配；数据库迁移增加 `(user_id, device_id, pre_key_id)` 唯一约束，发现历史歧义时明确中止并要求撤销/重新注册，不静默删除密钥。
- 客户端已接通密钥备份/恢复和设备管理：备份使用 Argon2id（19 MiB、2 次、p=1）派生密钥并以 AES-256-GCM 加密，账号和源设备进入 AAD；恢复前验证 X25519/Ed25519 公私钥一致性和 signed pre-key 签名，恢复后生成新 device ID 与全新 OTK、清空 ratchet session 并撤销旧设备。产品策略明确为“恢复长期身份，不备份/复用 OTK 和 ratchet 状态”，因此历史密文可能仍不可读取，UI 会预先提示。
- 后端备份契约改为严格类型和 fail-closed 参数校验；设备撤销幂等、记录 `revoked_at`、清理 OTK/claim/session member/sender key/delivery 并标记相关会话轮换；已撤销的 device ID 永久禁止通过 bundle upsert 复活。
- 保留旧全局 key 数据但不自动认领到任意账号，避免把未知归属密钥迁移给错误用户；这是有意的安全隔离边界，不是清空历史。
- 删除 Web 第二套 chat notifier/outbox/API/state/widget 及只覆盖这些死路径的测试；有价值的深链、媒体、输入语义和状态机覆盖迁移到共享生产实现。

### P0-6

- `DesktopNotificationAdapter` 使用真实 Windows initialization/details 和点击 payload；通知正文不暴露消息内容。
- 新增 `DesktopActivationController`，统一处理 `scheme://chat/<id>`、`/chat/<id>`、通知 payload 和第二实例参数，认证完成前缓冲冷启动路由，并拒绝命令行开关伪装成会话 ID。
- Desktop 注册 `/chat/:sessionId`，启动时进行 Rust DLL 存在性、真实 Bridge API 调用和 `bridge_api_version = 1` 校验。
- 安装 smoke 不再只检查“进程存在”，而是验证 PID、Flutter 首帧、Bridge 版本、环境和 endpoint ID readiness 证明。
- `DesktopWindowLifecycleController` 实现显式 `exit` / `tray-on-close` / `tray-on-close-and-minimize` 策略、托盘恢复/退出、窗口聚焦和隐私安全未读角标；配置被纳入 release fail-closed 元数据。
- 启动故障页支持原地重试、安装修复指引和 allowlist JSON 诊断导出；诊断不写原始异常、堆栈、URL、token、消息或密钥。设置持久化、本地存储、Rust Bridge、窗口/托盘、通知和单实例注册均进入同一套失败闭环，重试前释放已经初始化的窗口与激活资源。
- 语音发送能力保持显式禁用，避免 placeholder 假成功。

### P0-7

- 新增 `tests/e2e/web_windows_commercial.py` 与统一入口 `python tests/test.py web-windows-e2e`。缺少任一真实前置条件时结果为 FAIL，不允许 SKIP 或 API 模拟替代 UI。
- 商业门禁校验 installer 的 `production-signed` 元数据及 SHA-256，然后静默安装真实 EXE；Web 直接启动 `build/dist/flutter/web`，Windows 通过 NovaWindows UI Automation 驱动。
- 门禁启动两个隔离的 Playwright context，并先让 Windows 客户端分别登录 A、B；每个账号都必须通过真实设备管理 UI 显示至少两个 E2EE 设备，之后再验证 A/B 双向 own-device envelope。单实例 Windows 产品约束通过同一安装实例的账号命名空间切换验收，不复用全局密钥或 Session。
- 核心 UI 增加跨 Web/Windows 稳定 `Semantics.identifier`；补齐真实撤回入口及 UI 测试，避免自动化依赖坐标、易变中文文案或内部 Provider。
- `commercial-candidate-gate.yml` 使用带 `im-commercial-ui` 标签的交互式 self-hosted Windows runner，固定 Playwright/Appium Python client，并要求批准的 Appium/NovaWindows 版本、生产签名配置和 HTTPS/WSS SIT。
- Appium 使用官方日志过滤能力；门禁不保存 Playwright trace、page source/UI tree、密码、token、消息探针或密钥，只保存事件码、run ID、关联 ID、退出登录后的截图和已脱敏客户端日志。

## 5. 测试证据

| 命令 | 最终结果 | 报告 |
| --- | --- | --- |
| `python tests/test.py flutter` | PASS；18/18 步骤，Core、共享、Web、Mobile、Desktop 的 pub get/analyze/test 全绿；包含备份加密、密钥一致性、OTK 分配、Web Vault/Outbox 跨账号隔离和无限期恢复测试；Desktop 85 tests；门禁前后源码干净 | `build/reports/test/test-flutter.md` |
| `$env:RUSTUP_TOOLCHAIN='stable'; python tests/test.py rust` | PASS；10/10 步骤，fmt、workspace check/test、严格 clippy 全绿；包含严格备份 envelope/KDF 校验；本机 stable 与固定 1.95.0 为同一工具链版本，本地镜像无法下载显式别名 | `build/reports/test/test-rust.md` |
| `python tests/test.py deploy-console` | PASS；70/70（含四逻辑设备商业 E2E 场景、真实产物、日志脱敏、固定依赖和 required-check 结构测试） | `build/reports/test/test-deploy-console.md` |
| `python tests/test.py manifest` | PASS；127 backend、9 IM、113 frontend endpoint、43 page route、289 public API，missing 均为 0 | `build/reports/test/test-manifest.md` |
| `python scripts/imctl.py doctor` | PASS 8、WARN 0、FAIL 0；Docker 与 Compose 可达 | 终端输出；runtime 文件位于 `build/runtime/` |
| `$env:RUSTUP_TOOLCHAIN='stable'; python scripts/imctl.py build` | PASS；Rust API/IM、Web debug、Windows Desktop debug 全部产出；本机 stable 即固定 rustc 1.95.0 | `build/manifest.json`、`build/dist/` |
| `$env:RUSTUP_TOOLCHAIN='stable'; python tests/test.py pr-fast` | PASS；Rust fmt/check/test/strict clippy、Flutter、Spring AI、部署控制台 70 tests、Manifest、known-failures policy 全绿 | `build/reports/test/test-pr-fast.md`、`build/reports/gray-gate-report.md` |
| `python scripts/imctl.py db migrate` | PASS；迁移前自动生成并验证备份；`0002_e2ee_backup_and_otk_uniqueness` 应用成功，pending=0 | `build/runtime/deploy-console/backups/`、数据库迁移记录 |
| `$env:RUSTUP_TOOLCHAIN='stable'; python tests/test.py sit` | PASS；P1 SIT 15/15，完整 Backend API SIT 全绿；多设备扇出、OPK、群 E2EE、DB 明文扫描均通过 | `build/reports/test/p1-sit/20260724T120940Z/summary.json`、`build/reports/test/test-scene-sit.md` |
| 真实 Windows Desktop debug 启动检查 | PASS；真实 EXE 到达登录 UI，Windows UI Automation 可读取用户名、密码、登录控件，未进入 Bridge/config fatal 页面 | 本轮交互式窗口检查（非商业签名证据） |
| `python scripts/imctl.py --profile sit package desktop --test-signing --no-install` | 预期失败：缺少 HTTPS API 时首先拒绝 | 终端输出 |
| 临时注入非敏感 HTTPS/WSS/endpoint ID 后重复上述打包 | 预期失败：缺少 `IM_CLIENT_APP_NAME` 时拒绝，未生成伪品牌包 | 终端输出 |
| `python tests/test.py web-windows-e2e` | 预期 FAIL：`required_environment_missing`；证明本机缺少真实环境时不会 SKIP/假绿；前后源码干净 | `build/reports/test/test-web-windows-e2e.md`、`build/reports/e2e/web-windows-commercial/report.md` |

本机已有 Inno Setup 6、Windows SDK SignTool、OpenSSL、Node/npm；尚未预置批准版
Appium/NovaWindows 和 Python UI drivers。正式 runner 的完整、无秘密准备清单位于
`tests/e2e/README.md`。

未运行且不能标为 PASS：真实 Web/Windows production-signed release、正式安装/升级/修复/卸载、Windows Toast/AUMID 冷启动、真实四逻辑设备 UI SIT、睡眠唤醒、自动更新、媒体流式传输、供应链/合规/压测。Docker、本地栈、数据库迁移和协议 SIT 已全绿；剩余原因是仓库/本机没有批准的 HTTPS/WSS 端点、产品身份、生产证书、一次性 UI 账号与预置 Appium/NovaWindows 的商业 runner。

## 6. 安全和数据影响

- release 对端点和 Windows 产品身份采用 fail-closed；没有把 localhost、HTTP/WS、示例品牌或凭据写入商业包。
- 构建元数据只保存环境、endpoint ID 和非秘密 run trace ID，不保存 URL、token、key 或证书秘密；受控 SIT UI 请求用该 ID 写入 `x-trace-id` 以关联后端日志。
- Web/Desktop Outbox、E2EE store 和 sent cache 均按账号隔离并使用平台安全存储；旧密钥在归属未知时不会自动迁移。
- 备份服务端只持有经认证加密的密文与 salt；恢复口令、私钥、OTK、ratchet state 不进入日志、分析或服务器明文。设备撤销 ID 不可重新激活。
- 通知使用通用文案，激活 payload 只含规范化 session ID；启动错误页不显示原始异常/堆栈。
- 本轮未删除用户数据、未连接生产数据库/Redis、未写入真实 secret、未提交或发布。

## 7. 真实变更范围

工作树相对开始 SHA 的变更分为以下可审查集合；`git diff --name-status e239134850a32b39a9b187b3acc0d0ffa2b15d17` 是完整逐文件清单。

- 构建/CI：`.env.example`、`rust-toolchain.toml`、`.github/workflows/{build-artifacts,e2ee-rust-ci,gray-release-gate,main-full-gate,p0-gate,p1-sit,pr-fast-gate,rust-bridge-ci,windows-desktop-release,commercial-candidate-gate}.yml`。
- 生命周期脚本：`scripts/build.py`、`scripts/deploy_system/{builder,cli,core,packaging}.py`、`tests/test.py`。
- Desktop 生产代码：`flutter/apps/desktop/{pubspec.yaml,README.md}`、`lib/main.dart`、`lib/app.dart`、`lib/adapters/{desktop_network_adapter,desktop_notification_adapter,desktop_ws_adapter}.dart`、`lib/adapters/e2ee/{desktop_key_store,desktop_session_store}.dart`、`lib/core/{activation,config,router,startup}/**`、`lib/features/chat/**`。
- Desktop 测试：`flutter/apps/desktop/test/{adapters,auth,core,features/chat,routes}/**`。
- 共享 Flutter：`flutter/packages/{shared_features,l10n,ui}/**`；删除全部共享 chat `.old` 文件；新增稳定 UI Automation 语义契约和撤回动作。
- Web：`flutter/apps/web/lib/{app.dart,core/di/providers.dart,features/chat/data/{outbox_provider,web_outbox_port}.dart,features/e2ee/data/**}`；删除全局 IndexedDB E2EE 存储、应用级重复 ARB，以及 `features/chat` 下重复的本地 API/outbox/notifier/state/widget；相关测试改为共享实现或账号隔离安全存储测试。
- Rust/SQL：`rust/apps/api-server/src/{message/mod.rs,e2ee/{key_backup,key_bundle,key_helpers,key_tests,key_types}.rs}`、`rust/crates/im-flutter-bridge/src/api/e2ee.rs`、`sql/mysql8/{init_all.sql,migrations/0002_e2ee_backup_and_otk_uniqueness.sql}`。
- 门禁：`tests/e2e/{web_windows_commercial.py,requirements-web-windows.txt}`、`tests/deploy_console/{test_ci_toolchains,test_client_build_config,test_web_runtime_composition,test_web_windows_e2e_gate}.py`。
- 文档：`docs/{architecture,deployment}.md` 与本报告。

提示词文件是用户提供的未跟踪输入，不属于本轮实现产物。

## 8. 已知限制、回滚与追溯

### 已知限制

1. P0-4 的旧全局 E2EE key 归属不可从现有数据可靠推断，不能自动迁移；旧库保留但新生产路径永不读取或认领。需要产品决定是否提供一次性、已认证的人工归属流程，或接受旧浏览器会话不可恢复。
2. P0-6 的代码闭环已完成，但没有生产签名安装包上的真实 Toast/AUMID/托盘/深链/冷启动证据。
3. P0-7 门禁已升级为两用户各 Web+Windows 的四逻辑设备矩阵，但没有 production-signed 环境的真实 PASS 证据；本机只获得 fail-closed 的 `required_environment_missing`。单实例 Windows 客户端通过账号切换保留 A/B 各自的设备身份和安全存储命名空间，两套 Web context 保持并行在线。
4. 没有正式 Windows 包、签名、升级/回滚、媒体流式安全、SBOM/provenance 或商业运维证据。

### 回滚

- 当前没有提交；回滚以开始 SHA 为基准，由人工审查本工作树后选择性撤销。不要使用会覆盖用户文件的 destructive reset。
- 建议后续按 P0-1～P0-7 拆成独立 `codex/` 分支提交，每个提交绑定对应 `build/reports/test/` 证据。
- 数据 schema 变更仅涉及新建本地账号隔离 SQLite 数据；回滚前应先导出待发送 outbox，避免丢失未发送消息。

### 可追溯记录

`e239134850a32b39a9b187b3acc0d0ffa2b15d17 (master 基线) -> 当前未提交工作树候选 -> 发布候选 SHA：尚未创建`

由于没有用户授权提交/推送，不能虚构发布候选 SHA 或 CI 链接。当前证据为本地 `build/reports/test/` 报告；GitHub Windows workflow 尚未运行。

## 9. GO / NO-GO 与需要决定的问题

结论：**NO-GO**。

理由：P0-1～P0-6 的本地实现与适用静态/单元门禁已完成，但 P0-4 仍缺真实四设备/撤销/重装恢复证据，P0-7 已建立但尚未在真实环境 PASS；最终验收清单中的正式安装包、四设备 E2EE、Toast/深链冷启动、签名、更新、供应链和运维证据均未满足。按提示词约束，P1/P2 不应在此时启动。

需要产品/环境负责人决定或提供：

1. 正式 AppName、Publisher、AppId、AUMID、Toast activator GUID、URI scheme、图标/品牌资产和版本策略。
2. SIT HTTPS/WSS 端点、非生产测试账号策略、Windows runner/隔离会话和测试签名证书；正式证书只应进入 CI secret。
3. 批准 Desktop 的 `WINDOW_POLICY`（代码支持退出、关闭到托盘、关闭和最小化到托盘三种），并确认托盘菜单/未读角标的产品策略。
4. 旧全局 E2EE key 的所有权/迁移策略；新备份恢复已采用独立恢复口令和 identity-only-v1 策略，如需恢复历史 ratchet state，必须另行完成密码学评审，不能直接扩大现有备份。
5. 为 `commercial-web-windows-e2e` 提供并维护带 `im-commercial-ui` 标签的交互式 runner及批准的 Appium/NovaWindows 版本，并由仓库管理员在 `release/**` ruleset 中将这个固定 check 名设为 required。

下一工作包应是：补齐上述决定后完成 P0-4/P0-6，并在真实 SIT/Windows 环境实现 P0-7；全部 P0 真实证据全绿后，才进入 P1-1。
