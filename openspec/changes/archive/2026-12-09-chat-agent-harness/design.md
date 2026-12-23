# Design

## Context

现状与约束（动机见 proposal.md 的 Why）：

- 聊天是单层工具循环：schema 在 `myVision/genai/prompts.py`，实现与分发在 `myVision/api/chat.py` 的 `if/elif`；无状态，客户端持有完整链路；`reasoning` 是客户端专属字段，刷新即丢。
- 主镜像依赖钉死。openjiuwen 0.1.22 的依赖闭包为 153 个包、wheel 下载约 155 MB，其中 numpy 解析到 2.4.6（Frigate 钉 `numpy==1.26.*`），并要求 `anyio<4.15`（环境 4.16）与 `filelock<4`（环境 4.3.1）。
- `import openjiuwen.harness.factory` 在 import 期就实例化进程级全局 `Runner` 并永久注册 auth handler；`Runner` 有跨事件循环的未修复问题（#2351、#2468、#2984）。
- uvloop 会让 openjiuwen 0.1.21+ 的 shell 操作失败（#3287、#3469），本环境已装 uvloop 0.23.0。
- 内部端口等于全权限：`myVision/api/auth.py:746-759` 在 `x-server-port == auth_internal_port` 时直接返回 admin，同一 docker 网络内任意容器请求 `http://frigate:5000` 即是管理员。
- 新增或改动端点必须跑 `python3 generate_api_auth_spec.py`；出站 WebSocket 主题必须在 `myVision/comms/ws.py` 分类；前端用户可见字符串必须走 react-i18next。

## Goals / Non-Goals

**Goals:**

- 一套由 Frigate 定义、传输无关的 harness 契约，第一阶段落地 openjiuwen，第二阶段可接 deepseek-harness。
- 工具只通过 MCP 暴露给 harness，run 令牌承担身份与摄像头作用域。
- 思考内容成为可分类、可折叠、可回看的块。
- 会话与块在服务端持久化，`conversation_id` 为权威。
- harness 不可用时聊天不中断。

**Non-Goals:**

- 不在主镜像内引入 openjiuwen。
- 不重写现有内置工具循环，保留为回退路径与回归基线。
- 不向 harness 暴露管理类 API。
- 不使用 openjiuwen 的自动记忆抽取。
- 第一阶段不接入 deepseek-harness，只保证契约形状兼容。
- 不改变现有响应流 chunk 的语义。

## Decisions

### D1 独立 sidecar + Frigate MCP server

openjiuwen 跑在独立容器，Frigate 把聊天工具与记忆工具以 MCP 暴露。依赖冲突、`Runner` 的 import 期副作用、uvloop 与单例跨 loop 问题全部被容器边界吸收。

- 备选 A（进程内直嵌）：需要 numpy 大版本升级与 anyio、filelock 降级，并直接暴露 `Runner` 跨事件循环问题。
- 备选 B（进程内专用循环线程）：能隔离 loop，但依赖冲突不变，主镜像仍要吃下 155 MB 闭包。

硬约束：MCP 端点 MUST NOT 监听内部端口；sidecar MUST NOT 拥有到内部端口的路由。

### D2 契约由 Frigate 定义且传输无关

Frigate 侧定义适配器接口，覆盖 run 创建、事件流、工具转发、审批暂停与恢复、取消。openjiuwen 用 HTTP 网关接入，deepseek-harness 用 stdio 桥接接入。适配器把框架事件归一化为 Frigate 自己的事件（块、审批、内容、统计、错误）。

- 备选：直接消费 openjiuwen 的流帧（把 Frigate 锁死在单一框架上）；采用 ACP（openjiuwen 不支持）。

### D3 工具暴露走 MCP，不走 ClientTool

MCP 形状已核实可用：

```
McpServerConfig(
    server_id=f"run-{run_id}",
    server_name="frigate",
    server_path="https://<frigate>/mcp",
    client_type="streamable-http",
    auth_headers={"Authorization": f"Bearer {run_token}"},
)
```

- `server_id` 必须每次 run 唯一：重复注册已有 `server_id` 会短路返回缓存的 card，不建新 client。
- `expiry_time` 的实现按时长比较，与 docstring 声称的时间戳不符，按时长使用。
- 模型可见工具名带前缀 `mcp_{server_name}_{tool_name}`，块映射与"已知工具名"判定需要按前缀归一。

ClientTool 备选：每次调用都要 pause/resume，且宿主必须保持该 run 的生成器存活，状态管理更重；不作为主路径。

