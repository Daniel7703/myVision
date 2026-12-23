# Design

## Context

聊天响应通过 `POST /chat/completion` 的 NDJSON 流传输，工具结果只携带 id 与结构化字段，前端从 event id 自行拼缩略图。`create_export` 是唯一会落盘为文件的工具，但只返回 `export_id`；文档类结果没有任何生成能力，主镜像也没有 Word、Excel 或 PDF 写入库。聊天页没有右侧面板，Markdown 中的同源链接是普通跳转。

现有媒体鉴权由 `myVision/api/media_auth.py` 负责，`/exports/{filename}` 依赖 `Export.video_path` 查库判定摄像头级权限。聊天不走 WebSocket，块与内容都通过 NDJSON chunk 下发。会话、消息与思考块由 `ChatConversation`、`ChatMessage`、`ChatTraceBlock` 持久化，删除会话在 `_chat_atomic()` 中级联清理。工具 handler 的统一签名是 `(request, arguments, allowed_cameras)`，harness 路径经 MCP 调用时由 `_synthetic_request` 合成请求，目前只传用户与角色。

## Goals / Non-Goals

**Goals:**

- 为视频、图片、Word、Excel、PDF、Markdown、YAML、JSON 提供统一的产物登记、存储、读取与生命周期管理。
- 产物链接在流式回答与刷新后都能稳定恢复，点击后在同一聊天页右侧打开可关闭面板。
- 鉴权同时满足会话归属与摄像头范围，不通过新增静态目录绕过现有 ACL。
- 文档内容由结构化数据渲染，前端无需引入新的解析库。

**Non-Goals:**

- 不支持智能体生成任意二进制或可执行文件。
- 不让 sidecar 直接写文件或上传二进制，文档生成固定在 Frigate 进程内。
- 不把产物做成公开分享链接，不提供跨用户共享。
- 不改变现有 `/exports`、`/clips` 的访问语义。
- 不在本次引入前端 PDF.js、mammoth 或 SheetJS。

## Decisions

### 1. 独立产物登记表，视频引用 Export

新增 `ChatArtifact` 表，字段为 `id`、`conversation_id`、`message_id`（可空）、`kind`、`name`、`media_type`、`storage_path`、`size_bytes`、`status`、`cameras`（JSON）、`preview`（JSON）、`created_at`、`expires_at`。`kind` 固定为 video、image、docx、xlsx、pdf、markdown、yaml、json。视频行额外在 `preview` 中记录 `export_id`，状态由是否存在对应 `Export` 行推导，不复制文件。

备选是直接复用 `Export` 表。放弃原因：Export 只覆盖视频，且没有会话归属、消息归属、配额与 TTL 字段，扩表会污染现有导出列表与清理逻辑。

### 2. 存储目录与原子写

文件路径固定为 `BASE_DIR/chat-artifacts/<conversation_id>/<artifact_id>.<ext>`。生成器先写 `<artifact_id>.tmp`，`flush` 与 `fsync` 后用 `os.replace` 替换。数据库行在临时文件写成功后插入；任一步失败都删除临时文件。路径由服务端拼接，`conversation_id` 与 `artifact_id` 都来自服务端生成或校验过的值，禁止来自客户端。

### 3. 文档生成在 Frigate 侧完成

新增 `create_report` 工具，入参为 `format`（docx、xlsx、pdf、markdown、yaml、json）、`title`、`sections` 与可选的 `file_name`。`sections` 是结构化数组，元素类型为 heading、paragraph、bullets、table、code。服务端用 `python-docx` 渲染 docx，用 `openpyxl` 渲染 xlsx，用 `reportlab` 渲染 pdf，文本类直接序列化。渲染同时产出 `preview` JSON 存入登记行：docx 存段落与表格，xlsx 存工作表与行，文本类存截断后的文本。

备选是 sidecar 沙箱生成后经 MCP 上传。放弃原因：MCP 工具调用有 15 秒上限，二进制传输需要新的编码协议，sidecar 的文档库来自未固定的传递依赖，且会扩大攻击面。

### 4. 产物上下文通过请求状态传递

`request.state.conversation_id` 是唯一来源。内置循环在处理 `POST /chat/completion` 时写入当前会话 id；MCP 的 `_synthetic_request` 从 run 令牌的 `conversation` claim 写入。工具 handler 不新增参数，继续使用 `(request, arguments, allowed_cameras)`。客户端提交的同名 header 或字段 MUST 被忽略。

`allowed_cameras` 直接写入产物的 `cameras` 字段。`user` 来自 `remote-user`，用于会话归属校验。

### 5. 产物 chunk 的两条发射路径

