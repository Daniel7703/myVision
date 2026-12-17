# Spec Delta

## MODIFIED Requirements

### Requirement: 早期触发不等待 Review 结束

系统 SHALL 在 Review 的 new 或 update 阶段评估快速研判触发条件，不得等待 Review 的告警或检测 cutoff。触发条件 MUST 要求至少一个活跃的人物跟踪，并满足以下任一条件：配置的限制区域与 Review 区域相交，或同时存在至少两个人物跟踪。系统 MUST 在至少 4 张 preview 帧可用后发起尝试；等待窗口内帧数不足时 MUST 放弃本次尝试，并在仍有剩余尝试次数时按重试策略调度下一次尝试。

#### Scenario: 人物进入限制区域

- **WHEN** Review 中包含人物，且人物所在区域与配置的限制区域相交
- **THEN** 系统 SHALL 在 Review 尚未结束时评估快速研判
- **AND** MUST NOT 等待 Review 结束

#### Scenario: 两人同时出现

- **WHEN** Review 中同时存在至少两个人物跟踪
- **THEN** 系统 SHALL 把该 Review 视为可触发
- **AND** 两个人物跟踪作为两人互动的低成本近似，不要求额外的距离模型

#### Scenario: 帧数不足

- **WHEN** 触发条件满足但在等待窗口内不足 4 张 preview 帧
- **THEN** 系统 MUST 放弃本次尝试
- **AND** MUST 记录可读的状态，不得使用不足的帧发起请求
- **AND** 若仍有剩余尝试次数，MUST 按配置的 `interval` 调度下一次尝试

#### Scenario: 没有人物或区域不匹配

- **WHEN** Review 中没有人物跟踪，或配置了限制区域但 Review 区域不相交
- **THEN** 系统 MUST NOT 发起快速研判

### Requirement: 去重与冷却

系统 SHALL 保证同一相机同一时刻最多有一个在途快速研判请求，并保证同一相机任意两次快速研判启动之间至少间隔相机配置的 `interval`（默认 5 秒）。同一 Review 最多进行 `max_attempts` 次尝试（默认 5 次），每次尝试结束后按 `interval` 调度后续尝试，直到出现 `needs_review=true`、达到最大次数或 Review 结束。同一 Review 的行为通知 MUST 只发送一次，最新一次尝试的结果 MUST 覆盖旧结果。

#### Scenario: 相机已有在途请求

- **WHEN** 同一相机已有快速研判在等待帧或等待模型
- **THEN** 新的触发 MUST 被忽略或合并
- **AND** MUST NOT 启动第二个并发模型请求

#### Scenario: 周期重试

- **WHEN** 一次尝试以超时、失败、跳过或无行为结论结束，且仍有剩余尝试次数
- **THEN** 系统 MUST 在配置的 `interval` 后再次评估该 Review
- **AND** 每次重试 MUST 使用最新的 Review 数据和当前相机配置

#### Scenario: 命中后停止

- **WHEN** 某次尝试返回 `needs_review=true`
- **THEN** 系统 MUST 停止为该 Review 调度新的尝试
- **AND** MUST 保留该次结果

#### Scenario: 达到最大次数

- **WHEN** 同一 Review 的尝试次数达到 `max_attempts`
- **THEN** 系统 MUST 停止重试
- **AND** MUST 保留最后一次结果和状态

#### Scenario: 冷却窗口内再次触发

- **WHEN** 同一相机在上一次快速研判启动后的 `interval` 内再次满足触发条件
- **THEN** 系统 MUST NOT 发起新的快速研判
- **AND** 已有结果 MUST 保持可用
- **AND** 在该 `interval` 结束后 MUST 按最新配置和 Review 数据重新评估

#### Scenario: 同一 Review 重复更新

- **WHEN** 同一 Review 因对象或区域变化收到多次 update
- **THEN** 系统 MUST 合并最新数据，且 MUST NOT 启动并发的第二请求
- **AND** 最终 MUST 只保留最新一次尝试的快速研判结果

#### Scenario: 重试后通知去重

- **WHEN** 同一 Review 的多次尝试中只有一次返回 `needs_review=true`
- **THEN** 系统 MUST 只发送一次快速研判通知
- **AND** 后续尝试 MUST NOT 重复通知

### Requirement: 失败隔离与状态

快速研判 SHALL 使用明确的状态区分成功、超时、失败、不可用和跳过。失败或超时 MUST NOT 返回部分候选或影响 Review 的其余处理；下一次符合条件且已超过同一相机 `interval` 的 Review MUST 可以重新尝试。

#### Scenario: 模型请求失败

- **WHEN** 模型请求返回错误或网络异常
- **THEN** 系统 MUST 把状态记录为失败
- **AND** MUST NOT 写入部分行为结果

#### Scenario: 后续 Review 重试

- **WHEN** 一次快速研判失败且距离该相机上次启动已超过 `interval`
- **THEN** 后续满足触发条件的 Review MUST 可以发起新的请求

