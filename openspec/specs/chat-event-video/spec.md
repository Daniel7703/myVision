# chat-event-video Specification

## Purpose

让只读对话智能体能够按事件 ID 直接取回事件短视频，并在聊天中播放或下载，同时保持摄像头访问范围。

## Requirements

### Requirement: 只读事件短视频工具

系统 SHALL 在工具注册表中提供只读工具 `get_event_video`，接受必填参数 `event_id`。该工具 MUST 在只读模式暴露，MUST NOT 要求管理员审批，并 MUST 通过 MCP 以同一 schema 暴露。

#### Scenario: 只读工具列表包含视频工具

- **WHEN** 客户端以只读模式请求工具列表
- **THEN** 列表包含 `get_event_video`
- **AND** 工具标记为只读

#### Scenario: MCP 暴露

- **WHEN** MCP 客户端在只读令牌下请求 `tools/list`
- **THEN** 返回 `get_event_video` 的定义
- **AND** 调用时使用相同的摄像头范围校验

### Requirement: 事件与短片校验

系统 MUST 在执行 `get_event_video` 时校验 `event_id`、事件是否存在、事件是否属于运行令牌允许的摄像头，以及事件 `has_clip` 是否为真。任一校验失败时 MUST 返回可读错误，MUST NOT 创建产物。

#### Scenario: 事件不存在

- **WHEN** 模型使用不存在的 `event_id` 调用工具
- **THEN** 返回事件不存在或不可访问的错误
- **AND** 不创建视频产物

#### Scenario: 事件没有短片

- **WHEN** 事件存在但 `has_clip` 为假
- **THEN** 返回该事件没有可用短片的错误
- **AND** 建议先搜索有短片的事件

#### Scenario: 事件超出摄像头范围

- **WHEN** 事件属于运行令牌未授权的摄像头
- **THEN** 返回事件不存在或访问被拒绝的错误
- **AND** 不泄露事件元数据

### Requirement: 事件短视频产物

系统 SHALL 将事件短片登记为 `kind=video`、`media_type=video/mp4` 的聊天产物，并 MUST 引用已有事件短片而不复制文件。产物 MUST 在事件和短片记录可解析时为 ready，并 MUST 通过现有产物内容端点支持内联播放和附件下载。

#### Scenario: 聊天中播放

- **WHEN** 工具成功返回事件短片
- **THEN** 聊天消息包含视频产物
- **AND** 现有产物面板使用 `<video controls>` 播放

#### Scenario: 下载短片

- **WHEN** 用户请求下载该视频产物
- **THEN** 内容端点返回 `video/mp4`
- **AND** `Content-Disposition` 使用附件文件名

#### Scenario: 短片记录缺失

- **WHEN** 事件存在但短片记录无法解析
- **THEN** 产物状态为 failed
- **AND** 内容端点返回不可用错误

### Requirement: 工具结果与权限

`get_event_video` 的结果 SHALL 包含事件 ID、摄像头、标签、开始/结束时间、短片可用性和产物字段（`artifact_id`、`artifact_name`、`artifact_kind`、`artifact_status`），并 MUST NOT 包含视频字节。产物读取 MUST 校验会话所有权和摄像头访问权限。

#### Scenario: 模型获得可读元数据

- **WHEN** 工具执行成功
- **THEN** 结果包含事件元数据和产物字段
- **AND** 不把视频内容放入工具结果

#### Scenario: 跨会话读取

- **WHEN** 其他会话尝试读取该视频产物
- **THEN** 返回 404 或拒绝访问

#### Scenario: 无会话上下文

- **WHEN** 工具在没有聊天会话上下文时被调用
- **THEN** 返回需要会话上下文的错误
- **AND** 不创建产物

### Requirement: 聊天事件关联与缩略图展示

`get_event_video` 成功返回事件 ID 时，系统 SHALL 将该事件纳入聊天消息的事件关联与事件缩略图行，行为与 `get_event_image` 等事件工具一致。关联 MUST 按事件 ID 去重，MUST NOT 因重复调用或同一结果中重复出现而重复展示。

#### Scenario: 工具结果参与事件缩略图

- **WHEN** 助手消息中的 `get_event_video` 调用成功并返回事件 ID
- **THEN** 该消息的事件缩略图行包含对应事件
- **AND** 展示位置与 `get_event_image` 结果一致

#### Scenario: 重复事件 ID 去重

- **WHEN** 多个工具调用或同一工具结果返回相同事件 ID
- **THEN** 事件缩略图行只包含该事件一次
- **AND** 保留首次出现的事件顺序

#### Scenario: 错误结果不关联事件

- **WHEN** `get_event_video` 返回错误或结果中没有事件 ID
- **THEN** 不为该结果添加事件缩略图
- **AND** 不因解析结果失败而抛出界面错误
