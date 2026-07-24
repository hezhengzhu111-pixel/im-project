# IM Desktop

Flutter 桌面端即时通讯应用。

## 功能特性

- ✅ 用户认证（登录/注册）
- ✅ 实时聊天（单聊/群聊）
- ✅ 联系人管理
- ✅ 群组管理
- ✅ 朋友圈
- ✅ 端到端加密（E2EE）
- ✅ 文件传输
- ⛔ 语音录制（当前明确禁用，尚无原生实现）
- ✅ Windows Toast（release 包必须配置正式 Windows 身份）

## 技术栈

- Flutter 3.x
- Dart
- Rust (通过 Flutter Rust Bridge)
- Riverpod (状态管理)
- GoRouter (路由)

## 开发环境

### 前置要求

- Flutter 3.44.0 / Dart 3.12
- Rust 1.95.0
- Visual Studio Windows C++ toolchain

### 安装依赖

所有依赖恢复、编译和测试必须走仓库统一入口，源码目录禁止直接执行
`flutter`、`cargo` 或 FRB 生成器：

```bash
python scripts/imctl.py --profile sit build
python tests/test.py flutter
python tests/test.py rust-bridge
```

当前发布范围仅为 Windows。macOS/Linux 没有正式 runner、签名、通知、密钥存储
和真实 E2E 证据，因此不声明支持。

## 项目结构

```
flutter/apps/desktop/
├── lib/
│   ├── main.dart                    # 应用入口
│   ├── app.dart                     # MaterialApp 配置
│   ├── adapters/                    # 平台适配器
│   ├── core/                        # 核心基础设施
│   │   ├── di/                      # 依赖注入
│   │   ├── router/                  # 路由配置
│   │   ├── shell/                   # 主界面 Shell
│   │   ├── theme/                   # 主题配置
│   │   └── logging/                 # 日志
│   └── features/                    # 业务模块
│       ├── auth/                    # 认证模块
│       ├── chat/                    # 聊天模块
│       ├── contacts/                # 联系人模块
│       ├── group/                   # 群组模块
│       ├── moments/                 # 朋友圈模块
│       ├── settings/                # 设置模块
│       └── e2ee/                    # E2EE 模块
├── pubspec.yaml
└── README.md
```

## 编译时配置

这些值必须由 `scripts/imctl.py` 经 `--dart-define` 注入，普通进程环境变量不会被
`String.fromEnvironment` 自动读取。release 构建缺少任一值都会失败或显示配置错误页。

| 变量 | 说明 | release 默认值 |
|------|------|--------|
| `API_BASE_URL` | API 服务器地址；release 仅允许 HTTPS | 无 |
| `WS_BASE_URL` | WebSocket 服务器地址；release 仅允许 WSS | 无 |
| `APP_ENV` | `sit` 或 `prod` | 无 |
| `ENDPOINT_ID` | 非敏感、稳定的端点标识 | 无 |
| `BUILD_VERSION` | 应用版本 | 由构建脚本注入 |
| `BUILD_COMMIT` | 完整 Git commit | 由构建脚本注入 |
| `WINDOWS_APP_NAME` | 正式产品显示名 | 无 |
| `WINDOWS_AUMID` | 稳定 AppUserModelID | 无 |
| `WINDOWS_TOAST_GUID` | Toast 激活回调 UUID | 无 |
| `APP_URI_SCHEME` | 安装器注册的深链协议 | 无 |
| `WINDOW_POLICY` | `exit`、`tray-on-close` 或 `tray-on-close-and-minimize` | 无 |
| `CLIENT_TRACE_ID` | 受控 SIT UI 门禁的非秘密后端关联 ID；普通发布可为空 | 空 |

在 `build/runtime/env/<profile>.env` 中设置 `IM_CLIENT_API_BASE_URL`、
`IM_CLIENT_WS_BASE_URL`、`IM_CLIENT_ENDPOINT_ID`、`IM_CLIENT_APP_NAME`、
`IM_CLIENT_PUBLISHER`、`IM_CLIENT_WINDOWS_APP_ID`、
`IM_CLIENT_WINDOWS_AUMID`、`IM_CLIENT_TOAST_ACTIVATOR_GUID` 和
`IM_CLIENT_URI_SCHEME`、`IM_CLIENT_WINDOW_POLICY`，然后只通过统一入口打包：

```sh
python scripts/imctl.py --profile sit package desktop --test-signing --install-test
python scripts/imctl.py --profile prod package desktop --install-test
```

release 构建拒绝空地址、localhost/loopback、HTTP/WS、URL 中的凭据/查询参数以及
保留的示例或测试域名。产物会生成不含 URL/凭据的 `build-metadata.json`，并在打包前
扫描 localhost、明文协议、测试域名、源码路径和调试标记。

Windows 安装器会创建带 AUMID 的开始菜单/桌面快捷方式并注册
`<APP_URI_SCHEME>://chat/<sessionId>`。Toast 点击和第二实例参数都会转发到已有
窗口的 `/chat/:sessionId` 路由。安装 smoke 只有在 Flutter 首帧已渲染、Rust DLL
已找到、Bridge API v1 自检成功且端点标识匹配时才会通过；仅进程存活不算通过。
关闭/最小化行为严格按 `WINDOW_POLICY` 执行；托盘可恢复/退出窗口，未读角标和托盘
tooltip 不包含消息正文。关键组件启动失败时可重试，并可导出只含 allowlist 字段的
诊断 JSON。

真实 Web↔Windows 商业 UI 验收使用：

```sh
python tests/test.py web-windows-e2e
```

该命令是 fail-closed 门禁，必须在带交互桌面的 Windows runner 上提供真实 HTTPS/WSS
SIT、生产签名 installer 元数据、真实 Web build、两个一次性测试账号、固定版本 Appium
及 NovaWindows。缺少前置条件会返回 FAIL，不会降级为 API 模拟或 SKIP。详细 CI 入口见
`.github/workflows/commercial-candidate-gate.yml`。

## 许可证

MIT License
