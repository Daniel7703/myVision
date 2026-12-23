# Design

## Context

当前工作区已经实现事件短视频工具、Chat artifact 面板、事件短片引用产物、手机摄像头配对地址和配置修复流程，但审计暴露出四个彼此关联的收尾缺口：

- `get_event_video` 成功结果包含事件 ID，前端 `getEventIdsFromToolCalls()` 只识别 `search_objects` 与 `get_event_image`，导致聊天事件缩略图行遗漏该工具，见 `web/src/utils/chatUtil.ts`。
- 事件短片 artifact 通过 `preview.source=event_clip` 引用已有录像，登记时写入 `size_bytes=0`、`storage_path=""`，并以 0 字节调用配额检查；`ChatArtifactPanel.tsx` 对所有数字 `size_bytes` 展示大小，会把引用产物显示为 `0 B`，配额语义也未明确。
- `myVision/api/chat_artifacts.py` 的 `get_artifact_content()` 是异步路由，却在事件循环中执行 Peewee 查询、过期清理、状态解析、事件查询和文件系统检查；它复用的 `myVision/api/media.py` 中 `recording_clip()` 也在异步函数中同步查询录像并写 playlist 文件。
- `myVision/api/phone_camera.py` 在 `restart_go2rtc()` 失败后调用未加锁的 `restore_phone_camera_config()`，可能覆盖并发配置修改；`_restore()` 遇到写入错误只记录日志，调用方仍按普通重启失败处理。

约束：不新增或改变 artifact、Review、手机摄像头 API 的既有成功响应结构；保留 artifact 鉴权、inline/download 响应头、普通文件的 Range 行为、事件短片流式响应和已有错误码；不新增数据库迁移。改动范围与行为要求以 `proposal.md` 和 `specs/` 为准。

## Goals / Non-Goals

**Goals:**

- 让成功的 `get_event_video` 结果与现有事件工具一样参与聊天事件缩略图关联，并保持去重和顺序。
- 明确事件短片引用产物只占数量配额、不占字节配额，并消除界面上的误导性大小展示。
- 将 artifact 内容读取和录像片段准备中的同步阻塞操作移出事件循环，同时保持响应语义。
- 让手机摄像头修复失败后的回滚在配置锁内执行并检测并发修改，回滚失败时向调用方明确报告。

**Non-Goals:**

- 不改变事件短视频的生成方式、短片校验逻辑或 artifact 数据模型。
- 不把事件短片引用改成复制文件，也不引入按文件字节统计的新配额。
- 不重构 `media.py` 的整体路由结构，不增加 Range 支持到 ffmpeg 流式短片。
- 不改变配对地址解析、手机摄像头配置修复的正常成功路径，也不实现新的配置事务系统。

## Decisions

### 1. 事件关联复用现有白名单解析

在 `getEventIdsFromToolCalls()` 的工具名白名单中加入 `get_event_video`，继续复用现有的响应 JSON 解析、字符串 ID 校验、`Set` 去重和顺序保持逻辑，并更新注释。`get_event_video` 成功结果已返回事件 `id`，与 `get_event_image` 单对象结果结构兼容，无需在前端增加专用解析分支。

备选方案是新增独立的 `getEventVideoIdsFromToolCalls()`，但会重复解析和去重规则，也容易再次遗漏工具，因此不采用。

### 2. 事件短片引用保持零字节契约，界面按 preview 来源隐藏大小

后端继续保留事件短片引用的兼容契约：`size_bytes=0`、`storage_path=""`，配额检查传入 0 字节，因此只受 `max_per_conversation` 数量限制约束，不占 `max_total_mb` 字节容量。`status.py` 仍按事件和可用短片解析状态，不为了显示大小去探测录像文件。

前端以 `artifact.preview?.source === "event_clip"` 判断引用型产物，不渲染 `0 B` 大小行；其他产物继续按 `size_bytes` 展示。备选方案是后端存储实际短片大小或新增 `size_kind` 字段，但需要额外查询录像、引入模型/兼容字段或迁移，收益不足，因此不采用。若后续需要展示“引用”说明，仅新增本地化文案，不改变 API 字段。

### 3. 阻塞准备移入线程池，保留异步流式入口