run 上下文：`Runner.run_agent_streaming(..., envs=...)` 是空实现，需要自建 `Session` 并传 `session=`。令牌已通过 `auth_headers` 静态注入，无需逐次调用注入；若将来需要逐次上下文，用 `before_tool_call` rail 改写 `ctx.inputs.tool_args`（已核实改动生效）。

### D4 run 令牌

参照 `myVision/phone_camera/tokens.py` 的 joserfc HS256 模式，为每个 run 签发短命令牌，绑定用户、角色、`allowed_cameras`、run id 与权限模式。MCP server 校验令牌并按 `allowed_cameras` 过滤，保留现有 `require_camera_access` 语义。

- 备选：服务身份加受信用户上下文，或让 sidecar 走内部端口。两者在 sidecar 被攻破时都等于交出整个管理员 API，不采用。

### D5 权限模式三层强制

权限模式是 run 级参数，默认只读：

1. 令牌携带模式。
2. MCP server 按模式裁剪工具列表，只读模式下不暴露写工具，模型不会围绕它规划。
3. sidecar 按模式选择预建的 agent 实例。

预建四个实例 `(react|deep) × (readonly|full)`：SysOperation 注册在进程级 `Runner.resource_mgr`，能力挂在 `agent.ability_manager`，逐 run 重建会触发 skill 重扫。

只读实例的最小装配：

```
create_deep_agent(
    model,
    workspace=...,
    rails=[SkillUseRail(skills_dir=[...], skill_mode="auto_list",
                        enabled_skills=[...], include_tools=False)],
    tools=[ReadFileTool(sys_operation, "en", agent_id)],
)
```

原因：`skills=` 参数只打开 rail 且硬编码 `skill_mode="all"`，会把发现的全部 skill 内联进 system prompt；`read_only=True` 仍然注册 bash。因此只读必须自建 rail 并自行注册读文件工具。

### D6 agent 类型按 run 选择与帧映射

`agent`（react 或 deep）与 `mode` 并列成为 run 级参数，两者都注册。ReActAgent 同时作为 DeepAgent 的回归基线。

| openjiuwen 来源 | Frigate 事件 | 块类型 |
|---|---|---|
| `llm_reasoning` | 思考增量，按迭代切块 | thought |
| `llm_output` | 内容增量 | 无（进答案正文） |
| `answer` | 终帧 | 无 |
| `context.usage`、`llm_usage` | 统计 | 无 |
| `__interaction__`（`payload.id` 为 tool_call_id） | 审批或中断 | 无 |
| 自挂 `ToolTrackingRail`（`create_deep_agent` 不会挂） | 工具开始与结束 | tool、observation |
| 自写 `DeepAgentRail`（`todo_*` 工具调用 + `before/after_task_iteration`） | 计划与步骤边界 | plan、step |
| 已知工具名的工具调用（skill 工具、记忆工具） | 技能与记忆动作 | skill、memory |
| `goal.updated`、`execution.error`、`subagent_*`（仅 DeepAgent） | 目标更新、执行错误、子代理活动 | plan、step、error |

计划与步骤块需要自写 rail 用 `ctx.session.write_stream(...)` 发帧：openjiuwen 0.1.22 没有 plan 或 step 帧，任务计划本身是 `todo_create`、`todo_list`、`todo_get`、`todo_modify` 工具调用；`todo.updated` 从不产生，不依赖。

### D7 审批暂停与恢复

统一为按 run id 与调用 id 暂停和恢复：

- openjiuwen：自定义 `BaseInterruptRail` 在写工具处中断，暂停态留在 Session 与 Checkpointer；Frigate 像今天一样发出审批请求并结束本次响应流；客户端带决策重发后，Frigate 调用 sidecar 的恢复入口（`InteractiveInput`）。
- deepseek-harness（第二阶段）：线上只有 `allowed-once` 且是流内请求，由桥接进程保活 stdio 会话后应答；"始终允许"由 Frigate 服务端策略自动应答。

待决审批写入会话表，刷新后仍可见并可提交决策。客户端协议语义不变，现有端到端断言可保留。

### D8 会话与状态

新增会话、消息、思考块表（迁移 043），`conversation_id` 为权威；客户端只发 `conversation_id` 与新消息。思考块随消息持久化，消息模型长出块字段。

提示词前缀稳定：会话内冻结时间戳，记忆、skill、计划等动态内容追加在静态前缀之后。

- 备选：继续由客户端持有链路。与 openjiuwen 必须使用 `conversation_id` 加 Session 与 `InteractiveInput` 恢复冲突，且无法跨请求恢复。

### D9 记忆在 Frigate 侧

