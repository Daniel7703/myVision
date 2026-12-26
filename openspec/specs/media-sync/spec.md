# media-sync Specification

## Purpose

规定媒体同步页面的重置模式、删除前风险确认、按媒体类型彻底删除文件与数据库引用，以及导出保护和结果报告行为。

## Requirements

### Requirement: 重置模式与普通选项互斥

媒体同步页面 SHALL 提供重置模式开关。开启重置模式时，试运行、强制执行和详细模式 MUST 自动关闭并不可操作；关闭重置模式后，这三项 MUST 保持关闭并恢复可操作。

#### Scenario: 开启重置模式

- **WHEN** 用户在媒体同步页面开启重置模式
- **THEN** 试运行、强制执行和详细模式 MUST 变为关闭状态
- **AND** 这三个开关 MUST 不可操作
- **AND** 页面 MUST 明确提示重置模式会永久删除所选媒体

#### Scenario: 关闭重置模式

- **WHEN** 用户关闭重置模式
- **THEN** 试运行、强制执行和详细模式 MUST 保持关闭
- **AND** 这三个开关 MUST 恢复可操作

#### Scenario: 任务运行中

- **WHEN** 媒体同步任务处于排队或运行状态
- **THEN** 重置模式开关 MUST 不可操作

### Requirement: 删除前风险确认

重置模式下点击“开始同步”时，系统 SHALL 先显示风险确认对话框，列出所选媒体类型，说明将永久删除对应文件和数据库记录/引用且不可撤销。只有用户确认后才可提交请求。

#### Scenario: 显示风险确认

- **WHEN** 重置模式已开启且用户点击“开始同步”
- **THEN** 系统 MUST 显示包含所选媒体类型的确认对话框
- **AND** 对话框 MUST 说明删除不可撤销
- **AND** 确认按钮 MUST 使用破坏性操作样式

#### Scenario: 取消确认

- **WHEN** 用户在风险确认对话框中取消
- **THEN** 系统 MUST NOT 发送媒体同步请求
- **AND** 页面 MUST 保持重置模式和媒体类型选择不变

#### Scenario: 确认删除

- **WHEN** 用户在风险确认对话框中确认
- **THEN** 系统 MUST 提交 `reset=true` 且 `dry_run=false`、`force=false`、`verbose=false` 的同步请求
- **AND** 所选媒体类型 MUST 原样提交

### Requirement: 重置请求校验与权限

`POST /api/media/sync` SHALL 接受 `reset` 布尔字段。`reset=true` 时，请求 MUST 同时满足 `dry_run=false`、`force=false`、`verbose=false`，否则系统 MUST 返回 422 且不得创建任务；该端点 MUST 继续仅允许管理员调用。

#### Scenario: 合法重置请求

- **WHEN** 管理员提交 `reset=true`、三个普通选项均为 false 且媒体类型合法
- **THEN** 系统 MUST 创建重置任务并返回 202
- **AND** 后续任务状态 MUST 包含 `reset=true`

#### Scenario: 互斥参数冲突

- **WHEN** 请求包含 `reset=true` 且任一普通选项为 true
- **THEN** 系统 MUST 返回 422
- **AND** MUST NOT 创建或启动任务

#### Scenario: 非管理员调用

- **WHEN** 非管理员用户提交重置请求
- **THEN** 系统 MUST 拒绝请求
- **AND** MUST NOT 删除任何文件或数据库记录

### Requirement: 按媒体类型彻底删除

重置任务 SHALL 忽略孤立文件判定和安全阈值，删除所选媒体类型的全部符合条件文件，并清理对应数据库记录或引用。重置 `all` 时 MUST 覆盖所有媒体类型。

#### Scenario: 重置事件快照

- **WHEN** 重置类型包含 `event_snapshots`
- **THEN** 系统 MUST 删除全部事件快照文件
- **AND** 系统 MUST 将相关事件的 `has_snapshot` 置为 false
- **AND** 事件本身 MUST 保留

#### Scenario: 重置事件缩略图

