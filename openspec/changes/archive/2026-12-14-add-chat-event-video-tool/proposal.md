## Why

只读模式下的对话智能体没有查询事件短视频的工具。`create_export` 属于写工具，在只读模式会被隐藏，因此用户要求“把这段视频发出来”时，模型只能回答没有这个工具，或者退化为纯文字描述。事件本身已经保存了可播放的短片，应该提供一个只读工具，按 `event_id` 直接返回可播放、可下载的视频产物。

## What Changes

- 新增只读工具 `get_event_video`，参数为 `event_id`，返回事件元数据和视频产物信息。
- 工具校验事件存在、事件属于当前运行令牌允许的摄像头范围、事件 `has_clip` 为真。
- 不复制视频文件。聊天产物引用事件已有短片，`kind=video`、`status=ready`，通过现有产物内容端点播放和下载。
- 扩展视频产物解析，使其同时支持 `export_id` 和 `event_id` 两种来源。事件短片在事件不存在、没有短片或文件缺失时标记为失败或不可用。
- 保持只读模式不暴露写工具；`get_event_video` 在内部工具循环和 MCP 中按同一注册表暴露。
- 不新增数据库迁移，不新增依赖，不改变现有导出流程。

## Capabilities

### New Capabilities

- `chat-event-video`: 只读事件短视频查询、摄像头范围校验、视频产物注册，以及在聊天中播放和下载。

### Modified Capabilities

- `chat-artifacts`: 视频产物状态解析同时支持导出文件引用和事件短片引用。

## Impact

- 后端工具注册：`myVision/genai/tool_registry.py`
- 工具执行与产物注册：`myVision/api/chat.py`
- 产物存储和状态解析：`myVision/chat_artifacts/registry.py`、`myVision/chat_artifacts/status.py`
- 产物内容端点：`myVision/api/chat_artifacts.py`
- 事件短片路径解析：复用 `myVision/api/media.py` 的事件短片逻辑，必要时提取共享 helper
- 测试：工具、MCP、产物状态、内容端点和聊天 E2E
- 前端沿用现有 `ChatArtifactPanel` 的视频渲染，不新增播放器组件
- 不修改数据库 schema，不新增 Python 或前端依赖
