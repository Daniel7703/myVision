# chat-artifacts Specification

## Purpose

定义聊天产物的登记模型、受控创建、存储与原子写入、读取与鉴权、状态解析、配额、删除与过期清理，使视频、图片与文档类结果可以被安全地引用、预览与回收。

## Requirements

### Requirement: 产物登记模型

系统 SHALL 以 `ChatArtifact` 表持久化会话产物。每条 MUST 含唯一 id、`conversation_id`、可选 `message_id`、`kind`、`name`、`media_type`、`storage_path`、`size_bytes`、`status`、`cameras`、`preview`、`created_at` 与 `expires_at`。`kind` MUST 取自固定集合：video、image、docx、xlsx、pdf、markdown、yaml、json。状态 MUST 取自 queued、ready、failed。

#### Scenario: 登记字段完整

- **WHEN** 一个文档产物创建成功
- **THEN** 数据库中存在对应行，包含会话、类型、MIME、大小、状态、摄像头集合与过期时间，且 `storage_path` 指向会话目录内

#### Scenario: 未知类型被拒绝

- **WHEN** 创建请求使用固定集合之外的 `kind`
- **THEN** 创建失败并返回可读错误，数据库与磁盘都不产生记录

### Requirement: 产物只能由受控工具创建

产物 MUST 只由服务端已注册工具创建，客户端 MUST NOT 直接提交存储路径或文件内容。创建时存储路径与文件名 MUST 由服务端根据会话 id、产物 id 与类型生成。工具 MUST 校验调用者的会话上下文与摄像头范围，缺少会话上下文时 MUST 创建失败。

#### Scenario: 工具在会话上下文中创建

- **WHEN** 助手在某个会话中调用文档生成工具
- **THEN** 产物绑定该会话，并记录本次调用允许的摄像头集合

#### Scenario: 缺少会话上下文

- **WHEN** 工具调用无法解析出会话 id
- **THEN** 创建失败，不写入文件，并向调用者返回可读错误

### Requirement: 存储位置与原子写

产物文件 MUST 存放在 `BASE_DIR/chat-artifacts/<conversation_id>/` 目录内，文件名 MUST 为 `<artifact_id>.<ext>`。写入 MUST 先写同目录临时文件再原子替换，失败时 MUST NOT 留下半成品或登记行。目录穿越、绝对路径与 `..` MUST 被拒绝。

#### Scenario: 写入使用临时文件

- **WHEN** 文档生成工具写出一个文件
- **THEN** 最终文件通过原子替换出现，同目录不残留临时文件

#### Scenario: 写入失败不登记

- **WHEN** 磁盘写入或替换失败
- **THEN** 数据库不产生产物行，调用者收到可读错误

#### Scenario: 拒绝越界路径

- **WHEN** 解析出的存储路径落在会话目录之外
- **THEN** 创建被拒绝，且不读取或写入该路径

### Requirement: 产物读取端点与响应头

系统 SHALL 提供 `GET /chat/artifacts/{artifact_id}/content` 读取产物。响应 MUST 使用登记表中的 `media_type`，并设置 `Content-Disposition: inline`；带 `download=1` 时 MUST 改为 attachment。文本类与 PDF MUST 支持 Range 请求。不存在的产物 MUST 返回 404，且响应 MUST NOT 泄露存储路径。

#### Scenario: 内联读取

- **WHEN** 所有者请求一个 PDF 产物的内容
- **THEN** 响应带有 `application/pdf` 与 `Content-Disposition: inline`，浏览器可内联显示

#### Scenario: 下载产物

- **WHEN** 所有者请求内容并带 `download=1`
- **THEN** 响应带有 attachment 的 `Content-Disposition`，文件名使用登记的名称

#### Scenario: 分页读取

- **WHEN** PDF 阅读器发起带 Range 的请求
- **THEN** 服务端返回对应字节区间与正确的范围响应头

#### Scenario: 产物不存在