- **WHEN** 重置类型包含 `event_thumbnails`
- **THEN** 系统 MUST 删除全部事件缩略图文件
- **AND** 系统 MUST 清空相关事件的缩略图字段
- **AND** 事件本身 MUST 保留

#### Scenario: 重置核查缩略图

- **WHEN** 重置类型包含 `review_thumbnails`
- **THEN** 系统 MUST 删除全部核查缩略图文件
- **AND** 系统 MUST 删除全部核查记录及用户核查状态，包括尚未结束的核查记录

#### Scenario: 重置预览

- **WHEN** 重置类型包含 `previews`
- **THEN** 系统 MUST 删除全部预览文件
- **AND** 系统 MUST 删除对应预览记录

#### Scenario: 重置导出

- **WHEN** 重置类型包含 `exports`
- **THEN** 系统 MUST 删除全部导出视频和缩略图文件
- **AND** 系统 MUST 删除对应导出记录
- **AND** 导出案例 MUST 保留

#### Scenario: 重置录像

- **WHEN** 重置类型包含 `recordings`
- **THEN** 系统 MUST 删除全部录像文件和 `Recordings` 记录，包括正在写入的录像段
- **AND** 系统 MUST 将所有事件的 `has_clip` 置为 false
- **AND** 事件本身 MUST 保留
- **AND** 录像目录结构 MUST 保持可继续写入

### Requirement: 导出保护与结果报告

重置任务 SHALL 跳过进行中的导出，并在结果中报告跳过数量；录像和核查记录（包括进行中的项）MUST 全部删除，不因活动状态保留。重置结果 MUST 按媒体类型和总计返回删除文件数、删除记录数、跳过数、释放空间和错误信息。

#### Scenario: 跳过进行中的导出

- **WHEN** 重置范围内存在 `in_progress=true` 的导出
- **THEN** 系统 MUST 保留该导出及其视频和缩略图文件
- **AND** 结果 MUST 增加对应的跳过计数

#### Scenario: 部分删除失败

- **WHEN** 某个文件或数据库记录删除失败
- **THEN** 系统 MUST 继续处理其他媒体类型
- **AND** 结果 MUST 在对应媒体类型下记录错误
- **AND** 已成功删除的数量和空间 MUST 按实际结果统计

#### Scenario: 页面展示重置结果

- **WHEN** 当前任务为重置任务且已完成
- **THEN** 页面 MUST 显示重置模式标识
- **AND** 页面 MUST 使用“已删除文件”“已删除记录”“已跳过”等重置专用标签展示结果
- **AND** 页面 MUST NOT 把重置结果标记为孤立文件清理结果

### Requirement: 普通同步语义保持不变

`reset=false` 或未提供 `reset` 时，媒体同步 MUST 继续只删除数据库未引用的孤立文件，并继续遵守 50% 安全阈值、试运行、强制执行和详细模式语义。

#### Scenario: 未启用重置

- **WHEN** 用户未开启重置模式并点击“开始同步”
- **THEN** 系统 MUST 使用现有孤立文件同步流程
- **AND** MUST NOT 删除仍被数据库引用的媒体文件
- **AND** 试运行、强制执行和详细模式 MUST 按现有方式生效

### Requirement: 重置事件浏览记录

重置任务 SHALL 支持 `events` 媒体类型。选择该类型时，系统 MUST 删除全部 `Event` 记录，并删除以这些事件为来源的 `Timeline`、`TrackedTargetHit`、事件快照、事件缩略图、车牌裁剪文件和事件向量数据。删除完成后，浏览页 MUST 不再列出这些事件。

#### Scenario: 重置事件记录

- **WHEN** 重置类型包含 `events`
- **THEN** 系统 MUST 删除全部 `Event` 行
- **AND** 系统 MUST 删除 `Timeline` 中 `source_id` 指向这些事件的行
- **AND** 系统 MUST 删除 `TrackedTargetHit` 中 `event_id` 指向这些事件的行
- **AND** 系统 MUST 删除这些事件的快照、清洗快照、车牌裁剪和缩略图文件
- **AND** 系统 MUST 删除这些事件的缩略图和描述向量数据
- **AND** 浏览页 MUST 不再列出这些事件

#### Scenario: 重置全部包含事件记录

