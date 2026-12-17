# chat-agent-harness Specification

## Purpose

定义聊天助手与外部 agent harness 之间的契约与 run 生命周期，包括工具暴露、审批暂停与恢复、权限模式、agent 选择、run 令牌，以及 harness 不可用时回退到内置循环。

## Requirements

### Requirement: harness 契约由 Frigate 定义且传输无关
系统 SHALL 定义一套与具体框架无关的 harness 契约，覆盖 run 创建、事件流、工具转发、审批暂停与恢复、取消。harness 实现 MUST 通过该契约接入，Frigate MUST NOT 依赖某一框架的私有 API 形状。

#### Scenario: 事件流被转换为聊天响应
- **WHEN** harness 按契约返回事件流
- **THEN** 系统 MUST 把事件转换为自身的响应流 chunk 并转发给客户端

#### Scenario: 传输方式不同不影响契约语义
- **WHEN** 某个 harness 通过 stdio 而非 HTTP 接入
- **THEN** 契约语义 MUST 保持一致，传输差异 MUST 由适配器吸收

### Requirement: run 创建与终态记录
每次聊天请求 SHALL 创建一个 run。run MUST 有唯一 id，并绑定会话、用户、agent 类型与权限模式。run 结束（完成、取消、失败）时 MUST 记录终态。

#### Scenario: run 创建并记录终态
- **WHEN** 客户端发起一次聊天请求
- **THEN** 系统 MUST 创建 run 并在结束时写入终态

#### Scenario: 同一会话不并发驱动
- **WHEN** 同一会话已有进行中的 run
- **THEN** 系统 MUST 拒绝或排队新的 run，MUST NOT 并发驱动同一会话

### Requirement: run 令牌签发与校验
系统 SHALL 为每个 run 签发短命令牌，绑定用户、角色、允许的摄像头集合、run id 与权限模式。每次工具调用 MUST 校验令牌并按允许的摄像头集合过滤。run 结束后令牌 MUST 失效。

#### Scenario: 有效令牌的调用被限制在范围内
- **WHEN** harness 携带有效 run 令牌调用工具
- **THEN** 系统 MUST 执行该工具，并把结果限制在该令牌允许的摄像头范围内

#### Scenario: 无效或过期令牌被拒绝
- **WHEN** 令牌过期、签名无效或所属 run 已结束
- **THEN** 系统 MUST 拒绝该工具调用并返回可读错误

#### Scenario: 越权摄像头被拒绝
- **WHEN** 工具调用请求的摄像头不在令牌允许的集合内
- **THEN** 系统 MUST 过滤或拒绝该请求

### Requirement: 权限模式裁剪工具列表
run 级权限模式 SHALL 为只读或完全权限，默认只读。只读模式下系统 MUST NOT 向 harness 暴露写工具。完全权限下写工具 MUST 仍然需要审批。

#### Scenario: 只读模式不暴露写工具
- **WHEN** run 权限模式为只读
- **THEN** 工具列表 MUST 只包含读工具与记忆工具

#### Scenario: 完全权限下写工具仍需审批
- **WHEN** run 权限模式为完全权限
- **THEN** 写工具 MUST 出现在工具列表中，且调用前 MUST 经过审批

#### Scenario: 未提供权限模式时默认只读
- **WHEN** 客户端未提供权限模式
- **THEN** 系统 MUST 使用只读模式

### Requirement: 写工具审批暂停与恢复
写工具调用 SHALL 暂停该 run 并向客户端发出审批请求。客户端给出决策后，系统 MUST 按 run id 与调用 id 恢复该 run。拒绝时系统 MUST 把拒绝结果作为工具结果回给 harness。

#### Scenario: 写工具触发暂停
- **WHEN** harness 请求调用写工具
- **THEN** 系统 MUST 暂停该 run 并向客户端发出审批请求

#### Scenario: 批准后恢复
- **WHEN** 客户端批准该调用
- **THEN** 系统 MUST 恢复该 run 并把工具结果回给 harness

#### Scenario: 拒绝后恢复
- **WHEN** 客户端拒绝该调用
- **THEN** 系统 MUST 恢复该 run，并把用户拒绝作为工具结果回给 harness

#### Scenario: 暂停期间 harness 不可用
- **WHEN** run 处于暂停状态且 harness 进程不再可用
- **THEN** 系统 MUST 把该 run 标记为失败并给出可读原因

### Requirement: 始终允许由服务端策略实现
"始终允许" SHALL 是服务端按用户与工具名记录的策略。命中策略时系统 MUST 自动批准且 MUST NOT 再次询问客户端。该策略 MUST 可在服务端查询与撤销。

#### Scenario: 命中策略自动批准
- **WHEN** 用户已对某工具选择始终允许
- **THEN** 该用户对该工具的后续写调用 MUST 自动批准

