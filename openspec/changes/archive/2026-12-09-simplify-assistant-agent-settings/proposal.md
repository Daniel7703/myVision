# Proposal

## Why

设置页的智能体配置与对话页、生成式 AI 配置存在重复：agent 类型与权限模式已经在对话页选择，聊天模型已经在生成式 AI 的 chat 角色配置，生成参数则与 sidecar 默认值重复且很少使用。重复入口会让用户误以为设置页的值优先，造成配置漂移；模型密钥和生成参数还增加了本可避免的密钥处理与校验逻辑。与此同时，用户无法在对话中临时切换模型，只能修改全局配置或 sidecar 环境变量。

## What Changes

- 把设置导航中的“聊天智能体”和页面标题统一改为“助手智能体”（英文使用 Assistant agent），并更新页面说明；内部 view key、路由和 i18n key 保持不变。
- 从助手智能体设置 UI 移除 agent 类型、权限模式、模型配置和生成参数区域，只保留启用开关、harness 地址、MCP 设置、连接测试和 skill 管理。
- `chat.harness.agent` 与 `chat.harness.mode` 继续作为请求未提供时的回退值；`chat.harness.model` 与 `chat.harness.runtime` 保留在配置 schema 中但标记弃用并在运行时忽略，旧 YAML 仍可加载，保存精简表单时保留这些旧值。
- 助手智能体状态改为展示生成式 AI 中 chat 角色的 provider 与模型，不再展示 config/env 模型来源或提供模型探测入口；连接测试继续使用 harness 健康检查。
- 在对话窗口底部新增模型选择器，只列出 chat 角色 provider 的模型，默认选中该 provider 配置的模型，选择按浏览器持久化。
- 聊天完成请求新增可选 `model`：选中模型同时用于 OpenJiuwen harness 与内置工具循环；不提供时使用生成式 AI chat 角色的配置模型。
- `/genai/models` 返回 chat provider 的默认模型名；`/chat/harness/status` 返回 GenAI provider/model 并移除 `model_source`；保留现有配置保存接口和重启提示。
- Harness 只在 chat provider 能提供 OpenAI 兼容端点时接收 run 级模型覆盖；Azure OpenAI 等不兼容 provider 继续使用 sidecar 环境模型，并在文档中说明限制。
- **BREAKING**：`/chat/harness/status` 不再返回 `model_source`，前端类型与设置页同步调整；设置页不再提供模型探测和生成参数编辑。配置字段不删除，因此旧 YAML 不破坏。

## Capabilities

### New Capabilities

- `chat-model-selection`: 定义对话窗口底部模型选择器、chat provider 模型列表与默认模型、按浏览器持久化，以及服务端把选中模型同时用于 harness 和内置回退循环的请求契约。

### Modified Capabilities

- `chat-agent-settings`: 重命名入口与标题，移除 agent/权限模式、模型与生成参数设置，状态改为读取生成式 AI chat 模型，并规定旧配置字段的兼容行为。

## Impact

- 前端：`web/src/views/settings/ChatAgentSettingsView.tsx`、`web/src/pages/Chat.tsx`、`web/src/components/chat/ChatComposer.tsx`、`web/src/components/chat/ChatStartingState.tsx`、`web/src/utils/chatUtil.ts`、`web/src/types/chat.ts`、`web/src/api/chatSettings.ts`、`web/src/types/frigateConfig.ts`、en/zh-CN `views/settings.json` 与 `views/chat.json`。
- 后端：`myVision/api/defs/request/chat_body.py`、`myVision/api/chat.py`、`myVision/api/chat_harness.py`、`myVision/api/chat_settings.py`、`myVision/genai/manager.py`、`myVision/genai/__init__.py`、`myVision/genai/plugins/*`、`myVision/config/chat.py`。
- 配置与文档：`chat.harness.model` 和 `chat.harness.runtime` 标记弃用；更新 `docker/chat-agent/README.md` 以及聊天/智能体配置文档。
- 测试：更新设置页 e2e、后台聊天与 harness 单测、GenAI manager 测试、sidecar 契约测试；新增对话模型选择器 e2e。