- **WHEN** 重置类型包含 `all`
- **THEN** 系统 MUST 执行 `events` 的完整删除范围
- **AND** 事件记录的删除结果 MUST 计入总计

#### Scenario: 仅重置事件记录时保护其他媒体

- **WHEN** 重置类型只包含 `events`
- **THEN** 系统 MUST 保留 `ReviewSegment` 和 `UserReviewStatus`
- **AND** 系统 MUST 保留全部 `Recordings`、`Previews`、`Export`、`ExportCase` 记录
- **AND** 系统 MUST 保留已注册人脸目录、人脸训练图和人脸 `TrackedTarget` 定义
- **AND** 系统 MUST 保留 `clips/faces/train` 下的近期人脸识别记录

### Requirement: 重置人脸近期识别记录

重置任务 SHALL 支持 `face_attempts` 媒体类型。选择该类型时，系统 MUST 删除 `clips/faces/train` 下的全部近期识别尝试文件，并 MUST 保留 `clips/faces` 下的已注册人脸目录、人脸训练图和 `TrackedTarget` 人脸定义。

#### Scenario: 重置近期人脸识别记录

- **WHEN** 重置类型包含 `face_attempts`
- **THEN** 系统 MUST 删除 `clips/faces/train` 下的全部文件
- **AND** 系统 MUST NOT 删除已注册人脸目录及其中的图片
- **AND** 系统 MUST NOT 删除 `TrackedTarget` 中的人脸定义
- **AND** 结果 MUST 报告该类型删除的文件数、记录数 0 和跳过数 0

#### Scenario: 重置全部包含近期人脸识别记录

- **WHEN** 重置类型包含 `all`
- **THEN** 系统 MUST 执行 `face_attempts` 的完整删除范围
- **AND** 近期人脸识别记录的删除结果 MUST 计入总计

#### Scenario: 近期识别记录被后续识别重新创建

- **WHEN** 重置完成后人脸识别继续运行
- **THEN** 新的识别尝试 MAY 重新写入 `clips/faces/train`
- **AND** 重置任务 MUST NOT 持续监视或自动删除重置后新产生的记录

### Requirement: 核查重置与维护器状态同步

当媒体重置删除 `review_thumbnails` 时，系统 SHALL 在删除全部 Review 记录和用户 Review 状态后通知 Review maintainer。maintainer MUST 清除每个摄像头的活动 Review 段、pending detections、indefinite events 和最近分类状态，向对应摄像头发送 `review_status` 为 `NONE`，并请求 dispatcher 删除重置前活动段或待处理段对应的 Review ID。删除操作 MUST 幂等；重置完成后创建的 Review 段 MUST 保留。重置 MUST 继续删除全部 Review 记录，包括进行中的记录，MUST NOT 因活动状态保留记录。

#### Scenario: 重置时存在活动 Review 段

- **WHEN** 媒体重置删除 `review_thumbnails`，且某个摄像头存在活动 Review 段
- **THEN** 系统删除全部 Review 记录、用户 Review 状态和缩略图
- **AND** maintainer 清除该活动段和待处理状态
- **AND** 向该摄像头发送 `review_status` 为 `NONE`
- **AND** 该旧 Review ID 不会在重置后重新出现在数据库中

#### Scenario: 重置与写库竞态

- **WHEN** maintainer 在重置期间尝试更新旧 Review 段
- **THEN** 重置完成后旧 ID 的 Review 记录 MUST 被删除
- **AND** 重置完成后新创建的 Review 段 MUST 保留

#### Scenario: 没有活动 Review 段

- **WHEN** 媒体重置删除 `review_thumbnails`，且没有活动 Review 段
- **THEN** 系统仍删除全部 Review 记录、用户 Review 状态和缩略图
- **AND** maintainer 的清空操作成功完成且不报错

### Requirement: 媒体同步状态区域仅在任务完成后显示

媒体同步设置页右侧状态区域 SHALL 默认隐藏。当前任务不存在、处于排队或运行中时，页面 MUST NOT 显示状态标题、状态、起止时间、结果或错误。任务进入成功、失败或取消等终态后，页面 MUST 显示状态区域，并保留该任务的起止时间、结果或错误；提交新的同步任务后 MUST 再次隐藏，直到新任务完成。该行为 MUST 同时适用于普通同步和重置模式。

