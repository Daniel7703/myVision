# Proposal

## Why

当前聊天是单层工具循环：最多 5 轮、无规划与任务拆解、无记忆、无 skill，思考内容扁平且刷新即丢，无法满足"智能体助手"的目标。openjiuwen 0.1.22 已具备规划、工具、审批、skill、记忆等能力，但其依赖闭包（153 个包、wheel 下载量约 155 MB，numpy 解析到 2.4.6、anyio 要求 <4.15、filelock 要求 <4）与 Frigate 主镜像的钉死版本冲突，且 `import openjiuwen.harness.factory` 会在 import 期实例化进程级全局 `Runner`，因此只能以独立服务接入，而不是进程内嵌入。

## What Changes

- 新增 harness 契约（Frigate 自定义、传输无关）：run 创建、事件流、工具转发、审批暂停与恢复、取消。openjiuwen 是第一个实现，deepseek-harness 与 opencode 后续以同一契约接入。
- 新增独立 sidecar 镜像（openjiuwen 版本钉死），Frigate 通过配置项指向 harness URL；harness 不可用时 MUST 回退到现有内置循环，聊天行为与今天一致。
- Frigate 新增 MCP server，只暴露 12 个聊天工具与 2 个记忆工具，按 run 权限模式裁剪工具列表，每次调用校验短命 run 令牌并做摄像头作用域过滤；MUST NOT 暴露 admin API，MUST NOT 挂在内部端口。
- 每次 run 签发受限令牌（用户、角色、`allowed_cameras`、run id、权限模式），run 结束即作废。
- 新增 run 级参数：agent 类型（`react` / `deep`）与权限模式（`readonly` / `full`，默认 `readonly`）。完全权限下写工具仍需审批。
- 会话、消息与思考块在服务端落库（migration 043），`conversation_id` 为权威；新增会话 CRUD 端点；客户端只发送 `conversation_id` 与新消息。
- 思考内容改为分类块（`plan` / `step` / `thought` / `tool` / `observation` / `memory` / `skill` / `verify` / `error`），NDJSON 新增 `trace` / `trace_delta` / `trace_end` 三种 chunk（现有 7 种 chunk 语义不变），前端渲染为块树且默认折叠。
- 记忆在 Frigate 侧实现（sqlite-vec + `embeddings_client.embed()`），以 `recall_memory` / `save_memory` 两个 MCP 工具暴露，按用户与 `conversation_id` 隔离。
- 新增运行时 skill：仓库内 `skills/` 与用户目录，`<name>/SKILL.md` 渐进披露；只读模式只提供读文件能力，完全权限才允许执行。
- 工具 schema 与实现合并为单一注册表（name → schema + `access` + 实现），MCP server、内置循环与 `GET /chat/tools` 共用同一来源。
- **BREAKING**：`POST /chat/completion` 不再接受客户端重发的完整消息链路，改为 `conversation_id` + 新消息；审批恢复不再依赖重发链路，改为按 run 与 call id 暂停/恢复。随本次变更同步更新前端与 E2E。

## Capabilities

### New Capabilities

- `chat-agent-harness`: harness 契约与 run 生命周期，包括 run 创建、事件流、审批暂停与恢复、取消、agent 类型与权限模式选择、run 令牌签发、工具注册表与 MCP 工具暴露边界、harness 不可用时回退内置循环。
- `chat-agent-memory`: 聊天助手的长期记忆，包括存储后端、向量维度对齐、按用户与会话隔离、`recall_memory` / `save_memory` 工具语义。
- `chat-agent-skills`: 运行时 skill 的目录布局、文件格式、渐进披露、发现与热重载，以及只读与完全权限下的能力边界。
- `chat-trace-blocks`: 思考内容的分类块模型、NDJSON 传输、前端折叠树渲染与持久化回看。
- `chat-conversations`: 会话、消息与思考块的服务端持久化，以及会话 CRUD 端点与访问控制。

### Modified Capabilities

无。现有 29 个 spec 均未覆盖聊天行为；新增的 agent 配置段属于新能力，不改动 `genai-config-ui` 的既有需求。

## Impact

- 后端：`myVision/api/chat.py`（拆出 run 生命周期与 harness 适配，保留内置循环作为回退路径）、`myVision/genai/prompts.py`（工具注册表）、`myVision/api/fastapi_app.py`（新增 harness 管理器，参照 `GenAIClientManager` 的懒创建与 `update_config`）、`myVision/config/`（新增 agent 配置段）、`myVision/models.py` 与 `migrations/043_*`（conversation / message / trace 表）、`myVision/db/sqlitevecq.py`（记忆向量表）、run 令牌（参照 `myVision/phone_camera/tokens.py` 的 joserfc HS256 模式）。
- 新端点：MCP server 与会话 CRUD。 MUST 重新运行 `python3 generate_api_auth_spec.py`（CI 使用 `--check`）。
- 前端：`web/src/pages/Chat.tsx`、`web/src/utils/chatUtil.ts`、`web/src/types/chat.ts`、`web/src/components/chat/*`（`ReasoningBubble` 升级为块树、`ToolCallsGroup` 增加状态、`ToolApprovalCard` 的"始终允许"改为服务端策略、新增 agent 与权限模式选择器）、`web/public/locales/en/views/chat.json`；`web/e2e/specs/chat.spec.ts` MUST 同步更新。
- 依赖：主镜像不新增任何依赖；sidecar 镜像新增 openjiuwen 0.1.22 及其依赖闭包。
- 运维：用户需要额外运行一个容器；sidecar MUST NOT 能访问 Frigate 内部端口（同一 docker 网络内该端口等价于 admin）。
- 配置与文档：新增 agent 配置项后 MUST 重新运行 `python3 generate_config_translations.py`；新增 harness 配置与 skill 编写文档。
