# Proposal

## Why

聊天附件功能目前在上传时惰性清理过期 pending 记录，孤儿目录只在应用启动时清理一次，长期运行且没有新上传时可能累积过期记录与磁盘文件。同时 `ChatAttachment` 之前因未加入应用数据库绑定列表导致上传失败，缺少针对应用启动绑定的回归保障。需要完善附件生命周期维护与可观测性。

## What Changes

- 增加周期性或后台维护任务，清理过期 pending 附件与无主存储目录，同时保留活跃会话绑定的附件。
- 统一启动、上传、绑定与删除路径的生命周期清理行为，避免仅在特定请求时触发。
- 增加应用数据库初始化的回归测试，确保 `ChatAttachment` 随其他模型正确绑定；记录清理统计日志。
- 补充配置项以控制清理周期或禁用后台清理，并验证失败隔离。

## Capabilities

### New Capabilities

- `chat-attachment-lifecycle`: 定义聊天附件暂存过期、孤儿文件清理、删除联动与应用数据库绑定行为。

## Impact

- 后端：`myVision/chat_attachments/lifecycle.py`、`store.py`、`registry.py`、`myVision/app.py`、`myVision/api/chat.py` 及后台任务/进程管理。
- 测试：附件生命周期单测、HTTP 上传/绑定测试、应用数据库绑定回归测试。
- 文档：附件 TTL、清理策略与磁盘布局说明。