#### Scenario: 从未执行同步

- **WHEN** 用户打开媒体同步设置页且没有任何同步任务
- **THEN** 右侧状态区域 MUST 完全隐藏
- **AND** MUST NOT 显示“状态”标题或“未运行”文案

#### Scenario: 任务排队中

- **WHEN** 同步任务已提交并处于排队状态
- **THEN** 右侧状态区域 MUST 保持隐藏
- **AND** MUST NOT 显示状态、起止时间或结果

#### Scenario: 任务运行中

- **WHEN** 同步任务处于运行状态
- **THEN** 右侧状态区域 MUST 保持隐藏
- **AND** MUST NOT 提前展示未完成的同步结果

#### Scenario: 任务成功完成

- **WHEN** 同步任务进入成功状态
- **THEN** 右侧状态区域 MUST 显示
- **AND** MUST 显示状态标题、成功状态、起止时间和可用结果

#### Scenario: 任务失败完成

- **WHEN** 同步任务进入失败状态
- **THEN** 右侧状态区域 MUST 显示
- **AND** MUST 显示状态标题、失败状态、起止时间和错误信息
- **AND** 存在部分结果时 MUST 显示部分结果

#### Scenario: 任务取消完成

- **WHEN** 同步任务进入取消状态
- **THEN** 右侧状态区域 MUST 显示
- **AND** MUST 显示状态标题、取消状态和已有起止时间

#### Scenario: 新任务提交后重新隐藏

- **WHEN** 用户在上一次同步完成后提交新的同步任务
- **THEN** 右侧状态区域 MUST 在新任务排队或运行期间隐藏
- **AND** MUST NOT 继续展示上一次任务的状态或结果

#### Scenario: 重置模式任务

- **WHEN** 用户在重置模式下提交同步任务
- **THEN** 状态区域 MUST 遵循相同的完成后显示规则
- **AND** 任务完成后 MUST 继续展示重置专用结果标签

### Requirement: 媒体同步同时管理在线边缘节点

在控制面部署模式下，媒体同步任务 SHALL 在清理控制面媒体与数据库记录的同时，向当前已注册的边缘节点下发媒体维护命令；重置模式和普通模式 MUST 均覆盖边缘节点。all-in-one 部署模式 MUST 保持仅处理本地媒体，不发送任何边缘命令。

#### Scenario: 控制面重置覆盖边缘节点

- **WHEN** 管理员在控制面模式提交重置任务且存在已注册边缘节点
- **THEN** 任务 MUST 同时执行控制面重置并向边缘节点发送相同媒体类型范围的重置命令
- **AND** 任务结果 MUST 包含控制面结果和每个边缘节点的执行状态

#### Scenario: 控制面普通同步覆盖边缘节点

- **WHEN** 管理员在控制面模式提交普通媒体同步任务且存在已注册边缘节点
- **THEN** 任务 MUST 同时执行控制面孤立文件同步并向边缘节点发送普通同步命令
- **AND** 边缘节点的孤立文件清理结果 MUST 纳入任务结果

#### Scenario: all-in-one 模式不发送边缘命令

- **WHEN** 系统运行在 all-in-one 模式并提交媒体同步或重置任务
- **THEN** 任务 MUST 只执行现有本地控制面清理流程
- **AND** MUST NOT 尝试连接或调用任何边缘节点

### Requirement: 边缘命令投递与节点状态汇总

控制面 SHALL 仅通过边缘节点当前已认证并在线连接的命令通道发送维护命令，并使用命令 ID 关联结果。离线、执行超时或返回错误的节点 MUST 被记录为对应失败或不可用状态，且 MUST NOT 阻塞控制面清理或其他节点完成，任务最终 MUST 进入终态。

#### Scenario: 在线节点返回结果

- **WHEN** 在线边缘节点收到媒体维护命令并返回该命令 ID 的结果
- **THEN** 控制面 MUST 将该结果关联到对应节点并记录成功状态及逐媒体类型统计
- **AND** 任务结果 MUST 包含该节点的删除数量、跳过数量、释放空间和错误信息

