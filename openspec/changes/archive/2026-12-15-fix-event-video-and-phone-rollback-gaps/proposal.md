# Proposal

## Why

当前工作中有几处已实现能力的边界缺口需要补齐：`get_event_video` 的工具结果没有纳入聊天事件关联，事件短片引用现有录像但在大小展示和容量配额语义上含糊，部分请求处理在事件循环中执行阻塞操作，手机摄像头修复失败后的配置回滚缺少锁保护和并发保护。这些问题可能造成界面信息缺失或误导、事件循环阻塞，以及并发配置被覆盖。

## What Changes

- 让 `get_event_video` 成功结果中的事件 ID 与 `search_objects`、`get_event_image` 一样参与聊天事件关联和事件缩略图行展示。
- 明确引用型事件短片的配额与大小语义：只占用每会话产物数量配额，不占用容量（字节）配额；保留 `size_bytes` 字段的兼容值，但界面不得对引用型事件短片显示误导性的 `0 B` 大小。
- 将产物内容读取端点中的阻塞数据库、过期清理、状态解析和文件系统检查移出事件循环，同时保留现有的内联播放、附件下载、Range 和事件短片流式响应行为。
- 将手机摄像头修复失败后的配置回滚放入配置锁内执行，并检测修复完成后的并发配置修改；回滚失败或检测到并发修改时不得静默吞掉错误，必须向调用方明确报告。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `chat-event-video`: 增加工具结果参与聊天事件关联与缩略图展示的要求。
- `chat-artifacts`: 明确引用型事件短片的数量/容量配额与大小展示语义，并约束产物内容读取不得在事件循环执行阻塞操作。
- `phone-camera`: 增加修复失败回滚的锁范围、并发修改检测和显式失败报告要求。

## Impact

- 前端：`web/src/utils/chatUtil.ts`、`web/src/components/chat/ChatArtifactPanel.tsx`，以及相关聊天事件缩略图逻辑和测试。
- 后端：`myVision/api/chat_artifacts.py`、`myVision/api/media.py`、`myVision/chat_artifacts/registry.py`（如需要补充配额语义保障）、`myVision/api/phone_camera.py`、`myVision/phone_camera/config.py`。
- 测试：聊天工具结果解析、产物面板展示、产物内容端点、事件短片流式读取、手机摄像头修复回滚的单元/接口测试。
- 行为兼容：HTTP 路径、响应字段和现有产物读取行为保持不变；事件短片继续引用现有录像，不复制文件。
