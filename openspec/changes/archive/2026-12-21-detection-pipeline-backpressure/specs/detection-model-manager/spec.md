# Spec Delta

## ADDED Requirements

### Requirement: 模型自动启动策略

系统 SHALL 提供模型自动启动策略，取值为按持久化状态恢复或显式不自动启动，默认 MUST 为按持久化状态恢复。无论策略取值如何，管理员主动停止的模型 MUST NOT 被自动启动。

#### Scenario: 默认策略按持久化状态恢复

- **GIVEN** 未显式配置自动启动策略
- **WHEN** Frigate 重启
- **THEN** 未被持久化停止的模型按配置启动
- **AND** 被持久化停止的模型保持 stopped

#### Scenario: 显式不自动启动

- **GIVEN** 自动启动策略为显式不自动启动
- **WHEN** Frigate 重启
- **THEN** 所有模型保持 stopped 且不启动 detector 进程
- **AND** 使用这些模型的相机暂停目标检测

#### Scenario: 策略不覆盖手动停止

- **GIVEN** 某模型由管理员主动停止并已持久化
- **WHEN** 在任何自动启动策略下重启 Frigate
- **THEN** 该模型 MUST NOT 被自动启动
- **AND** 使用该模型的相机保持暂停目标检测

#### Scenario: 非法策略值被拒绝

- **WHEN** 管理员提交未定义的自动启动策略值
- **THEN** 配置校验失败
- **AND** 提示列出允许的策略取值

### Requirement: 手动启停优先于自动启动策略

系统 SHALL 在任何自动启动策略下保持现有手动 Start 与 Stop 语义：手动 Start MUST 启动模型并清除持久化停止条目，手动 Stop MUST 停止模型并持久化停止状态。策略变更 MUST NOT 在运行中启动或停止任何模型。

#### Scenario: 不自动启动策略下手动启动

- **GIVEN** 自动启动策略为显式不自动启动
- **AND** 某模型处于 stopped
- **WHEN** 管理员对该模型点击 Start
- **THEN** 模型状态变为 starting
- **AND** 全部 detector 就绪后状态变为 running
- **AND** 使用该模型的相机恢复目标检测

#### Scenario: 手动停止后保持停止

- **GIVEN** 自动启动策略为按持久化状态恢复
- **WHEN** 管理员停止模型后重启 Frigate
- **THEN** 该模型保持 stopped
- **AND** 使用该模型的相机从启动开始暂停目标检测

#### Scenario: 策略变更不影响运行中模型

- **GIVEN** 某模型处于 running
- **WHEN** 管理员修改自动启动策略
- **THEN** 该模型状态保持 running
- **AND** 新策略在下次重启后生效

### Requirement: 治理状态纳入模型运行时统计

系统 SHALL 在模型运行时状态与统计中包含治理状态：治理启用标记、按相机分别给出的当前档位与上限及丢弃计数，以及每个 detector 的 p50、p95、p99 分位耗时。这些字段 MUST 随现有统计接口暴露，且 MUST NOT 改变现有 state、pid、inference_speed 与 detection_start 的语义。

#### Scenario: 运行中模型暴露治理状态

- **GIVEN** 模型处于 running 且治理已启用
- **WHEN** 读取现有统计接口
- **THEN** 该模型条目包含治理启用标记
- **AND** 按相机分别给出当前档位、上限与丢弃计数
- **AND** 每个 detector 的 p50、p95、p99 可见

#### Scenario: 治理未启用

- **GIVEN** 治理未启用
- **WHEN** 读取现有统计接口
- **THEN** 治理启用标记为关闭
- **AND** 档位与上限标记为不可用
- **AND** 现有统计字段照常返回

#### Scenario: 分位耗时无样本

- **GIVEN** 统计窗口内没有完成的推理
- **WHEN** 读取现有统计接口
- **THEN** 分位耗时标记为不可用
- **AND** 不返回 0 或停止前的旧值

