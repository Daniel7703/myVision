# Spec Delta

## MODIFIED Requirements

### Requirement: 产物状态解析

视频产物状态 MUST 由产物引用的来源决定：导出型视频在对应 `Export` 记录存在时为 ready，否则为 queued，超过配置等待期仍缺失时 MUST 标记 failed；事件短片型视频在事件存在、`has_clip` 为真且短片记录可解析时为 ready，否则 MUST 标记 failed。文档与图片产物创建完成即为 ready。读取状态时 MUST 惰性修正过期或缺失文件的产物。

#### Scenario: 导出排队中

- **WHEN** `create_export` 刚完成登记而导出文件尚未生成
- **THEN** 产物状态为 queued，前端显示为不可点击或加载中

#### Scenario: 导出完成

- **WHEN** 对应 `Export` 记录已写入数据库
- **THEN** 再次读取时产物状态变为 ready，链接可用

#### Scenario: 导出失败

- **WHEN** 超过配置等待期仍没有对应 `Export` 记录
- **THEN** 产物状态标记为 failed，前端显示失败状态

#### Scenario: 事件短片立即就绪

- **WHEN** `get_event_video` 登记一个已有短片的事件产物
- **THEN** 产物状态为 ready
- **AND** 不进入导出等待队列

#### Scenario: 事件短片不可用

- **WHEN** 产物引用的事件不存在、`has_clip` 为假或短片记录缺失
- **THEN** 产物状态标记为 failed
- **AND** 前端显示失败状态
