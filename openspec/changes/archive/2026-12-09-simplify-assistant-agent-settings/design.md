# Design: simplify-assistant-agent-settings

## Context

当前设置页的“聊天智能体”同时承担三类职责：harness 连接管理、模型配置、运行参数配置。它和对话页已经提供的智能体类型、权限模式选择重复，也和“生成式 AI”中承担 chat 角色的 provider 配置重复。结果是同一模型需要在两个地方维护，设置页还要保存和脱敏模型密钥，旧运行参数会悄悄覆盖 sidecar 默认值。

本变更把设置页收敛为 harness 连接与 skill 管理，把模型选择移到对话窗口底部，并让 Frigate 在每次聊天请求中把选中的模型同时传给 OpenJiuwen harness 和内置回退循环。旧的 `chat.harness.model` 与 `chat.harness.runtime` 继续可读，但不再参与运行。

## Goals / Non-Goals

### Goals

- 将设置导航和页面标题显示为“助手智能体”，英文为“Assistant agent”，内部键和路由保持不变。
- 设置页只保留启用开关、harness URL、MCP 配置、连接测试和 skill 管理。
- 删除设置页中的智能体类型、权限模式、模型配置和生成参数区域。
- 让对话窗口底部可以选择 chat provider 的模型，并按浏览器保存选择。
- `POST /chat/completion` 接受可选 `model`，同时作用于 harness 和内置回退。
- `/genai/models` 暴露每个 provider 的默认模型，`/chat/harness/status` 改为展示 GenAI chat provider 与模型。
- 旧 YAML 仍可加载；保存精简后的设置表单不会删除旧的 `agent`、`mode`、`model`、`runtime` 值。

### Non-Goals

- 不修改“生成式 AI”的 provider 配置界面、角色分配规则或密钥管理方式。
- 不把模型选择持久化到服务端、用户账户或会话记录，选择只保存在当前浏览器。
- 不为 Azure OpenAI 或 Gemini 原生 SDK 增加 sidecar 适配；这些 provider 的 harness 仍使用 sidecar 环境模型。
- 不移除 `chat.harness.agent`、`chat.harness.mode`、`chat.harness.model`、`chat.harness.runtime` 配置字段。
- 不改变对话页已有的智能体类型、权限模式和 thinking 开关行为。

## Decisions

### 1. 请求级模型参数直接传给 GenAI client

在 `ChatCompletionRequest` 增加 `model: str | None`。`myVision/api/chat.py` 的流式调用和非流式调用都把 `body.model` 传给 `chat_with_tools_stream` 和 `chat_with_tools`。

`GenAIClient` 及所有 provider 的聊天方法增加可选 `model` 参数，默认 `None`。provider 在构造请求时使用 `model or self.genai_config.model`，base URL、API key、provider options 和 runtime options 仍来自 chat provider 配置。

这样做的好处是：

- 不需要复制 `GenAIConfig` 或创建按模型缓存的 client，避免连接和生命周期管理。
- 同一个 provider 的鉴权和地址配置只存在一处。
- 内置回退和 harness 回退使用同一个请求级选择。

备选方案是按模型复制 `GenAIConfig` 并缓存 client。该方案需要处理 client 上限、淘汰和关闭，还会让 context size、provider options 等行为出现两份来源，因此不采用。

### 2. `/genai/models` 返回默认模型

`GenAIClientManager.list_models()` 为每个 provider 增加 `default_model`，值为该 provider 配置中的 `model`。前端 `GenAIProviderInfo` 增加 `default_model: string`。

前端通过 `roles` 包含 `chat` 的 provider 识别聊天 provider，只展示该 provider 的 `models`。如果 `models` 为空但 `default_model` 存在，则只展示默认模型。保存的模型不在当前列表中时回退到 `default_model`。

### 3. harness 使用 OpenAI 兼容的模型端点

sidecar 的 `ModelConfig` 只接受 OpenAI 兼容的 `base_url`、`model`、`api_key`。Frigate 增加一个按 provider 解析端点的方法，返回 `dict | None`：

- OpenAI 及自定义 OpenAI 兼容地址：使用配置的 `base_url`，未配置时使用 `https://api.openai.com/v1`。
- Ollama、llama.cpp：要求显式 `base_url`，规范化为以 `/v1` 结尾，缺少 API key 时使用非空占位值。
- Gemini 原生 SDK、Azure OpenAI：返回 `None`，harness 继续使用 sidecar 环境模型，内置回退仍使用用户选中的模型。

解析结果只在请求构造时使用，不写入配置、不进入 checkpoint、不记录 API key。`resolve_harness_settings` 不再读取 `chat.harness.model` 和 `chat.harness.runtime`，改为接收调用方传入的模型端点，并把 `runtime` 设为 `None`。这样 sidecar 的默认生成参数生效。