#### Scenario: 节点离线或连接中断

- **WHEN** 已注册边缘节点在任务执行时不在线或其连接中断
- **THEN** 清单中的该节点 MUST 被标记为离线或不可用
- **AND** 控制面清理和其他在线节点 MUST 继续执行
- **AND** 该节点 MUST NOT 被自动通过 SSH 执行远程删除

#### Scenario: 节点响应超时

- **WHEN** 已发送维护命令的边缘节点在任务设定的等待时限内未返回结果
- **THEN** 控制面 MUST 将该节点标记为超时或失败
- **AND** 任务 MUST 在时限后继续完成并返回部分结果
- **AND** 迟到的结果 MUST NOT 覆盖已完成的终态结果

#### Scenario: 命令结果不匹配

- **WHEN** 控制面收到不属于当前任务或节点不匹配的命令结果
- **THEN** 控制面 MUST 忽略该结果
- **AND** MUST NOT 将其计入当前节点或任务统计

### Requirement: 任务结果保留控制面字段并增加边缘明细

媒体同步任务状态与结果 SHALL 保持现有控制面结果字段及其含义兼容，同时在存在边缘节点时增加逐节点结果和边缘汇总。边缘明细 MUST 包含节点 ID、节点状态、逐媒体类型统计和错误摘要，且 MUST NOT 包含本地路径、凭据或签名 URL。

#### Scenario: 控制面与边缘结果并存

- **WHEN** 控制面模式任务完成且包含边缘节点
- **THEN** 现有按媒体类型和控制面总计字段 MUST 保持原有含义与统计范围
- **AND** 结果 MUST 包含每个边缘节点的状态和逐媒体类型明细
- **AND** 结果 MUST 包含仅汇总边缘节点成功删除数量的边缘总计

#### Scenario: 无边缘节点的控制面任务

- **WHEN** 控制面模式任务执行时没有任何已注册边缘节点
- **THEN** 任务 MUST 正常完成控制面清理
- **AND** 边缘节点列表 MUST 为空且结果 MUST 保持可读取
- **AND** 任务 MUST NOT 因无边缘节点而失败

#### Scenario: all-in-one 结果兼容

- **WHEN** all-in-one 模式任务完成
- **THEN** 任务结果 MUST 继续兼容现有控制面结果结构
- **AND** MUST NOT 要求前端展示不存在的边缘节点明细

### Requirement: 媒体同步页面展示边缘节点结果

媒体同步设置页在控制面模式任务进入终态后 SHALL 展示各边缘节点的执行状态与结果报告。页面 MUST 区分控制面结果与边缘节点结果，重置任务 MUST 继续使用重置专用标签，节点失败或离线时 MUST 展示其状态与错误摘要而不得误导为成功。

#### Scenario: 展示边缘重置结果

- **WHEN** 控制面模式重置任务完成且包含成功和失败的边缘节点
- **THEN** 页面 MUST 显示重置模式标识和重置专用结果标签
- **AND** 页面 MUST 按节点显示成功、失败或离线状态及对应删除统计
- **AND** 页面 MUST 明确区分控制面统计与边缘节点统计

#### Scenario: 展示边缘普通同步结果

- **WHEN** 控制面模式普通同步任务完成且包含边缘节点
- **THEN** 页面 MUST 显示各边缘节点的孤立文件清理结果
- **AND** 页面 MUST 按普通同步语义展示孤立文件删除与释放空间信息

#### Scenario: 运行中不提前显示节点结果

- **WHEN** 媒体同步任务仍处于排队或运行状态
- **THEN** 状态区域和边缘节点结果 MUST 保持隐藏
- **AND** 只有任务进入终态后 MUST 显示各节点最终状态和结果

#### Scenario: 单节点部分失败

- **WHEN** 某个边缘节点部分媒体类型删除失败但其他类型成功
- **THEN** 页面 MUST 显示该节点的部分成功结果和错误摘要
- **AND** 其他成功节点与控制面结果 MUST 正常展示
