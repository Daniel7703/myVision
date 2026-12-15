# flow-counting Specification

## Purpose
规定人物与车辆流量计数的计数线配置、跨线方向判定、防抖去重、时间桶持久化、统计查询与实时发布、界面展示与叠加以及数据清理行为，默认关闭且不改变既有功能。

## Requirements
### Requirement: 计数线可按摄像头配置

系统 SHALL 允许在摄像头配置中定义零到多条计数线，每条计数线包含名称、两个端点坐标、允许统计的标签集合、方向名称与锚点方式。

#### Scenario: 定义单条计数线

- **WHEN** 配置中为摄像头 `gate` 定义计数线 `entrance`，端点为 `(0.1, 0.5)` 与 `(0.9, 0.5)`，标签为 `person`
- **THEN** 配置 MUST 加载成功
- **AND** 该计数线 MUST 参与该摄像头的跨线判定

#### Scenario: 端点数量非法

- **WHEN** 某条计数线的端点不是恰好两个
- **THEN** 配置校验 MUST 失败并指出该计数线
- **AND** 系统 MUST NOT 以该计数线进行计数

#### Scenario: 坐标超出画面范围

- **WHEN** 某条计数线的端点坐标不在 0 到 1 之间
- **THEN** 配置校验 MUST 失败

#### Scenario: 未定义任何计数线

- **WHEN** 摄像头配置中没有计数线
- **THEN** 系统 MUST 不为该摄像头执行跨线判定
- **AND** 其他摄像头与既有事件功能 MUST 不受影响

### Requirement: 跨线判定按方向计数

系统 SHALL 基于跟踪目标逐帧的位置判定其是否跨越计数线，并按跨越方向分别计数。

#### Scenario: 正向跨越

- **WHEN** 标签为 `person` 的目标从计数线的一侧移动到另一侧，且移动方向与配置的正向一致
- **THEN** 系统 MUST 为该摄像头、该计数线、该方向、该标签记录一次通过
- **AND** 反向计数 MUST NOT 增加

#### Scenario: 反向跨越

- **WHEN** 同一目标从另一侧返回并跨越计数线
- **THEN** 系统 MUST 为反方向记录一次通过

#### Scenario: 标签不匹配

- **WHEN** 跨越计数线的目标标签不在该计数线的标签集合内
- **THEN** 系统 MUST NOT 计数

#### Scenario: 锚点方式

- **WHEN** 计数线锚点配置为框底边中点
- **THEN** 判定 MUST 使用目标框底边中点作为位置
- **AND** 锚点配置为几何中心时 MUST 使用框中心

### Requirement: 抖动与重复通过被抑制

系统 SHALL 使用迟滞带与冷却时间，避免目标在计数线附近抖动或短时间折返造成重复计数。

#### Scenario: 目标在线上抖动

- **WHEN** 目标在计数线附近小幅前后移动，但未越过迟滞带
- **THEN** 系统 MUST NOT 记录通过

#### Scenario: 跨越后在冷却时间内返回

- **WHEN** 目标完成一次跨越后在冷却时间内反向跨越
- **THEN** 系统 MUST NOT 记录第二次通过
- **AND** 冷却时间结束后再次跨越 MUST 正常计数

#### Scenario: 目标结束

- **WHEN** 跟踪目标结束
- **THEN** 系统 MUST 清理该目标的跨线判定状态
- **AND** 后续同 ID 的新目标 MUST 从无历史状态开始

### Requirement: 计数结果按时间桶聚合持久化

系统 SHALL 按摄像头、计数线、方向、标签和小时桶持久化累计通过次数。

#### Scenario: 同一小时内多次通过

- **WHEN** 同一摄像头、计数线、方向、标签在一小时内发生多次通过
- **THEN** 系统 MUST 在该小时桶上累加计数
- **AND** 数据库 MUST 只保留一条对应记录

#### Scenario: 跨小时

- **WHEN** 通过发生在两个不同的小时
- **THEN** 系统 MUST 写入两个不同的小时桶记录

#### Scenario: 服务重启

- **WHEN** Frigate 重启后继续产生通过
- **THEN** 已有小时桶计数 MUST 在原值上继续累加
- **AND** 重启 MUST NOT 清零历史计数

### Requirement: 统计查询 API 返回总量与时间序列

系统 SHALL 提供查询接口，按摄像头、计数线、方向、标签和时间范围返回聚合总量与时间序列。

#### Scenario: 查询单条计数线

- **WHEN** 客户端请求指定摄像头与计数线在过去 24 小时的数据
- **THEN** 响应 MUST 包含该范围内的总通过次数
- **AND** 响应 MUST 包含按时间桶排列的序列

#### Scenario: 按方向拆分

- **WHEN** 请求未指定方向
- **THEN** 响应 MUST 按方向分别给出计数
- **AND** 总量 MUST 等于各方向计数之和

#### Scenario: 按天聚合

- **WHEN** 请求指定按天聚合
- **THEN** 响应 MUST 把小时桶按请求时区合并为天
- **AND** 跨夏令时切换的日期 MUST 使用正确的小时数

#### Scenario: 摄像头权限

- **WHEN** 无权限访问某摄像头的用户请求该摄像头的统计
- **THEN** 响应 MUST NOT 包含该摄像头的数据

### Requirement: 计数线定义可查询

系统 SHALL 提供接口返回已启用摄像头的计数线定义，供界面叠加与筛选。

#### Scenario: 查询计数线

