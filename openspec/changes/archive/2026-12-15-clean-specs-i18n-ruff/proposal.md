# Proposal

## Why

当前规格库有 6 个能力在严格校验下因 Purpose 占位或过短而失败；简体中文配置翻译缺少新增的配置键，导致中文配置界面回退英文；开发环境缺少项目约定的 ruff 格式化与检查工具，提交前无法执行标准 Python 门禁。这些问题不改变运行时行为，但会影响规格质量、本地化完整性和开发流程一致性。

## What Changes

- 补全 6 个能力的 Purpose 文本，使 `openspec validate --specs --strict` 通过：`dev-harness`、`flow-counting`、`genai-config-ui`、`language-settings`、`live-debug-flow-overlay`、`tracked-targets`。
- 补齐 `web/public/locales/zh-CN/config/global.json` 相对英文版本缺失的配置翻译键（含 `chat.artifacts.*`、`chat.camera_tuning.*`、`chat.harness.*`、`phone_camera.public_url.*` 等）。
- 在开发环境安装并验证 `ruff`，确保可执行 `ruff format --check myVision/` 和 `ruff check myVision/`，并补充必要的开发环境说明。
- 仅更新规格文案、翻译资源和开发工具配置，不改变系统运行时行为。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

无。

## Impact

- 规格文档：`openspec/specs/{dev-harness,flow-counting,genai-config-ui,language-settings,live-debug-flow-overlay,tracked-targets}/spec.md`。
- 前端翻译：`web/public/locales/zh-CN/config/global.json`。
- 开发工具：本地 Python 虚拟环境与相关依赖/说明文档（不引入运行时依赖）。