#### Scenario: 失败不影响完整摘要

- **WHEN** 快速研判失败或超时
- **THEN** Review 结束后的完整摘要路径 MUST 继续正常工作
- **AND** 不得因为快速研判失败而取消完整摘要

### Requirement: 长时间 Review 周期性重新研判

系统 SHALL 在 Review 持续期间周期性重新评估快速研判，而不是只在首次 new 或 update 时尝试。每次重试 MUST 使用该 Review 的最新数据和当前相机配置；Review 结束后 MUST 停止调度，且 MUST NOT 为该 Review 启动新的尝试。

#### Scenario: 长时间 Review 后续出现行为

- **WHEN** 一条 Review 持续超过配置的 `interval`，且后续帧出现可疑行为
- **THEN** 系统 MUST 在后续尝试中重新读取最新 preview 帧并研判
- **AND** 结果 MUST 写入该 Review 的快速研判数据

#### Scenario: Review 结束

- **WHEN** Review 进入结束状态
- **THEN** 系统 MUST 取消尚未触发的重试
- **AND** MUST NOT 为该 Review 启动新的尝试

#### Scenario: 配置变更

- **WHEN** 相机在 Review 期间修改了快速研判配置
- **THEN** 后续重试 MUST 使用当前的启用状态、`interval`、最大次数和模型超时
- **AND** 关闭快速研判后 MUST 停止调度新尝试

#### Scenario: 新 update 到达

- **WHEN** 重试计划已存在时同一 Review 又收到 update
- **THEN** 系统 MUST 更新该 Review 的最新数据
- **AND** MUST NOT 启动并发的第二请求

### Requirement: 快速研判 worker 不阻塞进程关闭

快速研判的模型调用 SHALL 在固定 2 个后台 worker 中执行，worker MUST NOT 阻止进程退出。正常运行期间，快速研判的触发、取帧、超时、重试、启动间隔限制、单飞和输出语义 MUST 保持不变。进程关闭时，系统 MUST 停止接受新的快速研判任务、取消尚未开始的任务，并释放对应 Review 的 in-flight 状态；正在执行的模型调用 MUST 在既有模型超时或固定关闭等待时间后放弃等待。系统 MUST NOT 因为 provider 不响应超时而无限阻塞进程退出。

#### Scenario: 关闭时取消排队任务

- **WHEN** 维护进程开始关闭且 fast triage 队列中仍有待处理任务
- **THEN** 系统 MUST 取消这些任务并释放对应 Review 的 in-flight 状态
- **AND** MUST NOT 启动新的快速研判

#### Scenario: 关闭时已有模型调用

- **WHEN** 维护进程关闭时已有快速研判模型调用在执行且 provider 不响应超时
- **THEN** 系统 MUST 在固定关闭等待时间后停止等待
- **AND** 进程退出 MUST NOT 被该 worker 无限阻塞

#### Scenario: 正常运行

- **WHEN** 系统未关闭
- **THEN** 快速研判 MUST 继续使用固定的 2 个 worker
- **AND** 既有触发、重试、启动间隔限制、超时和输出行为 MUST 保持不变

## REMOVED Requirements

### Requirement: 快速研判时延上限

**Reason**: 快速研判不再提供独立的 `total_budget` 配置，改用固定的取帧等待上限与相机模型超时约束单次尝试。

**Migration**: 删除 `total_budget` 配置及总预算与模型超时的大小关系校验；无需字段兼容。

## ADDED Requirements

### Requirement: 快速研判时延约束

系统 SHALL 在后台执行快速研判，并按固定的取帧等待上限和相机配置的模型超时结束；取帧等待上限 MUST 为 4 秒，模型超时默认 MUST 为 10 秒且允许在 1 到 60 秒内配置。系统 MUST 为模型调用设置硬超时；超时后 MUST 记录超时状态并丢弃迟到的模型结果。快速研判 MUST NOT 延长 Review 生命周期或延迟完整摘要，且 MUST NOT 要求额外配置总预算。

#### Scenario: 正常返回

- **WHEN** 模型在配置的模型超时内返回合法结果
- **THEN** 系统 MUST 保存快速研判结果
- **AND** 实际耗时 MUST 记录在结果中

#### Scenario: 模型超时

- **WHEN** 模型在配置的模型超时内没有返回结果
- **THEN** 系统 MUST 把状态记录为超时
- **AND** 迟到的响应 MUST NOT 覆盖该状态或触发通知

#### Scenario: 使用相机配置的模型超时

- **WHEN** 相机配置了自定义的模型超时
- **THEN** 系统 MUST 使用该相机的模型超时限制本次模型调用
- **AND** 取帧阶段 MUST 继续最多等待 4 秒
- **AND** 系统 MUST NOT 要求额外配置总预算

#### Scenario: 不阻塞 Review

- **WHEN** 快速研判正在等待帧或模型响应
- **THEN** Review 维护、结束和完整摘要 MUST 继续独立运行
