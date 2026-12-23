# Tasks

## 1. 模型目录与 GenAI 端点

- [x] 1.1 在 `myVision/genai/manager.py` 的 `list_models()` 中为每个 provider 返回 `default_model`，值取该 provider 配置的 `model`；在 `myVision/test/http_api/test_http_app.py` 或 `myVision/test/test_genai_providers.py` 补充断言，验证 `/genai/models` 返回该字段。
- [x] 1.2 在 `myVision/genai/__init__.py` 增加 `get_chat_model_endpoint(model)` 基类方法，并在 OpenAI、Ollama、llama.cpp provider 中实现 OpenAI 兼容端点解析；Gemini 与 Azure OpenAI 返回 `None`。在 `myVision/genai/manager.py` 增加 `chat_model_override(model)` 包装 chat client 的解析结果。验证：单元测试覆盖 OpenAI 默认与自定义 base URL、Ollama/llama.cpp 的 `/v1` 规范化、缺省 API key 占位、Gemini/Azure 返回 `None`。
- [x] 1.3 修改 `myVision/api/chat_settings.py` 的 `GET /chat/harness/status`：删除 `model_source`，增加 `model_provider`，`model_name` 从 `genai_manager.role_info()` 的 chat 角色读取；无 chat provider 时返回 `None`。验证：`myVision.test.http_api.test_http_chat_settings` 覆盖有/无 chat provider、字段不再包含 `model_source`。

## 2. 请求级模型与 harness 转发

- [x] 2.1 为 `GenAIClient.chat_with_tools`、`chat_with_tools_stream` 及 OpenAI、Gemini、Ollama、llama.cpp、Azure OpenAI provider 增加可选 `model` 参数，实际请求使用 `model or self.genai_config.model`。验证：`myVision.test.test_genai_providers` 及新增 mock 请求断言覆盖显式模型和缺省模型两条路径。
- [x] 2.2 在 `myVision/api/defs/request/chat_body.py` 的 `ChatCompletionRequest` 增加 `model: str | None`（非空、长度上限 256），并在 `myVision/api/chat.py` 的流式调用（约 2621 行）与非流式调用（约 2790 行）传入 `body.model`。验证：`myVision.test.http_api.test_http_chat_config` 覆盖请求携带模型、缺省模型、无效模型返回可读错误且不修改配置。
- [x] 2.3 修改 `myVision/api/chat_harness.py` 的 `resolve_harness_settings(config, model=None)`，停止读取 `chat.harness.model` 与 `chat.harness.runtime`，使用调用方传入的 OpenAI 兼容端点和 `runtime=None`；在 `myVision/api/chat.py` 中把 `chat_model_override(body.model)` 的结果传入。验证：`myVision.test.test_chat_harness_contract` 覆盖传入模型、缺省模型、旧配置模型和 runtime 被忽略、runtime 始终为 `None`。
- [x] 2.4 在 `myVision/config/chat.py` 将 `ChatModelConfig`、`ChatRuntimeConfig` 及 `ChatHarnessConfig.model`/`runtime` 的描述标记为 deprecated，保持现有校验与旧 YAML 可加载。验证：`myVision.test.http_api.test_http_chat_config` 或新增配置测试覆盖包含旧字段的 YAML 加载成功，且运行时不再使用这些字段。

## 3. 对话页模型选择