#### Scenario: 现有字段语义不变

- **WHEN** 现有消费者读取 state、pid、inference_speed 与 detection_start
- **THEN** 取值语义与治理引入前一致
- **AND** 治理字段不影响这些字段的取值

### Requirement: 停止与故障模型的治理状态

系统 SHALL 在模型处于 starting、stopping、stopped 或 error 时清除其旧治理数值并标记为不可用，MUST NOT 在统计或模型管理页显示停止前的档位、丢弃计数或分位耗时。

#### Scenario: 停止后不显示旧治理数值

- **WHEN** 管理员停止某个模型
- **THEN** 统计中该模型的治理数值被清除并标记为不可用
- **AND** 不显示停止前的分位耗时或丢弃计数

#### Scenario: 启动失败后的治理状态

- **GIVEN** 运行时 Start 失败并进入 error
- **WHEN** 读取现有统计接口
- **THEN** 治理数值标记为不可用
- **AND** 使用该模型的相机保持暂停目标检测

#### Scenario: 重新启动后重新累计

- **WHEN** 模型重新启动并进入 running
- **THEN** 治理数值从空窗口重新累计
- **AND** 不沿用停止前的计数与分位值

### Requirement: 模型管理页展示治理状态

系统 SHALL 在模型管理页的模型条目显示治理状态：治理是否启用、绑定相机各自的当前档位与上限及丢弃计数，以及该模型的分位耗时；数值不可用时 SHALL 显示明确的未知状态。

#### Scenario: 显示治理状态

- **WHEN** 管理员打开模型管理页
- **THEN** 每个模型条目显示治理启用状态
- **AND** 列出绑定相机各自的档位、上限与丢弃计数
- **AND** 显示该模型的分位耗时

#### Scenario: 治理数值不可用

- **GIVEN** 某模型的治理数值不可用
- **WHEN** 管理员查看该条目
- **THEN** 对应字段显示明确的未知状态
- **AND** 条目其余字段仍然可用

#### Scenario: 已停止模型不显示旧值

- **GIVEN** 某模型处于 stopped
- **WHEN** 管理员查看该条目
- **THEN** 不显示停止前的治理数值
- **AND** 治理字段显示为不可用

## MODIFIED Requirements

### Requirement: 停止状态持久化

系统 SHALL 将管理员主动停止的模型状态持久化到 config 目录的运行时状态文件，并在 Frigate 重启后恢复停止状态和相关相机的暂停状态。持久化条目 SHALL 包含模型配置指纹；当模型路径、设备或输入参数变化导致指纹不匹配时，系统 SHALL 忽略旧条目并按当前自动启动策略处理该模型。Start 请求 SHALL 清除对应停止条目；启动失败产生的 error SHALL NOT 持久化为停止。任何自动启动策略下，管理员主动停止的模型 MUST NOT 被自动启动。

#### Scenario: 重启后保持停止

- **WHEN** 管理员停止模型后重启 Frigate
- **THEN** 该模型不会自动启动
- **AND** 模型状态显示为 stopped
- **AND** 使用该模型的相机从启动开始暂停目标检测
- **AND** 任何自动启动策略下该模型都不会被自动启动

#### Scenario: 启动后清除持久化

- **WHEN** 管理员启动一个已持久化停止的模型
- **THEN** 系统清除该 scene 的停止条目
- **AND** 后续重启按当前自动启动策略决定是否启动该模型

#### Scenario: 配置变化使旧状态失效

- **WHEN** 停止模型的 path、devices 或输入参数被修改后重启 Frigate
- **THEN** 旧停止条目的指纹不匹配
- **AND** 系统忽略该条目并按当前自动启动策略处理新配置

#### Scenario: 状态文件损坏

- **WHEN** 状态文件缺失或 JSON 损坏
- **THEN** 系统按未停止处理并遵循当前自动启动策略
- **AND** 记录错误但不阻止 Frigate 启动