保留 `get_artifact_content()` 的 `async def`，以兼容事件短片需要 `await stream_event_clip()` 以及现有测试对 `myVision.api.chat_artifacts.stream_event_clip` 的 `AsyncMock` patch 边界。

将路由内的同步前置工作抽成同步 helper，包括会话与产物鉴权、过期判断与清理、状态解析、事件查询、存储路径/文件存在检查及响应头准备，通过 `starlette.concurrency.run_in_threadpool` 执行。线程池 helper 只处理同步 Peewee 和文件系统调用，不等待协程；返回结果后再在事件循环中构造 `FileResponse`、JSON 错误响应或调用 `await stream_event_clip()`。普通文件仍由 `FileResponse` 处理 Range；事件短片仍不承诺 Range。

在 `myVision/api/media.py` 中把 `recording_clip()` 的同步准备逻辑（录像查询、流选择、playlist 文件生成、错误响应）抽成同步 helper，`recording_clip()` 保持 `async def` 并通过 `await run_in_threadpool(...)` 调用；`stream_event_clip()` 继续先计算时间范围再 `await recording_clip()`。这样 `chat_artifacts`、`event_clip`、`review_clip` 三个调用路径都不会在事件循环执行同步数据库和文件操作。

备选方案是把 `get_artifact_content()` 和 `recording_clip()` 直接改成普通 `def`，但事件短片流式响应和测试 patch 都需要异步接口，改动面更大，因此不采用。

### 4. 手机修复回滚改用锁内比较并显式报告失败

在修复结果中保留修复后配置的原始写入快照（例如扩展 `PhoneCameraRepairResult` 增加 `new_raw`，或在修复写入时记录对应文本），供重启失败后的回滚与当前文件内容比较。回滚操作在配置文件 `FileLock` 内执行：

1. 读取当前配置文件内容并与修复后快照比较；如果不同，说明期间发生了并发修改，MUST NOT 覆盖当前文件，向调用方返回明确的回滚冲突/未应用结果。
2. 内容仍一致时，在锁内写回 `old_raw`；写入失败必须抛出或返回明确错误，而不是只记录日志。
3. API 在回滚失败、冲突或写入错误时返回现有 `phone_camera_repair_failed` 错误类别，并携带明确说明回滚未完成/未应用的消息，不执行 `swap_runtime_config`、不发布新增配置、不签发配对码。成功回滚时保持现有 503 重启失败语义，仍然不签发配对码。

备选方案是在调用 `restart_go2rtc()` 期间一直持有 `FileLock`，但外部重启可能较慢，会阻塞其他配置写入和请求，因此不采用锁内重启，只在回滚边界做比较写入。

## Risks / Trade-offs

- `[线程池迁移导致请求对象或配置缓存访问跨线程] -> helper 只读取已解析的配置值和同步数据库/文件资源，不操作事件循环对象；保持现有线程池中同步路由的访问模式，并用 artifact 读接口测试覆盖鉴权、状态和文件检查。`
- `[抽取 recording_clip 准备逻辑改变错误响应或流参数] -> 保留原有 400/403 响应、`StreamingResponse` 媒体类型和 `_run_clip_download` 清理逻辑；用现有导出视频 Range 测试和事件短片流式测试回归。`
- `[锁内快照比较把格式差异当成并发修改] -> 比较修复流程实际写入的精确内容；任何不一致都按并发修改保护当前文件，宁可返回明确冲突也不覆盖用户配置。`
- `[界面隐藏大小影响其他 artifact] -> 仅在 `preview.source === "event_clip"` 时隐藏，其他导出视频/文档仍展示大小；补充组件或工具函数测试并同步 en/zh-CN 文案（如新增文案）。`
- `[事件短片引用产物继续显示 0 字节或误占配额] -> 后端配额语义保持不变并新增/更新测试，前端只依据 preview 来源展示，避免用 0 占位。`

## Migration Plan

无数据库或持久化结构变更；`size_bytes=0` 对已有事件短片 artifact 继续兼容，前端通过已有的 `preview.source` 字段判断展示方式。后端先部署或前后端同时部署都可以工作；回滚代码改动只影响重启失败路径，不改变正常配对成功行为。实现后运行定向后端测试、前端 lint/typecheck 和 OpenSpec 严格校验，按 tasks.md 的验证项确认没有回归。
