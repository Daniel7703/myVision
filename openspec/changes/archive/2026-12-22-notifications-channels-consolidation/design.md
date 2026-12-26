# Design

## Context

当前状态（动机见 `proposal.md` 的 Why）：

- 设置里有两个页面：通知页是 `SingleSectionPage`（`notifications` 全局分段）加上方注入的 `NotificationsSettingsExtras`（通知设置、设备专用设置、全局设置三张卡片）；通知通道页是自定义视图 `NotificationChannelsView`，在状态表下面嵌入 `notification_channels` 分段。
- 渠道种类在表单里是自由文本，凭据是自由键值，种类注册表（`myVision/notification_channels/registry.py`、`kinds.py`）对表单没有任何作用；`credential_problems` 会拒绝种类未声明的凭据键。
- 路由在渠道页的通用表单里渲染成嵌套卡片；按摄像头的 `notification_routes` 没有界面，非管理员的 `GET /config` 会被剥离整个 `notification_channels` 段与摄像头路由。
- `notification_channels` 包没有配置订阅者，渠道与凭据的改动需要重启；管理器作为 dispatcher 的 communicator 在主进程启动，早于 uvicorn。
- 通知管线按摄像头的 `notifications.enabled` 与暂停状态门控；Web Push 客户端只在存在启用通知的摄像头时创建。
- 对话智能体的入口 `chat_completion` 与 `chat_harness.complete` 都绑定 FastAPI `Request`；`mcp_server._synthetic_request` 提供了在进程内构造合成请求的先例。
- 页面级"保存全部"能一次保存任意多段配置以及 `<camera>::<section>` 形式的按摄像头键。

约束：现有 YAML 键、`/notification_channels/*` 与 `/notifications/*` 路径保持不变；渠道配置、凭据与状态仅管理员可见；回复、日志与错误里不出现凭据、URL 或平台原始错误。

## Goals / Non-Goals

**Goals:**

- 在"通知"页面完成通知设置与按摄像头的渠道选择，在独立的管理员专用"渠道"页面完成渠道状态、管理与路由。
- 渠道按种类模板创建，入站指令在渠道内闭环（指令、确认、回复）。
- 新增能力都可回退到现状：未配置新键时行为与现在一致。

**Non-Goals:**

- Discord 与 signed_webhook 的入站。
- 入站会话出现在 Web 聊天列表。
- 按摄像头的事件级路由界面。
- 运行时热更新与新增 HTTP 端点。
- 改变 Web Push 的注册、注销与测试通知行为。

## Decisions

### 1. 通知与渠道分成两个设置页

新增 `web/src/views/settings/ChannelsSettingsView.tsx`，删除 `NotificationChannelsView.tsx`；`NotificationsSettingsView.tsx` 只渲染 `notifications` 分段与附加区三张卡片。`SECTION_VIEWS` 增加 `channels`，`settingsViewGroups` 在 `notifications` 分组前增加单入口 `channels` 分组，`GLOBAL_SECTION_MAPPING` 增加 `notification_channels: "channels"`，让未保存标记落到"渠道"菜单项。`ChannelsSettingsView` 渲染渠道卡片（状态表 + `notification_channels` 分段，隐藏摄像头配置覆盖徽标）并做管理员门控：只请求渠道状态，非管理员返回空；`channels` 不在 `ALLOWED_VIEWS_FOR_VIEWER` 中，直接访问会被重定向。

理由：用户要求左侧设置菜单在"通知"上方增加"渠道"入口，并把通知页的渠道状态和通知渠道卡片内容挪到渠道页；渠道页需要状态表与管理员门控，且后端会为非管理员剥离 `notification_channels` 段，单个通用分段做不到。

备选方案：继续把渠道内容放在通知页（拒绝，用户明确要求拆分）；把渠道区做成附加区组件（拒绝，附加区不适合承载带增删的完整表单）；保留旧的 `NotificationChannelsView.tsx`（拒绝，与统一通用表单机制不一致）。

### 2. 每个页面只保留一个保存入口

给 `ConfigSection` 与 `ConfigSectionTemplate` 增加可选的 `showSaveButton`（默认 `true`），通知页与渠道页分别对各自分段传 `false`，每页只保留页面级"保存全部 / 撤销全部"。`showSaveAllButtons` 对 `notifications` 与 `channels` 两个页面返回 `true`；通知页的保存只写 `notifications`，渠道页的保存只写 `notification_channels`。每页的改动通过 `onPendingDataChange` 进入各自页面级 pending。

理由：一个页面出现两个保存按钮时，用户容易只保存一半。