内置循环在工具执行返回后检查结果中的产物引用，立即向 NDJSON 流写入 `{type: "artifact", artifact: {...}}`。harness 路径的 MCP 服务在工具执行成功后调用 `enqueue_artifact(claims.run_id, payload)`；`chat_harness.py` 的事件循环在每轮 drain `take_artifacts(run_id)` 并翻译为 `artifact` chunk。该队列复用现有 `enqueue_extra_user_message` 的按 run 存放模式，不新增 WebSocket。

回合结束时，两条路径都把本回合创建且 `message_id` 为空的产物绑定到最后一条助手消息。绑定失败时保留空 `message_id`，会话详情仍会返回，前端显示在末尾。chunk 丢失时前端以会话详情为准，避免重复渲染。

### 6. 统一内容端点，不暴露存储路径

新增 `GET /chat/artifacts/{artifact_id}/content`，对所有类型统一鉴权后返回 `FileResponse`：显式设置登记表中的 `media_type`、`Content-Disposition: inline` 或 `attachment`、`X-Content-Type-Options: nosniff`，并支持 Range。视频在读取时解析 `Export.video_path`，文件尚未生成则返回 409 与当前状态。不使用 302 跳转到 `/exports`，否则会绕过会话归属检查。

删除端点为 `DELETE /chat/artifacts/{artifact_id}`，列表为 `GET /chat/artifacts?conversation_id=`。所有者或 admin 才能列出、读取与删除；摄像头集合不是调用者允许集合的子集时返回 404，避免泄露产物存在性。

### 7. 配额与清理

新增配置节 `chat.artifacts`：`enabled`（默认 true）、`ttl_days`（默认 30，0 表示永久）、`max_per_conversation`（默认 100）、`max_total_mb`（默认 200）、`video_pending_timeout_minutes`（默认 60）。配额检查与插入在同一数据库事务内完成，并用按会话的进程内锁串行化同会话创建，避免并发写超限。单文件上限 20 MB，预览 JSON 上限 256 KB，超出时截断并记录 `truncated` 标记。

过期清理在列表与内容读取时惰性执行，并在应用启动后扫描一次。清理以登记行为准删除文件；文件缺失视为成功。另设启动任务清理超过 24 小时、没有登记行的孤儿文件。

### 8. 前端面板复用现有 Sheet，预览不引入新库

新增 `ChatArtifactChips` 与 `ChatArtifactPanel`。面板桌面端复用 `PlatformAwareSheet` 的右侧 Sheet 行为，移动端复用其 `MobilePage` 分支，从 `Chat.tsx` 传入当前产物、开关状态与删除回调。PDF 用同源 iframe，视频用 `<video controls>`，图片用 `<img>`，文本用 `<pre>`，docx 与 xlsx 用登记的结构化预览渲染。

`ChatMessage` 的 Markdown `a` 渲染器识别 `/chat/artifacts/<id>` 与 `${baseUrl}chat/artifacts/<id>`，命中时调用 `onArtifactOpen(id)` 并阻止跳转；其它链接保持现有 `isSameOrigin` 分支。为避免逐层传参，新增轻量 `ChatArtifactContext`，`Chat.tsx` 提供打开回调。

### 9. 迁移与启动顺序

新增 `migrations/044_create_chat_artifacts.py`，创建表与 `conversation_id`、`expires_at` 索引。迁移必须可重复执行。启动清理在迁移与模型初始化之后、应用开始接收请求之前注册，失败只记录日志，不阻止启动。

## Migration Plan

1. 发布数据库迁移与后端端点，旧客户端因忽略未知 chunk 不受影响。
2. 部署新前端，开始渲染 `artifact` chunk 与会话详情中的产物。
3. 清理任务从空表开始，历史会话没有产物，可安全回滚到旧版本；回滚后新增表保留但不再被读写。

## Risks / Trade-offs

- [数据库行与文件可能不一致] -> 写入顺序固定为临时文件、登记行、原子替换；启动时清理无登记行的孤儿文件，删除时文件缺失视为成功。
- [配额并发检查可能超限] -> 同会话创建使用进程内锁，配额检查与插入放在同一事务；多进程部署时依赖 SQLite 写串行化并在超限时返回可读错误。
- [PDF 或 Word 内容可能包含恶意结构] -> 只渲染服务端生成的结构化数据，不转换用户上传文件；内容端点设置 `nosniff`，所有产物都经会话归属与摄像头双重校验。
- [PDF iframe 在部分浏览器不内联] -> 面板同时提供下载入口；iframe 失败时用户仍能取得文件。
- [导出失败后产物长期 queued] -> 超过 `video_pending_timeout_minutes` 标记 failed，前端显示失败且不再轮询。
- [harness 队列中的产物 chunk 可能丢失] -> 会话详情始终返回产物列表，刷新或重连后恢复链接。
- [预览数据增大数据库体积] -> 预览上限 256 KB 并截断，原始文件仍可下载。