- [x] 3.1 更新前端类型：`web/src/types/chat.ts` 的 `GenAIProviderInfo` 增加 `default_model`，`web/src/api/chatSettings.ts` 的 `ChatHarnessStatus` 删除 `model_source`、增加 `model_provider`，`web/src/utils/chatUtil.ts` 的 `StreamChatOptions` 增加 `model` 并写入请求体。验证：`npx tsc --noEmit` 通过。
- [x] 3.2 在 `web/src/pages/Chat.tsx` 使用 `usePersistence` 保存 `chat-model`，从 `genai/models` 中查找 `roles` 包含 `chat` 的 provider，派生可选模型与默认模型；把有效模型传给 `ChatComposer`、`ChatStartingState` 和 `streamChatCompletion`。验证：`npm run build` 与 `npx tsc --noEmit` 通过，现有 `web/e2e/specs/chat.spec.ts` 不回归。
- [x] 3.3 在 `web/src/components/chat/ChatComposer.tsx` 底部工具行增加紧凑模型选择器，接收 `models`、`model`、`setModel`；无模型时不渲染，加载中或发送中禁用。`ChatStartingState` 同步传递参数。验证：新增 e2e 覆盖默认模型显示、切换模型后请求体携带 `model`、刷新后保持选择、无模型时不显示选择器。
- [x] 3.4 在 `web/public/locales/en/views/chat.json` 与 `web/public/locales/zh-CN/views/chat.json` 增加模型选择器文案，运行 `npm run i18n:extract:ci` 确认无缺失键。

## 4. 设置页精简与重命名

- [x] 4.1 修改 `web/public/locales/en/views/settings.json` 与 `web/public/locales/zh-CN/views/settings.json`：菜单 `integrationChatAgent` 和 `chatAgent.title` 改为 “Assistant agent”/“助手智能体”，描述删除模型与生成参数内容。验证：`npm run i18n:extract:ci` 通过，e2e 断言菜单和页面标题使用新文案。
- [x] 4.2 精简 `web/src/views/settings/ChatAgentSettingsView.tsx`：删除 `agent`、`mode`、模型配置、运行参数相关的状态、校验、保存字段和 JSX；保存只提交 `enabled`、`url`、`mcp_host`、`mcp_port`、`mcp_url` 与 `skills.enabled`，保留旧配置键。状态区改为显示 GenAI chat provider 与模型。验证：e2e 断言智能体、权限模式、模型、生成参数控件不存在，保存请求不包含旧字段。
- [x] 4.3 删除设置页的模型探测按钮、`probeModel` 逻辑及未使用的 `ChatHarnessProbeRequest`/类型导入；连接测试仍以 `{url, model: null, runtime: null}` 调用 `POST /chat/harness/probe`。验证：e2e 覆盖连接成功/失败，并断言页面不存在模型探测控件。
- [x] 4.4 重写 `web/e2e/specs/settings/chat-agent-settings.spec.ts` 的 mock 与用例，覆盖重命名、状态区、skill 保存、MCP 重启提示、连接测试、保存失败和旧字段保留；desktop 与 mobile 均通过。
- [x] 4.5 更新 `docker/chat-agent/README.md` 与 `docs/docs/configuration/genai/config.md`（必要时同步 `docs/docs/configuration/advanced/reference.md`）：说明设置页不再配置模型和生成参数，模型来自 GenAI chat 角色，旧 `chat.harness.model`/`runtime` 已弃用并忽略，sidecar 仅支持 OpenAI 兼容端点。验证：文档中不再把模型配置写在设置页步骤内，配置示例与实现一致。

## 5. 集成验证

- [x] 5.1 运行后端相关测试：`.venv/bin/python3 -u -m unittest myVision.test.test_genai_providers myVision.test.test_chat_harness_contract myVision.test.test_chat_harness_fallback myVision.test.http_api.test_http_chat_config myVision.test.http_api.test_http_chat_settings`，全部通过。
- [x] 5.2 运行前端检查：`npm run lint`、`npx tsc --noEmit`、`npm run build`、`npm run i18n:extract:ci`，全部通过。
- [x] 5.3 构建后运行 e2e：`npm run e2e:build`，再运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/chat.spec.ts e2e/specs/settings/chat-agent-settings.spec.ts`，desktop 与 mobile 全部通过。
- [x] 5.4 运行 sidecar 测试确认兼容：`cd docker/chat-agent && /tmp/opencode/sidecar-venv/bin/python -m unittest discover -s tests`，全部通过。
- [x] 5.5 运行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate simplify-assistant-agent-settings --strict`，并检查 `git diff` 只包含本变更相关文件。

## Workflow follow-up

- 在实现和 review 完成后归档本 change。