- **WHEN** 请求一个不存在的产物 id
- **THEN** 返回 404，响应正文不包含存储路径或目录结构

### Requirement: 产物鉴权为会话归属加摄像头集合

读取、删除与列出产物 MUST 同时校验会话归属与摄像头集合。非会话所有者且非 admin MUST 被拒绝。产物关联的任一摄像头不在调用者允许集合内时 MUST 拒绝。为不泄露存在性，无权访问的产物 SHOULD 返回 404 而不是 403。

#### Scenario: 所有者读取

- **WHEN** 会话所有者请求该会话的产物
- **THEN** 请求通过会话归属检查并按摄像头集合复核后返回内容

#### Scenario: 其他用户访问

- **WHEN** 非所有者且非 admin 的用户请求该产物
- **THEN** 请求被拒绝，且不返回产物内容或元数据

#### Scenario: 摄像头越权

- **WHEN** 产物关联的摄像头不在调用者允许集合内
- **THEN** 请求被拒绝，且不返回产物内容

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

### Requirement: 单会话配额

系统 MUST 限制单会话产物数量与总字节数，默认 100 个与 200 MB，并 MUST 支持配置覆盖。超限时创建 MUST 失败并返回可读错误，MUST NOT 写入文件或登记行。

#### Scenario: 超出数量配额

- **WHEN** 会话已有 100 个产物并尝试再创建一个
- **THEN** 创建失败，错误说明数量上限，磁盘不新增文件

#### Scenario: 超出容量配额

- **WHEN** 新产物会使会话总字节数超过 200 MB
- **THEN** 创建失败，错误说明容量上限，磁盘不新增文件

#### Scenario: 配额内创建

- **WHEN** 数量与容量都未超限
- **THEN** 产物正常创建并计入会话用量

### Requirement: 产物删除

产物所有者或 admin SHALL 能通过 `DELETE /chat/artifacts/{artifact_id}` 删除单个产物。删除 MUST 幂等：不存在时仍返回成功。删除 MUST 同时移除登记行与文件，文件缺失 MUST 视为成功。

#### Scenario: 删除成功

- **WHEN** 所有者删除自己的产物
- **THEN** 登记行与文件都被移除，后续读取返回 404

#### Scenario: 重复删除

- **WHEN** 对已删除的产物再次发起删除
- **THEN** 返回成功，且不产生错误或残留文件

#### Scenario: 文件已缺失

- **WHEN** 登记行存在但文件已被外部移除
- **THEN** 删除仍成功并清理登记行

### Requirement: 过期与清理

产物 SHALL 有 `expires_at`。默认 TTL 为 30 天，配置为 0 时 MUST 表示永久。系统 MUST 在读取产物列表或内容时惰性清理过期产物，并 MUST 在启动时扫描一次。清理 MUST 删除登记行与文件，单个失败 MUST NOT 中止其余清理。

#### Scenario: 过期产物不可读

- **WHEN** 产物已超过 `expires_at`
- **THEN** 读取返回 404，登记行与文件在本次请求中被清理

#### Scenario: 永久保留

- **WHEN** TTL 配置为 0
- **THEN** 产物不因时间被清理，`expires_at` 为空

#### Scenario: 启动扫描

- **WHEN** Frigate 启动并完成数据库迁移
- **THEN** 系统扫描并清理所有已过期产物，单项失败只记录日志

### Requirement: 产物列表按会话返回

`GET /chat/artifacts?conversation_id=` SHALL 返回该会话的产物摘要列表，按创建时间升序。摘要 MUST 含 id、name、kind、status、size_bytes、created_at 与所属 `message_id`，MUST NOT 含存储路径。

#### Scenario: 列表只含本会话

- **WHEN** 所有者请求某个会话的产物列表
- **THEN** 只返回该会话的行，不包含其他会话或其他用户的产物

#### Scenario: 摘要不含路径

- **WHEN** 客户端读取产物列表
- **THEN** 响应中没有 `storage_path` 或服务器目录信息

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