#### Scenario: 撤销后重新要求审批
- **WHEN** 用户撤销该策略
- **THEN** 后续调用 MUST 重新要求审批

### Requirement: agent 类型按 run 选择
系统 SHALL 支持按 run 选择 agent 类型（反应式或深度规划）。系统 MUST 在 run 元数据中记录所选类型。未提供时 MUST 使用默认值。

#### Scenario: 指定深度规划 agent
- **WHEN** 客户端指定 agent 类型为深度规划
- **THEN** 该 run MUST 使用具备任务规划能力的 agent

#### Scenario: 未指定时使用默认值
- **WHEN** 客户端未指定 agent 类型
- **THEN** 系统 MUST 使用默认类型并记录在 run 元数据中

### Requirement: 取消进行中的 run
客户端中止 SHALL 取消进行中的 run。系统 MUST 停止推送事件、把 run 标记为已取消，并 MUST NOT 留下仍会执行的写操作。

#### Scenario: 流式期间中止
- **WHEN** 客户端在响应流期间中止请求
- **THEN** 系统 MUST 取消该 run 并记录终态

#### Scenario: 取消发生在写工具执行前
- **WHEN** 取消发生在写工具执行之前
- **THEN** 该写工具 MUST NOT 被执行

### Requirement: harness 不可用时回退内置循环
当 harness 不可达、超时或返回不可解析响应时，系统 MUST 回退到内置工具循环完成本次请求，并 MUST 在响应中标记使用了回退路径。

#### Scenario: 连接失败时回退
- **WHEN** harness 连接失败
- **THEN** 系统 MUST 用内置循环完成本次聊天并标记回退

#### Scenario: run 中途断开
- **WHEN** harness 在 run 中途断开
- **THEN** 系统 MUST 结束该 run 并给出可读错误或回退到内置循环

### Requirement: 工具注册表为单一来源
工具的 schema、访问级别与实现 SHALL 来自同一注册表。工具列表接口、内置循环与 MCP 工具暴露 MUST 使用同一来源，MUST NOT 存在两处独立定义。

#### Scenario: 新增工具后三处一致
- **WHEN** 新增或修改一个工具
- **THEN** 工具列表接口、内置循环与 MCP 暴露 MUST 自动保持一致

#### Scenario: 同一权限模式下集合一致
- **WHEN** 客户端读取工具列表
- **THEN** 返回集合 MUST 与同权限模式下 MCP 暴露的工具集合一致

### Requirement: MCP 工具暴露边界
MCP 服务端 SHALL 只暴露聊天工具与记忆工具，MUST NOT 暴露管理类接口。MCP 端点 MUST 校验 run 令牌，MUST NOT 监听内部端口。

#### Scenario: 工具列表只含聊天与记忆工具
- **WHEN** harness 请求 MCP 工具列表
- **THEN** 返回 MUST 只包含聊天工具与记忆工具

#### Scenario: 缺少有效令牌被拒绝
- **WHEN** 请求未携带有效 run 令牌
- **THEN** MCP 端点 MUST 拒绝该请求

#### Scenario: 拒绝监听内部端口
- **WHEN** 配置试图把 MCP 端点绑定到内部端口
- **THEN** 系统 MUST 拒绝该配置或拒绝启动该端点

### Requirement: 图片结果不作为工具结果返回
工具产生的图片 SHALL 作为额外的用户消息注入对话，MUST NOT 直接放在工具结果里。

#### Scenario: 图片转换为额外用户消息
- **WHEN** 工具返回图片
- **THEN** 系统 MUST 把它转换为额外用户消息再交给 harness

#### Scenario: 走 MCP 传输时仍然成立
- **WHEN** 工具通过 MCP 传输返回图片
- **THEN** 图片 MUST 仍然以额外用户消息形式到达模型

### Requirement: 配置项指向 harness
系统 SHALL 提供配置项声明 harness 的地址与启用状态。配置变更 SHALL 在重载后生效。未配置 harness 时聊天 MUST 使用内置循环。

#### Scenario: 未配置时使用内置循环
- **WHEN** 配置未声明 harness
- **THEN** 聊天 MUST 走内置循环

#### Scenario: 重载后地址生效
- **WHEN** 配置更新了 harness 地址并重载
- **THEN** 之后创建的 run MUST 使用新地址

### Requirement: 系统提示词静态前缀稳定
系统 SHALL 把系统提示词的静态部分放在前缀并在同一会话内保持不变。动态内容（记忆、skill、计划）MUST 追加在静态部分之后。

#### Scenario: 同一会话多次请求前缀一致
- **WHEN** 同一会话发起多次请求
- **THEN** 系统提示词的静态前缀 MUST 保持字节级一致

#### Scenario: 动态内容位于静态前缀之后
- **WHEN** 记忆或 skill 内容发生变化
- **THEN** 变化部分 MUST 出现在静态前缀之后

