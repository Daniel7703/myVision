# Spec Delta

## ADDED Requirements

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
