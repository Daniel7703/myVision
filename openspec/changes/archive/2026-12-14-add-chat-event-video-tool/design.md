# Design

## Context

当前只读对话只有 `get_event_image` 可以取回事件图片，没有视频工具。事件短片已经由 `GET /events/{event_id}/clip.mp4` 提供，但短片不是预先保存的文件，而是按事件时间范围从 `Recordings` 记录动态生成并流式返回。聊天产物应引用这段短片，而不是复制到产物目录。现有视频产物只支持 `Export` 引用，状态解析和内容端点都只认 `preview.export_id`。

参见 `proposal.md` 的动机和 `specs/chat-event-video/spec.md`、`specs/chat-artifacts/spec.md` 的行为要求。

## Goals / Non-Goals

**Goals:**

- 只读模式下模型可以直接按事件 ID 获取可播放、可下载的短片。
- 复用已有事件短片生成逻辑和现有视频产物面板，不复制大文件。
- 摄像头范围和会话所有权校验与现有图片、导出产物保持一致。
- 不改变导出型视频的排队、就绪和失败语义。

**Non-Goals:**

- 不支持任意时间范围录制，不支持创建新的导出任务。
- 不新增视频转码、缩略图生成或播放器组件。
- 不改变事件短片的生成、保留和清理策略。
- 不新增数据库表或迁移。

## Decisions

### 1. 新增只读 `get_event_video` 工具

工具 schema 放在 `myVision/genai/tool_registry.py`，`access` 为 `read`，参数只有必填的 `event_id`。描述要求模型使用 `search_objects`、`find_similar_objects` 或附件事件中的事件 ID。注册表同时驱动内部工具循环和 MCP，因此只读模式会自动暴露，无需审批。

不采用 `create_export` 的原因：它是写工具，在只读模式会被隐藏，而且会创建新的导出文件。事件短片已经存在，直接引用更符合用户“查视频”的诉求。

### 2. 工具执行复用事件校验和摄像头范围

在 `myVision/api/chat.py` 中新增 `_execute_get_event_video`，流程与 `_execute_get_event_image` 对齐：

1. 校验 `event_id` 类型和格式。
2. 加载 `Event`，不存在或不属于 `allowed_cameras` 时统一返回“事件不存在或访问被拒绝”，避免泄露其他摄像头的事件。
3. 校验 `event.has_clip`，为假时返回可读错误，并提示先用 `search_objects` 找有短片的事件。
4. 要求存在当前聊天会话，否则返回需要会话上下文的错误。
5. 复用事件短片端点的流式生成 helper，确认事件时间范围内存在可用的 `Recordings` 记录。
6. 登记事件短片产物，返回事件元数据和产物字段。

工具结果不包含视频字节，只包含可读元数据和产物 ID，避免把大文件塞进模型上下文。

### 3. 用 `preview` 区分两种视频来源

新增 `register_event_video_artifact`，保持现有 `register_video_artifact` 的导出行为不变。事件短片产物使用：

- `kind="video"`
- `media_type="video/mp4"`
- `storage_path=""`
- `size_bytes=0`
- `status="ready"`
- `preview={"source": "event_clip", "event_id": ..., "camera": ...}`

`storage_path=""` 很关键：删除产物时不会误删共享的录像记录。`size_bytes=0` 表示引用型视频不占用产物字节配额，但仍受单会话产物数量上限约束。

### 4. 状态解析和内容端点支持事件短片

`myVision/chat_artifacts/status.py` 的 `resolve_artifact_status` 先看 `preview.source`：

- `event_clip`：事件存在、`has_clip` 为真、事件时间范围内存在可用的 `Recordings` 记录时为 ready，否则立即 failed，不进入导出等待期。
- 其他视频：保持现有 `Export` 解析逻辑。

`myVision/api/chat_artifacts.py` 的内容端点对事件短片分支直接调用 `myVision/api/media.py` 的共享流式 helper，返回与事件短片端点相同的 `StreamingResponse`。`download=1` 时附加 `Content-Disposition` 附件文件名；不额外实现 Range，行为与现有 `GET /events/{event_id}/clip.mp4` 一致。

### 5. 复用现有产物面板

`ChatArtifactPanel` 已经对 `kind=video` 渲染 `<video controls>`，`ChatArtifactChips` 已经显示视频入口，因此不需要新增播放器。只更新 `web/src/types/artifact.ts` 的 `ChatArtifactPreview`，加入可选的 `event_id`、`camera`、`source` 字段，保持前后端类型一致。

### 6. 短片生成只保留一份

事件短片端点与产物内容端点必须使用同一个流式生成 helper。实现时从 `myVision/api/media.py` 提取 `stream_event_clip`，内部继续调用现有 `recording_clip`；两个端点都通过它生成短片。这样录像查找、ffmpeg 参数和响应格式变化时不会出现两套规则。

## Risks / Trade-offs

- [事件短片对应的录像被保留策略清理] → 状态解析标记 failed，内容端点返回不可用；产物行保留，用户可重新搜索事件。
- [浏览器不支持源视频编码] → 复用事件查看器相同的短片生成和播放路径，若事件页可播放则聊天页也可播放；不额外转码。
- [产物配额语义变化] → 引用型视频 `size_bytes=0`，只占数量配额；在文档和测试中明确，避免用户误以为不占配额。
- [MCP 无会话上下文] → 返回明确错误，不创建孤立产物；聊天内部循环始终有会话，不受影响。
- [旧客户端不识别新的 preview 字段] → 字段为附加信息，旧客户端仍按 `kind=video` 和产物 ID 工作；无数据库迁移。

## Migration Plan

1. 部署后端和前端类型更新，无需数据库迁移。
2. 新工具随注册表自动出现在只读模式；已有导出型视频产物继续按 `export_id` 解析。
3. 回滚时移除工具注册即可；已创建的事件短片产物行会因无法解析而显示 failed，不涉及数据迁移。