### Requirement: run 级模型与运行参数由 Frigate 下发

Frigate SHALL 能在创建 run 时把模型配置和运行参数随请求下发给 harness。模型配置 MAY 包含 OpenAI 兼容的 base URL、模型名和 API Key；运行参数 MAY 包含 temperature、max tokens、超时和重试次数。harness MUST 在该 run 中使用请求提供的模型配置和运行参数；请求未提供时 MUST 使用 sidecar 环境变量或现有默认值。该扩展 MUST 保持向后兼容，旧 harness 或旧请求缺少这些字段时 MUST NOT 失败。

harness MUST NOT 在日志、事件流、错误响应、run 元数据或检查点中记录 API Key。不同 run 使用不同模型配置时 MUST 相互隔离，MUST NOT 因共享缓存把一个 run 的密钥或模型用于另一个 run。模型配置无效或无法构建时，系统 MUST 结束该 run 并返回可读错误；harness 不可达时的现有回退规则 MUST 继续适用。

#### Scenario: run 携带模型和运行参数

- **WHEN** Frigate 创建 run 并在请求中提供完整模型配置和运行参数
- **THEN** harness MUST 使用该配置构建或选择模型
- **AND** 该 run MUST 使用请求中的模型名、temperature、max tokens、超时和重试次数
- **AND** 其他 run MUST NOT 被隐式切换到这个模型

#### Scenario: run 未携带模型和运行参数

- **WHEN** Frigate 创建 run 且请求中没有模型配置或运行参数
- **THEN** harness MUST 使用 sidecar 环境变量或现有默认值
- **AND** run MUST 正常创建，不因缺少字段而失败

#### Scenario: 不同模型配置并发运行

- **WHEN** 两个并发 run 使用不同的 base URL、模型名或密钥
- **THEN** 每个 run MUST 使用自己的模型配置
- **AND** 一个 run 的密钥 MUST NOT 出现在另一个 run 的请求、日志或事件中

#### Scenario: 模型配置无效

- **WHEN** 请求中的模型地址不可达、模型名不受支持或密钥无效
- **THEN** harness MUST 结束该 run 并返回可读错误
- **AND** MUST NOT 继续执行该 run 的工具调用
- **AND** MUST NOT 在错误消息中回显 API Key

#### Scenario: API Key 不进入日志或检查点

- **WHEN** harness 记录 run 创建、模型构建、事件流或检查点
- **THEN** 记录中 MUST NOT 包含 API Key
- **AND** 事件流和 run 元数据 MUST NOT 返回 API Key

### Requirement: harness 契约透传多模态用户消息
Frigate 与 harness 之间的消息契约 SHALL 允许消息 `content` 为字符串或 OpenAI 风格的多模态内容部分数组。Frigate MUST 在发送给 harness 的会话历史与当前用户消息中保留文本与 `image_url` 视觉部分，MUST NOT 把多模态内容整体序列化为纯文本。OpenJiuwen harness 适配 MUST 把多模态用户消息转换为框架支持的 `UserMessage` 内容列表并传给模型；工具返回的多帧图片 MUST 作为额外多模态用户消息进入 harness 上下文，保留文本时间戳说明与 `image_url` 部分；纯文本消息和历史字符串消息 MUST 保持现有行为。多模态内容 MUST 不进入日志或事件流的正文输出。

#### Scenario: 当前用户消息包含图片部分
- **WHEN** Frigate 向 harness 创建 run 且当前用户消息包含文本和图片 `image_url` 部分
- **THEN** run 请求中的消息内容 MUST 保留结构化文本与图片部分
- **AND** harness MUST 将图片部分交给模型用于多模态分析
- **AND** MUST NOT 仅向模型提供内容的 JSON 字符串

#### Scenario: 历史多模态消息进入上下文
- **WHEN** 会话历史包含先前的图片用户消息并且用户继续发送文本问题
- **THEN** harness MUST 把历史多模态消息作为包含图片部分的用户消息写入会话上下文
- **AND** 模型 MUST 能在后续问题中引用先前图片内容

#### Scenario: 工具返回多帧画面进入上下文
- **WHEN** 只读视频抽帧工具返回多张带时间戳说明的画面帧
- **THEN** Frigate MUST 将画面与说明作为额外多模态用户消息排入该 run
- **AND** OpenJiuwen sidecar MUST 在下次模型调用前把该多模态用户消息注入会话上下文
- **AND** MUST NOT 仅以文本摘要或 JSON 字符串替代图片部分

#### Scenario: 纯文本消息兼容
- **WHEN** 客户端发送不带图片的普通文本消息且 harness 已启用
- **THEN** run 请求与模型上下文 MUST 保持现有纯文本消息形状
- **AND** 既有工具调用、审批暂停与恢复流程 MUST 不受影响