备选方案是扩展 sidecar 支持 Azure 和 Gemini 原生协议。该方案会扩大本变更范围，也会把 provider 特有逻辑复制到 sidecar，因此不采用。

### 4. agent 与 mode 只保留请求级控制

对话页已有的 `chat-agent` 和 `chat-permission-mode` 继续通过请求体发送。`chat_harness._run_settings` 继续优先使用 `body.agent`/`body.mode`，请求缺省时才回退到 `chat.harness.agent`/`mode`。

设置页删除这两个控件，但保存时不要写入这两个键，避免覆盖已有配置。旧配置中的值继续作为缺省值使用。

### 5. 旧模型与运行参数配置保留但忽略

`ChatModelConfig`、`ChatRuntimeConfig` 和 `ChatHarnessConfig.model`/`runtime` 保留在 schema 中，字段描述标记为 deprecated。配置校验保持现状，旧配置仍可加载。

`resolve_harness_settings` 不再读取这两个字段，settings 视图不再展示或修改它们。保存表单只提交 `enabled`、`url`、`mcp_host`、`mcp_port`、`mcp_url` 和 `skills.enabled`。现有 `flatten_config_data` 采用键路径更新，未提交的旧键保持不变。

### 6. 状态接口从 GenAI chat 角色读取模型

`GET /chat/harness/status` 删除 `model_source`，增加 `model_provider`，`model_name` 改为 `genai_manager.role_info()` 中 chat 角色的模型。没有 chat provider 时两个字段为 `None`，前端提示先在“生成式 AI”中配置聊天模型。

连接测试仍调用 `POST /chat/harness/probe`，请求体中的 `model` 和 `runtime` 传 `null`。设置页删除模型探测按钮和相关状态；后端探测端点保留以兼容已有调用。

### 7. 对话页模型选择器

`Chat.tsx` 使用 `usePersistence` 保存 `chat-model`。模型列表由 `genai/models` 的 chat provider 派生，默认值为 `default_model`。选择值在以下位置使用：

- `ChatComposer` 底部工具行新增紧凑的模型选择器，使用共享 `Select` 组件；没有可用模型时不渲染，加载中或请求进行中时禁用。
- `ChatStartingState` 复用同一个 composer，因此也显示模型选择器。
- `streamChatCompletion` 的请求体增加 `model`，仅在有效选择存在时发送。

模型选择器使用 `views/chat` 命名空间的新 i18n 键，英文和 zh-CN 同步补齐。

### 8. 设置页展示重命名

只修改 `web/public/locales/{en,zh-CN}/views/settings.json` 中的显示文案：菜单项和 `chatAgent.title` 改为“助手智能体”/“Assistant agent”。`integrationChatAgent`、`chatAgent`、`chat_agent` 等内部键和路由不变。描述文案删除模型和生成参数相关内容。

## Risks / Trade-offs

- **模型目录与实际可用模型不同步**：provider 的 `models` 列表可能过期。选择器默认使用配置模型，选择失效模型时由 provider 返回可读错误，不修改配置。
- **sidecar 兼容性有限**：Azure 和 Gemini 原生 provider 无法使用 run 级模型，harness 会退回环境模型。状态页仍显示 GenAI chat 模型，用户可能误以为 harness 使用同一模型；文档和变更说明需要明确该限制。
- **thinking 开关仍按 provider 判断**：选择同一 provider 下不支持 thinking 的模型时，开关状态可能与模型能力不一致。本变更不扩展模型级能力元数据，属于已知限制。
- **删除 `model_source` 是 API 破坏性变更**：只影响读取 harness 状态的客户端。本仓库前端同步更新；外部调用方需要改用 `model_provider` 和 `model_name`。
- **旧配置字段可能长期残留**：忽略而不是删除可以避免破坏旧 YAML，但用户可能继续在 YAML 中维护无效字段。文档需要标注 deprecated。
- **模型选择只按浏览器保存**：换浏览器或清理本地存储后会回到默认模型。该行为与 agent/mode 的现有持久化方式一致。

## Migration Plan

1. 部署后，设置页不再显示模型和运行参数；已有 `chat.harness.model`/`runtime` 保持原值并被忽略。
2. harness 启用且 chat provider 为 OpenAI 兼容时，后续 run 自动使用 GenAI chat 模型和用户选择；其他 provider 继续使用 sidecar 环境模型。
3. 前端读取 harness 状态的代码改用 `model_provider`/`model_name`，不再读取 `model_source`。
4. 文档更新：设置页说明模型来自“生成式 AI”，`docker/chat-agent/README.md` 说明 run 级模型来源和旧配置字段弃用。
5. 回滚时恢复旧设置页和 `model_source` 字段即可；配置中保留的旧字段没有迁移成本。

## Open Questions

无。
