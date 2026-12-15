# Spec Delta

## ADDED Requirements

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