用既有 sqlite-vec 栈（`myVision/db/sqlitevecq.py`）与 `embeddings_client.embed()` 存储，以 `recall_memory` 与 `save_memory` 两个 MCP 工具暴露，按令牌中的用户与 `conversation_id` 隔离。智能体显式存取，无额外模型抽取。

维度对齐：既有 vec0 表硬编码 `FLOAT[768]` cosine，记忆表必须与配置的 embeddings 模型维度一致，不匹配时报错而不是静默写入。

- 备选：openjiuwen `LongTermMemory`。每轮需要额外模型抽取，且需要向量存储后端（pymilvus 是基础依赖但需要外部服务）。

### D10 运行时 skill

统一使用 `<name>/SKILL.md` 目录包，front matter 必须有 `name` 与 `description`，skill 名取目录名。openjiuwen 与 deepseek-harness 的格式在这一层兼容。

- 发现根：内置根随镜像，用户根为配置目录下的专用子目录，同名有确定优先级。
- 渐进披露：靠 `skill_mode="auto_list"` 加 `enabled_skills` 白名单，只有名称与描述常驻上下文。
- 权限：只读只给读文件能力，完全权限才允许执行。
- 挂载：给 sidecar 的卷只含专用 skill 目录，不暴露包含 `.jwt_secret` 与数据库的配置根。

### D11 sidecar 交付与回退

独立镜像（openjiuwen 版本钉死），Frigate 只增加指向 harness 地址的配置项。harness 不可用时回退内置循环并在响应中标记。155 MB 的 wheel 下载量意味着独立镜像而不是主镜像的可选依赖。

Checkpointer 必须使用绝对路径落到卷上（默认是相对路径）。

### D12 工具注册表

把 `prompts.py` 的 schema 与 `chat.py` 的 `if/elif` 分发合并为单一注册表（name → schema、access、实现），工具列表接口、内置循环与 MCP 暴露共用同一来源。

### D13 取消

Stop 按钮由适配器实现取消：openjiuwen 有 `cancelled` 终止原因；deepseek-harness 的 SDK profile 没有 cancel（只能终止进程），ACP profile 有 `session/cancel`，留到第二阶段决定。

## Risks / Trade-offs

- [sidecar 重启丢失暂停态] → Checkpointer 用绝对路径落卷；待决审批同时落会话表，harness 不可用时把 run 标记为失败并允许重试。
- [MCP 路径下图片丢失] → `include_image_content` 默认 False，现有"工具结果图片转额外用户消息"的技巧需要验证；实现前先验证 `get_event_image`，必要时由适配器补发额外用户消息。
- [openjiuwen 0.1.x 破坏性变更常态化且无 PyPI provenance] → 版本钉死，契约隔离，事件归一化后加契约测试。
- [模型可见工具名带前缀] → 块映射与已知工具名判定按前缀归一，避免新增前缀时静默漏映射。
- [DeepAgent 没有 plan 或 step 帧] → 自写 rail 发帧；若某版本不再暴露 `todo_*`，降级为不产生计划块，而不是产生空块。
- [`skill_mode="all"` 内联全部 skill 撑爆上下文] → 强制自建 rail 并使用白名单。
- [完全权限下 skill 可执行任意命令] → 默认只读、写工具仍审批、sidecar 无内部端口路由；文档明确"完全权限"不是安全边界。
- [镜像体积增加约 155 MB 下载量] → 独立镜像、可选部署；未部署时聊天走内置循环。
- [第一阶段聊天仍仅管理员可见] → 后端已按角色做摄像头过滤，后续开放只需调整前端条件与相应 spec。

## Migration Plan

1. 新增会话、消息、思考块表（迁移 043），在既有数据库上可重复执行。
2. 抽出工具注册表，工具列表接口与内置循环改为从注册表生成，行为不变。
3. 新增 MCP server 端点与 run 令牌，跑 `python3 generate_api_auth_spec.py`。
4. 新增 harness 适配器与配置项，跑 `python3 generate_config_translations.py`；未配置时走内置循环。
5. 提供 sidecar 镜像与编排示例。
6. 前端改为会话模型、块树与可恢复的审批状态，同步端到端测试。
7. 回滚：关闭配置项即回到内置循环；会话表可保留。

破坏性变更：`POST /chat/completion` 改为接受 `conversation_id` 与新消息，前端与端到端测试必须同版本发布。

## Open Questions

- 记忆表的向量维度是按配置建表，还是固定 768 并在启动时校验，取决于 embeddings 模型是否允许更换。
- 用户 skill 根的具体路径。
- 第二阶段 deepseek-harness 使用 SDK profile（无 cancel）还是 ACP profile（有 cancel）。