备选方案：保留分段保存按钮（拒绝，见上）；把两段合并成一个新的配置段（拒绝，会改变 YAML 键）。

### 3. 通知设置只写全局开关，摄像头级开关留在摄像头页

附加区去掉按摄像头的选择开关，只保留全局启用开关与邮箱，写入 `notifications.enabled` 与 `notifications.email`。摄像头级 `cameras.<name>.notifications.enabled` 继续由摄像头设置页的通用表单读写，回退规则沿用现有合并。全局设置卡片只读各摄像头的生效状态用于显示。

理由：用户明确要求通知页的修改只写全局开关，摄像头级开关从摄像头页读取。

备选方案：在附加区保留按摄像头的开关但只写全局值（拒绝，语义混乱）。

### 4. 按摄像头的渠道选择存在 `cameras.<name>.notifications.channels`

新增字段 `channels: list[str] | None`（未设置表示全部，取值为渠道名加保留名 `web_push`），在通用表单里隐藏。未知渠道名在配置校验时拒绝并给出可读原因，与路由的校验一致。"全选"删除该键，让摄像头继续跟随所有已启用渠道。附加区通过 `onPendingDataChange("notifications", camera, 完整摄像头段)` 写入：pending 必须是原始摄像头段合并本次改动后的完整对象，且不含服务端计算的 `enabled_in_config`，否则 `buildOverrides` 会把缺失的键写成 `""` 删除。

理由：与现有 `notifications` 段同级，回退规则不需要新机制；不需要新的配置段。

备选方案：复用 `notification_routes`（拒绝，粒度过细且没有界面）；新增独立的按摄像头配置段（拒绝，多一处注册与合并逻辑）。

### 5. 过滤发生在渠道管理器与 Web Push 客户端

渠道管理器在按摄像头解析出路由结果后，用该摄像头的选择过滤；Web Push 客户端在 `publish` 里跳过排除了 `web_push` 的摄像头；没有摄像头上下文的通知（测试通知）不过滤。

理由：实际投递是"摄像头选择 ∩ 路由"；Web Push 不经过渠道管理器，必须单独过滤。

备选方案：在 dispatcher 统一过滤（拒绝，Web Push 走独立客户端，统一过滤会重复门控）。

### 6. 种类模板由后端声明驱动

`CredentialField` 增加可选默认值，种类声明增加投递参数默认值与"是否支持入站"；这些都通过 `GET /notification_channels/kinds` 暴露。表单用一个自定义字段渲染种类下拉与凭据字段（按声明的类型、必填与敏感属性），切换种类时清空新种类未声明的凭据键并套用新的默认值。

理由：注册表是唯一来源，前端硬编码会与后端声明漂移。

备选方案：前端硬编码模板（拒绝）；把 `kind` 改成静态枚举（拒绝，注册表是运行时数据）。

### 7. 路由与投递参数放进渠道页的高级设置

渠道分段的 section config 用 `advancedFields` 把 `routes`、各渠道的投递参数（`channels.*.<field>`）与入站块放进高级折叠区，默认折叠。

理由：用户要求路由位于渠道页的高级设置下；投递参数由模板自动设置，不需要默认展开。

备选方案：独立卡片（拒绝，与要求不符）。

### 8. 入站用 Telegram 长轮询线程

新增 `myVision/notification_channels/inbound.py`：每个启用入站的 Telegram 渠道一个守护线程，随渠道服务启动与停止；通过 `getUpdates`（offset 为上一条 id 加一，`allowed_updates=["message"]`）拉取，复用 `default_session_factory()` 的无重定向会话并放宽读超时，失败按有界退避重试。只处理"发送者在白名单且会话 id 等于该渠道 `chat_id`"的文本消息，其余静默忽略。

理由：长轮询不需要新的 HTTP 端点、不需要改 nginx 与鉴权豁免。

备选方案：Webhook 端点（拒绝，需要新增路由、豁免默认管理员策略、CSRF 与 nginx 配置）；独立进程（拒绝，需要跨进程传递凭据与智能体调用）。

### 9. 用合成请求驱动现有对话入口

接收线程构造合成的 `StarletteRequest`（`remote-user: channel:<name>`、`remote-role: admin`、`app` 为当前应用），`allowed_cameras` 为已启用摄像头，消息体为 `ChatCompletionRequest`（用户消息、`stream=False`、`mode="full"`），在主事件循环上用 `asyncio.run_coroutine_threadsafe` 调用 `myVision.api.chat.chat_completion`。事件循环在 FastAPI lifespan 里记录，接收线程惰性获取（管理器启动早于 uvicorn）。

