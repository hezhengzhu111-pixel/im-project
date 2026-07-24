# Web / Windows 商业 UI 门禁

`python tests/test.py web-windows-e2e` 是商业候选版本的 fail-closed UI
门禁。它只接受真实 Flutter Web build 和 metadata 标记为
`production-signed` 的 Windows 安装包，不会退化为 API client、测试签名包或
SKIP。

## 四逻辑设备矩阵

门禁创建两个相互隔离的 Playwright browser context，并安装一个正式 Windows
客户端。Windows 产品保持单实例，通过账号切换建立并保留两个账号命名空间：

1. Web A 首次打开受信设备 UI，注册 Web A device。
2. Windows 登录 A，并通过同一 UI 注册 Windows A device；Web A 和 Windows A
   都必须看到至少两个设备。
3. Windows 注销 A；Web B、Windows B 重复上述流程。
4. 发消息前必须已存在 Web A、Windows A、Web B、Windows B 四个稳定逻辑设备。
5. 随后验证对端多设备投递、A/B 双向 own-device envelope、账号切换隔离、
   已读、撤回、文件、Toast 激活、群聊、重登录历史和注销。

设备、消息和按钮只通过 `Semantics.identifier` 定位，不依赖坐标或中英文文案。

## 专用 runner 前置条件

- 交互式 Windows x64 self-hosted runner，标签包含 `im-commercial-ui`。
- 仓库固定的 Rust、Flutter 和 Python 版本。
- `tests/e2e/requirements-web-windows.txt` 中固定的 Playwright 和 Appium Python
  client，以及对应 Chromium browser binary。
- 环境负责人批准并预装的 Appium server 与 NovaWindows driver 精确版本。
- Inno Setup 6、Windows SDK SignTool、Docker Desktop。
- `build/runtime/secrets/windows-signing.env`，引用的 PFX 也必须位于
  `build/runtime/secrets/`。文件和密码只由 runner/CI secret 边界预置，不得提交。

## 非秘密产品和端点输入

Windows release 构建要求以下批准值：

- `IM_CLIENT_API_BASE_URL`：真实 HTTPS SIT API。
- `IM_CLIENT_WS_BASE_URL`：真实 WSS SIT WebSocket。
- `IM_CLIENT_ENDPOINT_ID`：稳定、非秘密的端点标识。
- `IM_CLIENT_APP_NAME`、`IM_CLIENT_PUBLISHER`。
- `IM_CLIENT_WINDOWS_APP_ID`、`IM_CLIENT_WINDOWS_AUMID`。
- `IM_CLIENT_TOAST_ACTIVATOR_GUID`、`IM_CLIENT_URI_SCHEME`。
- `IM_CLIENT_WINDOW_POLICY`。

不得使用 localhost、HTTP/WS、保留测试域名、示例品牌或临时 UUID 代替产品决定。

## UI 门禁输入

`.github/workflows/commercial-candidate-gate.yml` 负责注入：

- `IM_UI_E2E_API_BASE_URL`、`IM_UI_E2E_WS_BASE_URL`。
- `IM_UI_E2E_WEB_DIST`、`IM_UI_E2E_WINDOWS_INSTALLER`、
  `IM_UI_E2E_TEST_FILE`；路径必须在 `build/` 内。
- `IM_UI_E2E_USERNAME_A/B` 和由 CI secret 提供的强口令。
- `IM_UI_E2E_RUN_ID`、`IM_UI_E2E_APP_NAME`。
- `IM_UI_E2E_APPIUM_VERSION`、`IM_UI_E2E_NOVA_VERSION`。
- 可选 `IM_UI_E2E_MANAGE_SIT=1`；否则 runner 只检查外部 SIT 健康。

## 执行顺序

```powershell
python scripts/imctl.py doctor
python scripts/imctl.py --profile sit build
python scripts/imctl.py --profile sit package desktop --no-install
python tests/test.py web-windows-e2e
```

报告位于 `build/reports/e2e/web-windows-commercial/`。报告只保存 allowlist
事件码、run/correlation ID、退出后的截图和脱敏日志；不得保存口令、Token、消息
探针、密钥、page source、UI tree 或 Playwright trace。

只有该门禁真实 PASS 且仓库 ruleset 将固定 check 名
`commercial-web-windows-e2e` 设为 required，P0-7 才能标记完成。
