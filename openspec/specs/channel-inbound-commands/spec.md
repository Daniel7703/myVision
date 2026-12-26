# channel-inbound-commands Specification

## Purpose

定义渠道接收远程指令并驱动对话智能体的行为：来源白名单、指令转发与权限、写工具在渠道内确认、回复与错误回传、入站与出站的隔离。

## Requirements

### Requirement: 入站来源白名单

系统 SHALL 允许渠道接收远程指令。接收 MUST 仅处理来自白名单发送者且位于该渠道绑定会话的消息。其他发送者、其他会话与非文本消息 MUST 被忽略，MUST NOT 触发智能体，也 MUST NOT 收到任何回复。日志 MUST NOT 记录凭据或消息正文。

#### Scenario: 白名单发送者被接受

- **GIVEN** 某渠道已启用入站并配置了发送者白名单
- **WHEN** 白名单内的发送者在该渠道绑定的会话里发送文本消息
- **THEN** 系统 MUST 接受该消息并交给对话智能体处理

#### Scenario: 非白名单发送者被忽略

- **GIVEN** 某渠道已启用入站
- **WHEN** 不在白名单内的发送者发送消息
- **THEN** 系统 MUST 忽略该消息
- **AND** 系统 MUST NOT 触发智能体，也 MUST NOT 回复

#### Scenario: 其他会话的消息被忽略

- **GIVEN** 某渠道已启用入站并绑定了一个会话
- **WHEN** 白名单内的发送者在另一个会话里发送消息
- **THEN** 系统 MUST 忽略该消息

#### Scenario: 非文本消息被忽略

- **GIVEN** 某渠道已启用入站
- **WHEN** 白名单内的发送者发送非文本消息
- **THEN** 系统 MUST 忽略该消息
- **AND** 系统 MUST NOT 触发智能体

### Requirement: 指令转发给对话智能体

白名单内的文本指令 MUST 作为用户消息交给对话智能体处理。智能体 MUST 以完全权限运行，且 MUST 只能访问已启用的摄像头。每个渠道会话 MUST 绑定一个固定的服务身份与持久会话，其他用户 MUST NOT 读取、续接或删除该会话，Web 聊天列表 MUST NOT 出现该会话。同一会话同一时刻 MUST 只运行一次。

#### Scenario: 文本指令触发智能体

- **WHEN** 白名单内的发送者发送一条文本指令
- **THEN** 系统 MUST 把该文本作为用户消息交给对话智能体
- **AND** 智能体 MUST 以完全权限运行
- **AND** 智能体 MUST 只能访问已启用的摄像头

#### Scenario: 会话绑定服务身份且不出现在 Web 列表

- **WHEN** 渠道会话产生对话
- **THEN** 该会话 MUST 绑定到渠道的服务身份
- **AND** Web 聊天列表 MUST NOT 出现该会话

#### Scenario: 其他用户无法读取

- **GIVEN** 渠道会话已存在
- **WHEN** 其他用户尝试读取、续接或删除该会话
- **THEN** 系统 MUST 拒绝该操作

#### Scenario: 上一条指令未完成时拒绝并发

- **GIVEN** 该渠道会话的上一条指令仍在处理
- **WHEN** 白名单内的发送者再发送一条指令
- **THEN** 系统 MUST 拒绝并发处理
- **AND** 系统 MUST 回复上一条指令仍在处理

### Requirement: 写工具在渠道内确认

完全权限下写工具 MUST 仍然需要审批。系统 MUST 在渠道内列出待审批的工具名称与序号。白名单发送者 MUST 用 `/approve <序号>` 或 `/reject <序号>` 给出决策，系统 MUST 按决策恢复同一次运行。序号无效或已过期时系统 MUST 返回可读原因。待审批期间收到新的文本指令时，系统 MUST 按新消息处理并放弃待审批调用。

#### Scenario: 写工具触发审批并列出序号

- **GIVEN** 智能体在处理指令时需要调用写工具
- **WHEN** 系统等待审批
- **THEN** 系统 MUST 在渠道内列出待审批的工具名称与序号
- **AND** 系统 MUST 暂停该次运行

#### Scenario: 批准后恢复运行

- **GIVEN** 渠道内存在待审批的写工具
- **WHEN** 白名单发送者发送 `/approve <序号>`
- **THEN** 系统 MUST 批准该调用并恢复同一次运行

#### Scenario: 拒绝后回传拒绝结果

- **GIVEN** 渠道内存在待审批的写工具
- **WHEN** 白名单发送者发送 `/reject <序号>`
- **THEN** 系统 MUST 拒绝该调用并把拒绝结果回传给智能体

#### Scenario: 无效序号返回原因

- **WHEN** 白名单发送者发送的序号无效或已过期
- **THEN** 系统 MUST 返回可读原因
- **AND** 系统 MUST NOT 改变任何待审批状态

#### Scenario: 新指令放弃待审批

- **GIVEN** 渠道内存在待审批的写工具
- **WHEN** 白名单发送者发送一条新的文本指令
- **THEN** 系统 MUST 按新消息处理
- **AND** 系统 MUST 放弃待审批调用

### Requirement: 回复与错误回传

系统 MUST 把智能体的回复发回同一渠道会话。超过渠道单条消息长度限制的回复 MUST 分段发送。处理失败时系统 MUST 回复可读原因，MUST NOT 包含凭据、URL 或平台原始错误。`/new` MUST 为该渠道会话开始新的对话。

#### Scenario: 回复发回同一会话

- **WHEN** 智能体完成对指令的处理
- **THEN** 系统 MUST 把回复发回同一渠道会话

#### Scenario: 长回复分段

- **GIVEN** 智能体的回复超过渠道单条消息长度限制
- **WHEN** 系统发送该回复
- **THEN** 系统 MUST 分段发送
- **AND** 分段 MUST 不丢失内容

#### Scenario: 失败时返回可读原因

- **WHEN** 指令处理失败
- **THEN** 系统 MUST 在渠道内回复可读原因
- **AND** 回复 MUST NOT 包含凭据、URL 或平台原始错误

#### Scenario: `/new` 开始新对话

- **WHEN** 白名单发送者发送 `/new`
- **THEN** 系统 MUST 为该渠道会话开始新的对话
- **AND** 之前的对话内容 MUST NOT 被带入新对话

### Requirement: 入站与出站的隔离

入站接收 MUST 独立于出站投递。接收失败、超时或异常 MUST NOT 影响出站投递、检测与录像，也 MUST NOT 阻塞其他渠道。入站默认关闭，未启用入站的渠道行为 MUST 与现状一致。入站配置变更 MUST 在重启后生效。

#### Scenario: 接收异常不影响出站

- **GIVEN** 某渠道的入站接收出现失败或超时
- **WHEN** 该渠道或其他渠道有出站通知
- **THEN** 出站投递 MUST 正常进行
- **AND** 检测与录像 MUST NOT 受影响

#### Scenario: 默认关闭行为不变

- **GIVEN** 渠道没有启用入站
- **WHEN** 系统运行
- **THEN** 该渠道 MUST 只按现有方式出站投递
- **AND** 系统 MUST NOT 启动入站接收

#### Scenario: 配置变更重启后生效

- **WHEN** 管理员修改入站配置
- **THEN** 系统 MUST 在重启后按新配置生效
