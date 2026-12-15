# Spec Delta

## ADDED Requirements

### Requirement: 事件短片引用产物的配额与大小展示

引用既有事件短片且不复制文件内容的产物（`preview.source=event_clip`）SHALL 只计入会话产物数量配额，MUST NOT 占用总字节容量配额。其登记结果 MUST 保留兼容的 `size_bytes=0`。聊天产物面板 MUST NOT 把该引用产物展示为 `0 B` 大小，MAY 隐藏大小字段或展示明确的引用说明。

#### Scenario: 数量配额仍然生效

- **WHEN** 会话产物数量达到 `max_per_conversation` 上限
- **THEN** 新的事件短片引用产物 MUST 按现有配额规则被拒绝
- **AND** 错误响应保持现有配额错误语义

#### Scenario: 不占用总字节容量配额

- **WHEN** 会话已接近或达到总字节容量配额，但产物数量未达到上限
- **THEN** 事件短片引用产物仍可登记
- **AND** 其 `size_bytes` 保持为 0，且不因字节配额被拒绝

#### Scenario: 面板不展示误导性的 0 B

- **WHEN** 聊天产物面板展示 `preview.source=event_clip` 且 `size_bytes=0` 的产物
- **THEN** 面板 MUST NOT 将该产物显示为 `0 B`
- **AND** 其余产物的大小展示保持现有行为

### Requirement: 产物内容读取不阻塞事件循环

产物内容读取端点 SHALL 把同步数据库查询、过期清理、状态解析、事件查询和文件系统检查移到事件循环之外执行。该端点 MUST 保持既有鉴权、内联或下载响应头、普通文件读取（含适用的 Range 响应）、事件短片流式传输以及 404 和 409 错误语义。只有实际响应流式传输可以在异步处理中等待。

#### Scenario: 同步预检移出事件循环

- **WHEN** 客户端请求读取产物内容
- **THEN** 数据库查询、过期清理、状态解析和文件检查 MUST 在工作线程或普通同步路由处理器中执行
- **AND** MUST NOT 在 `async def` 处理器的同一事件循环中直接执行上述阻塞操作

#### Scenario: 事件短片继续流式传输

- **WHEN** 客户端读取状态为 ready 的事件短片引用产物
- **THEN** 响应 MUST 继续使用事件短片流式传输
- **AND** 响应 MUST 保留 `X-Content-Type-Options: nosniff` 与既有内容处置头
- **AND** 阻塞的查询与文件准备 MUST NOT 在事件循环中执行

#### Scenario: 常规产物与错误语义保持

- **WHEN** 客户端读取普通视频、文本、PDF、下载或过期、未授权、状态不可用的产物
- **THEN** 响应状态码、JSON 错误体、文件名和内容处置头 MUST 与改动前一致
- **AND** 不得因查询移出事件循环而返回不同的错误结果
