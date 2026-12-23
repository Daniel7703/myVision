# Proposal

## Why

当前界面、浏览器页签、登录页与手机摄像头页面、用户可见的错误和通知文案，以及配置编辑器的字段说明仍显示上游 Frigate 品牌。左上角也沿用上游鸟形图标，无法表达“视觉监控 + 连续循环回看”的产品定位。需要一次只触及用户可见品牌的刷新，在统一为 myVision 的同时保留内部标识和外部地址，避免破坏现有配置、API 与升级兼容性。

## What Changes

- 用户可见产品名统一为 `myVision`，保持这一精确大小写。所有用户可见的 `Frigate` 文案改为 `myVision`，`Frigate+` 与 `Frigate Plus` 改为 `myVision+`。
- 浏览器页签标题、登录页与手机摄像头静态入口标题、各页面 `document.title` 统一使用 myVision，例如 `Live - myVision` 与 `Welcome to myVision`。
- 覆盖全部语言包的品牌文案，以及组件内硬编码的用户可见文本，包括设置向导、设置页、对话框、通知、错误提示、空状态、按钮和辅助标签。
- 配置编辑器展示的字段标题与说明同步换品牌：修改 Pydantic 模型中的用户可见 `title` / `description`，重新生成英文配置翻译，并同步 zh-CN 配置翻译。
- 后端返回给界面展示的 API 错误消息与 Web Push 测试通知文案同步改为 myVision；运行日志、代码注释和内部异常文本不在替换范围。
- 用“镜头之眼 + 循环动势”的新图形替换 `web/src/components/Logo.tsx` 的内联 SVG，并让侧边栏、登录页、设置向导、空状态等所有现有 Logo 使用点自动获得新图标。图标 MUST 使用 `currentColor`，在明暗主题和 32px 至 64px 尺寸下保持清晰。
- 明确保留边界：内部类名、模块与包名、目录结构、API 路径、配置键、环境变量、MQTT 主题、数据库名、Docker 镜像与服务名、认证 Cookie 与本地存储键均不因品牌刷新而改名；外部文档、GitHub 和 myVision+ 服务地址保持原 URL。
- 视觉与文案变更不构成 **BREAKING**，不改变任何接口、配置 schema 或运行时行为。

## Capabilities

### New Capabilities

- `product-branding`: 统一产品可见名称、浏览器页签与页面标题、界面和配置说明文案、外部服务称呼，以及左上角品牌图标的视觉规范；同时约束内部标识、URL 和运行日志不得因品牌刷新而改变。

### Modified Capabilities

无。现有能力均未规定产品名称或品牌图形，本次不改变任何功能需求。

## Impact

- 前端入口：`web/index.html`、`web/login.html`、`web/public/phone-camera.html`、`web/public/phone-camera.js`。
- 前端界面：`web/src/components/Logo.tsx` 及其所有使用点、`web/src/components/ErrorBoundaries.tsx`、`web/src/components/menu/GeneralSettings.tsx`、`web/src/components/overlay/LogInfoDialog.tsx`、`web/src/components/config-form/sections/BaseSection.tsx`，以及各页面 `document.title` 依赖的语言文件。
- 语言资源：`web/public/locales/<language>/**/*.json` 中所有用户可见的 Frigate 与 Frigate+ 文案；以 en 与 zh-CN 为准，其他语言做同字面替换，不新增翻译键。
- 配置说明：`myVision/config/**/*.py` 中会显示在配置编辑器的 `title` / `description`，`web/public/locales/en/config/*.json` 由 `generate_config_translations.py` 重新生成，`web/public/locales/zh-CN/config/*.json` 手工同步。
- 后端用户可见消息：`myVision/api/classification.py`、`myVision/api/local_video.py`、`myVision/api/plus_util.py`、`myVision/comms/webpush.py` 等返回给界面的品牌文案。
- 测试：更新受文案影响的单元测试、e2e 断言与 mock 文本，并新增页签标题与品牌残留检查。
- 明确不修改：`README.md`、`CONTRIBUTING.md`、`docs/`、运行日志、代码注释、内部符号与上述所有功能标识。