理由：复用现有工具循环、审批、持久化与权限裁剪，不新增对外端点。

备选方案：直接调用 `chat_with_tools`（拒绝，绕过工具循环、审批与持久化）；新增入站专用端点（拒绝，扩大 HTTP 面）。

### 10. 写工具在渠道内确认

完全权限下写工具仍然需要审批。接收线程把待审批调用的工具名与序号发到渠道，并在内存里按会话保存"序号 → 调用 id"映射；`/approve <n>` 与 `/reject <n>` 构造带 `tool_decisions` 的后续请求恢复同一次运行；序号无效或过期时回复可读原因；待审批期间收到新的文本指令时按新消息处理并放弃待审批调用。

理由：用户选择在 Telegram 内确认。

备选方案：白名单发送者自动批准（拒绝，与用户选择不符）；只在 Web 端审批（拒绝，渠道内无法闭环）。

### 11. 会话归属与并发

每个（渠道, 会话）对应一个持久会话，id 由渠道名与会话 id 确定性生成，归属服务身份 `channel:<name>`，不出现在 Web 聊天列表，其他用户不能读取、续接或删除。`/new` 新建会话。同一会话同一时刻只运行一次，处理中时回复"上一条指令还在处理中"。

理由：会话访问控制要求会话绑定创建它的用户；服务身份与普通用户隔离。

### 12. 回复走渠道自身的出站路径

回复用 `ChannelActionRequest`（`action=send_text`、`target` 为会话 id、`origin="inbound"`）经渠道服务投递；`origin` 是自由值，出站路径不需要改动。超过 Telegram 单条消息长度限制的回复分段发送；失败只回可读原因。

### 13. 状态与可见性

`GET /notification_channels/status` 的每通道状态增加入站块（是否启用、是否运行、最近一次可读错误），仅管理员可见。不新增 HTTP 端点，因此 OpenAPI 认证规格不需要变化。

### 14. 改名与文案

用户可见文案统一用"渠道"；配置标签通过 Pydantic 的 `title` 改动后用 `python3 generate_config_translations.py` 重新生成英文配置 JSON，zh-CN 配置 JSON 手工维护；`views/settings.json` 的新增与移除键在 en 与 zh-CN 同步更新，不运行 `npm run i18n:extract`。

### 15. 配置变更仍需重启

渠道与入站配置改动后需要重启，入站线程随渠道服务启动；页面保存后提示重启。

## Risks / Trade-offs

- [隐藏分段保存按钮后只能靠"保存全部"] → 通知页与渠道页的改动分别进入各自页面级 pending，E2E 覆盖通知页保存只写通知配置、渠道页保存只写渠道配置；"保存全部"因校验失败提前返回时保留待保存数据并显示原因。
- [附加区写按摄像头 pending 时漏键导致其他键被删除] → 写入完整摄像头段且不含 `enabled_in_config`，并用单元测试覆盖 `buildOverrides` 的结果。
- [按摄像头选择与路由的交集容易被误解] → 界面文案与文档写明"渠道选择决定哪些渠道可用，路由决定哪些事件发到哪些渠道"，测试通知不受选择影响。
- [入站线程与主进程同生命周期] → 守护线程、有界退避、不记录凭据与正文；接收失败不影响出站投递、检测与录像。
- [外部用户以完全权限驱动智能体] → 白名单加绑定会话双重限制，写工具仍需渠道内确认，入站默认关闭，日志与回复不含凭据。
- [合成请求绕过 HTTP 鉴权层] → 只在进程内部构造，身份固定为渠道服务身份，不接受外部输入作为身份，不新增对外端点。
- [长轮询与 Telegram 侧限流] → 单线程顺序拉取、失败退避，不并发。
- [切换种类会丢弃已保存的凭据] → 界面提示将清空未声明字段；后端本来就拒绝未声明键，行为一致。
- [改名涉及生成文件] → 英文配置 JSON 只通过生成脚本更新，枚举本地化检查必须通过。

## Migration Plan

- 不迁移 YAML：新增键都是可选，未配置时行为与现状一致；入站默认关闭。
- 发布顺序：先后端（按摄像头选择、入站、种类声明、状态），再前端（通知与渠道分页面、模板字段、文案）。旧前端在新后端上仍可用；新前端在旧后端上缺少种类模板与入站块，不能单独发布。
- 回滚：前端回滚到旧页面即可；后端新增键被忽略，入站默认关闭。
- 渠道与入站配置变更需要重启；入站线程随渠道服务启动。
- 生成文件：英文配置翻译按脚本重新生成，E2E 夹具按需更新。