- **WHEN** 客户端请求计数线列表
- **THEN** 响应 MUST 包含每条线的名称、端点坐标、方向名称、标签与锚点
- **AND** 响应 MUST 只包含请求者有权访问的摄像头

### Requirement: 实时计数通过 WebSocket 与 MQTT 发布

系统 SHALL 在产生通过计数时向已连接的客户端与 MQTT 订阅者发布结果。

#### Scenario: WebSocket 推送

- **WHEN** 某条计数线新增一次通过
- **THEN** 系统 MUST 通过 WebSocket 主题 `flow_counting` 广播该通过
- **AND** 载荷 MUST 包含摄像头、计数线、方向、标签、时间桶与累计值
- **AND** 无该摄像头权限的客户端 MUST NOT 收到该消息

#### Scenario: MQTT 发布

- **WHEN** MQTT 已启用且某条计数线新增一次通过
- **THEN** 系统 MUST 发布到 `frigate/<camera>/flow/<line>/<direction>`
- **AND** 消息 MUST 包含累计值

#### Scenario: MQTT 未启用

- **WHEN** MQTT 未启用
- **THEN** 系统 MUST NOT 因 MQTT 发布失败而中断计数

### Requirement: 统计界面展示流量与方向拆分

系统 SHALL 提供界面展示所选摄像头与计数线的通过总量、方向拆分和时间序列。

#### Scenario: 查看流量曲线

- **WHEN** 用户在统计界面选择摄像头、计数线与时间范围
- **THEN** 界面 MUST 展示对应的通过总量与时间序列图

#### Scenario: 切换方向与粒度

- **WHEN** 用户切换方向筛选或按小时/按天粒度
- **THEN** 界面 MUST 按所选条件刷新数据

#### Scenario: 无数据

- **WHEN** 所选范围内没有计数数据
- **THEN** 界面 MUST 显示空状态说明
- **AND** MUST NOT 显示错误

#### Scenario: 界面文案

- **WHEN** 界面语言为中文或英文
- **THEN** 统计页面的所有可见文案 MUST 使用对应语言的翻译键

### Requirement: 计数线可在配置界面编辑并叠加显示

系统 SHALL 允许在配置界面中增删改计数线，并在摄像头画面上叠加显示线段与方向。

#### Scenario: 编辑计数线

- **WHEN** 用户在配置界面修改计数线端点或方向名称并保存
- **THEN** 配置 MUST 持久化
- **AND** 运行时 MUST 使用更新后的计数线

#### Scenario: 画面叠加

- **WHEN** 用户查看摄像头画面或配置画面
- **THEN** 已配置的计数线 MUST 以线段形式显示
- **AND** 方向 MUST 有可见标识

### Requirement: 计数能力默认关闭且不改变既有行为

系统 SHALL 默认不启用计数线，且启用后不影响事件、审阅、区域与录像的既有语义。

#### Scenario: 默认配置

- **WHEN** 使用未包含计数线配置的现有配置启动
- **THEN** 系统 MUST 正常启动
- **AND** MUST NOT 执行跨线判定
- **AND** MUST NOT 写入计数记录

#### Scenario: 启用计数

- **WHEN** 用户启用计数线
- **THEN** 既有事件与审阅行为 MUST 保持不变
- **AND** 计数 MUST 作为独立数据并行产生

### Requirement: 计数数据按保留策略清理

系统 SHALL 按可配置的保留天数清理过期的计数聚合数据。

#### Scenario: 清理过期数据

- **WHEN** 计数记录超过保留天数
- **THEN** 清理任务 MUST 删除这些记录
- **AND** 未过期的记录 MUST 保留

#### Scenario: 保留期未配置

- **WHEN** 未单独配置计数保留期
- **THEN** 系统 MUST 使用默认保留期
- **AND** MUST NOT 删除默认保留期内的数据

### Requirement: 计数线标签通过开关列表选择

系统 SHALL 在配置界面中使用与目标追踪一致的开关列表选择每条计数线的计数标签，候选标签来自检测模型与已跟踪标签，空集合表示统计所有跟踪标签。

#### Scenario: 开关列表呈现

- **WHEN** 用户展开某条计数线的标签选择器
- **THEN** 可用标签 MUST 以可折叠开关列表呈现
- **AND** 列表 MUST 显示已选数量摘要并支持按显示名称搜索
- **AND** 标签名称 MUST 使用界面语言显示
- **AND** 界面 MUST NOT 要求用户输入逗号分隔的标签文本

#### Scenario: 候选标签来源

- **WHEN** 标签选择器展开
- **THEN** 候选标签 MUST 包含检测模型 labelmap 中的标签
- **AND** 候选标签 MUST 包含全局与当前摄像头 `objects.track` 中的标签
- **AND** 候选标签 MUST 包含该摄像头任意计数线已配置的标签

#### Scenario: 保留既有标签

- **WHEN** 某条计数线配置了不在当前模型 labelmap 和 `objects.track` 中的标签
- **THEN** 该标签 MUST 仍以已开启的开关显示
- **AND** 用户 MUST 能通过关闭开关移除该标签
- **AND** 保存 MUST NOT 静默丢弃该标签

#### Scenario: 清空标签集合

- **WHEN** 用户关闭某条计数线的全部标签开关并保存
- **THEN** 该计数线 MUST 统计所有跟踪标签
- **AND** 界面 MUST 提示留空表示统计所有跟踪标签

#### Scenario: 保存标签选择

- **WHEN** 用户切换某条计数线的标签开关并保存
- **THEN** 配置 MUST 以标签数组持久化所选标签
- **AND** 运行时 MUST 只统计所选标签的跨越

