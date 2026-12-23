# Tasks

## 1. 工具注册表与 run 令牌

- [x] 1.1 把 `myVision/genai/prompts.py` 的工具 schema 与 `myVision/api/chat.py` 中 `_execute_tool_internal` 的 if/elif 分发合并成单一注册表（name → schema + access + 实现），并让 `GET /chat/tools` 与内置循环都从注册表读取；验证：新增 `myVision/test/test_chat_tool_registry.py` 断言 12 个工具的 schema、access 与实现一一对应，且 `python3 -u -m unittest myVision.test.test_chat_tool_approval myVision.test.test_chat_find_similar_objects myVision.test.test_chat_stop_camera_watch` 通过
- [x] 1.2 新增 run 令牌模块（参照 `myVision/phone_camera/tokens.py` 的 joserfc HS256），令牌绑定用户、角色、`allowed_cameras`、run id 与权限模式；验证：新增 `myVision/test/test_agent_run_tokens.py` 覆盖签发、过期、签名无效、摄像头越权、模式篡改，全部通过
- [x] 1.3 实现权限模式裁剪（只读只暴露 `access == "read"` 的工具，完全权限暴露全部且写工具仍需审批）与"始终允许"的服务端策略读写接口；验证：新增 `myVision/test/test_agent_permission_mode.py` 断言只读模式不返回任何写工具、完全权限下写工具仍需审批、始终允许可查询可撤销

## 2. 会话、消息与思考块持久化

- [x] 2.1 新增迁移 `migrations/043_*.py` 与 `myVision/models.py` 中的会话、消息、思考块、待决审批模型；验证：新增 `myVision/test/test_chat_conversations.py` 断言迁移在空库与既有库上各执行一次均成功，重复执行不丢数据
- [x] 2.2 新增会话管理端点（列表、读取、创建、改名、删除）并按创建者做访问控制，删除会话连带删除消息与思考块；验证：`myVision/test/test_chat_conversations.py` 覆盖跨用户读、续接、删除一律拒绝，且 `python3 generate_api_auth_spec.py --check` 通过
- [x] 2.3 把 `POST /chat/completion` 改为接收 `conversation_id` + 新消息（缺 `conversation_id` 时新建会话），不再接受客户端重发完整链路；验证：更新后的 `myVision/test/test_chat_tool_approval.py` 与其余 chat 测试通过
- [x] 2.4 让思考块与待决审批随会话落库，支持刷新后回看与提交决策；验证：`myVision/test/test_chat_conversations.py` 断言进程重启后仍能读到待决审批并恢复该 run
- [x] 2.5 会话内冻结系统提示词时间戳并把动态内容后置，保持提示词前缀稳定；验证：新增用例断言同一会话两次请求的 system 前缀字节完全一致

## 3. 思考块流协议与前端块树

- [x] 3.1 在响应流新增块开始、块增量、块结束三种 chunk，并实现块模型（id、类型、状态、开始时间、可选父块与标题；类型 plan/step/thought/tool/observation/memory/skill/verify/error）与未知类型降级；验证：新增 `myVision/test/test_chat_trace_blocks.py` 断言三种 chunk 形状、现有 7 种 chunk 语义不变、未知类型被忽略
- [x] 3.2 让块与模型调用对齐（每轮调用各自成块）并为工具块补状态与耗时；验证：`myVision/test/test_chat_trace_blocks.py` 断言两轮调用产生两个独立块、工具块带运行中/完成/失败状态与耗时
- [x] 3.3 前端解析块树（`web/src/types/chat.ts`、`web/src/utils/chatUtil.ts`），忽略未知 chunk，父块折叠时隐藏子树；验证：`npm run lint` 通过，且 `web/e2e/specs/chat.spec.ts` 新增用例断言块默认折叠、父块折叠后子块不可见
- [x] 3.4 把 `ReasoningBubble` 升级为块树组件（进行中自动展开、答案开始后自动折叠、用户手动操作后不再自动切换、无计划块的 run 不渲染空计划块、块内容不进入答案正文）；验证：`web/e2e/specs/chat.spec.ts` 覆盖折叠与展开行为，`npm run lint` 通过
- [x] 3.5 补齐 `web/public/locales/en/views/chat.json` 中块相关文案；验证：`npm run i18n:extract:ci` 通过

## 4. Frigate MCP server 与记忆工具

- [x] 4.1 新增 MCP server 端点（streamable HTTP，独立监听地址，不监听内部端口），只暴露注册表中的聊天工具与记忆工具，校验 run 令牌并按 `allowed_cameras` 与权限模式裁剪；验证：新增 `myVision/test/test_chat_mcp_server.py` 覆盖缺令牌拒绝、摄像头越权拒绝、只读模式不暴露写工具、端点未绑定内部端口，且 `python3 generate_api_auth_spec.py --check` 通过
- [x] 4.2 让图片结果不作为工具结果返回（转成额外用户消息），并在 MCP 传输下确认 `get_event_image` 仍能把图片送进模型上下文；验证：`myVision/test/test_chat_mcp_server.py` 断言工具结果不含图片字段且生成额外用户消息
- [x] 4.3 实现 `recall_memory` 与 `save_memory`（sqlite-vec 存储、向量维度与 embeddings 模型对齐且不匹配时报错而不是静默写入、按用户与 `conversation_id` 隔离、可删除、日志不含记忆正文与令牌）；验证：新增 `myVision/test/test_chat_agent_memory.py` 覆盖写入后立即可检索、无匹配返回空结果、空内容与超长返回可读错误、不能删他人记忆

## 5. sidecar 镜像、harness 契约与 agent 装配

- [x] 5.1 新增独立 sidecar 镜像 Dockerfile（`openjiuwen==0.1.22` 钉死）与网关进程（run 创建、事件流、恢复、取消、健康检查），checkpointer 使用绝对路径落到卷；验证：镜像构建成功，健康检查返回就绪，最小冒烟脚本能跑完一轮无工具对话
- [x] 5.2 在 Frigate 侧实现 harness 契约客户端与适配器（run 创建、事件流转成响应流、工具转发、按 run id 与 call id 暂停与恢复、取消）；验证：新增 `myVision/test/test_chat_harness_contract.py` 用假 sidecar 覆盖创建、流式、暂停恢复、取消，且现有 chat 测试不回归
- [x] 5.3 在 sidecar 内预建四个 agent 实例（react/deep × readonly/full）并实现帧映射（推理帧→思考块、工具跟踪→工具与观察块、规划工具调用与任务迭代边界→计划与步骤块、已知工具名→skill 与记忆块、终止原因与错误帧→终态与错误块）；验证：sidecar 内新增单测覆盖每一类映射，包含 `mcp_frigate_` 前缀与 `todo_*` 工具名
- [x] 5.4 按权限模式装配能力（只读实例只给读文件、不含命令与代码执行；完全权限实例才允许执行），并只挂载专用 skill 目录；验证：sidecar 内单测断言只读实例的工具集合不含命令或代码执行工具，且挂载路径不是含密钥与数据库的配置根
- [x] 5.5 新增指向 harness 的配置项（含 agent 与权限模式默认值）并实现 sidecar 不可用时回退内置循环且提示智能体模式不可用；验证：新增 `myVision/test/test_chat_harness_fallback.py` 断言回退后聊天仍可用并带提示，`python3 generate_config_translations.py` 生成的翻译与配置一致，配置文档同步更新

## 6. 运行时 skill

- [x] 6.1 新增仓库内 `skills/` 根与至少一个示例 skill（`<name>/SKILL.md`，front matter 含 name 与 description）；验证：新增 `myVision/test/test_chat_agent_skills.py` 断言格式校验通过、缺 description 报错、skill 名取目录名
- [x] 6.2 支持用户 skill 根（配置目录下专用子目录）、同名优先级、按名字启用、热重载与路径穿越防护；验证：`myVision/test/test_chat_agent_skills.py` 覆盖优先级、启用白名单、新增或删除后下一个 run 生效、拒绝绝对路径与 `..`
- [x] 6.3 补充 skill 目录与格式的用户文档；验证：文档中的示例 skill 目录能被 6.1 的校验用例接受

## 7. 聊天窗口的智能体、权限与审批体验

- [x] 7.1 在聊天窗口提供针对所连接智能体的权限模式开关（默认只读）与 agent 类型选择，作为 run 级参数随请求发送；验证：`web/e2e/specs/chat.spec.ts` 断言默认只读、切换后请求带对应参数，`npm run lint` 通过
- [x] 7.2 把"始终允许"从浏览器本地存储改为服务端策略（前端只读取服务端状态），保留批准、拒绝与暂停期间禁用输入框的现有行为；验证：`web/e2e/specs/chat.spec.ts` 断言始终允许状态来自服务端且刷新后保持
- [x] 7.3 在 sidecar 不可用时显示智能体模式不可用提示并保持内置循环可继续对话；验证：`web/e2e/specs/chat.spec.ts` 新增用例覆盖提示与可继续对话
- [x] 7.4 补齐上述界面文案；验证：`npm run i18n:extract:ci` 通过

## 8. 集成检查

- [x] 8.1 用真实 sidecar 跑通一次只读 run 与一次完全权限 run，各覆盖一次写工具审批暂停与恢复、一次取消；验证：脚本或手工记录显示块树、审批、取消与终态均符合 spec
- [x] 8.2 全量回归：`python3 -u -m myVision.test`、`ruff format --check myVision/`、`ruff check myVision/`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision`、`python3 generate_api_auth_spec.py --check`、`npm run lint`、`npm run i18n:extract:ci`、`npm run e2e:build && npm run e2e`（至少 `chat.spec.ts`）全部通过
- [x] 8.3 核对文档与实现一致（配置项、权限模式、skill 目录、sidecar 部署与回退）；验证：按文档步骤在干净环境能起 sidecar 并完成一次对话

## Workflow follow-up

- 评审通过后归档变更（`openspec archive chat-agent-harness`），并确认归档结果。
- 向上游提交前先开 GitHub discussion（大改动，AGENTS.md 要求）。
