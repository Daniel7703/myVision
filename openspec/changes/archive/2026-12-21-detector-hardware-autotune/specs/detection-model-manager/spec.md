# Spec Delta

## ADDED Requirements

### Requirement: 优化产物存储位置与导入校验

系统 SHALL 把优化产物保存在 `model_cache` 内的模型目录中，并沿用现有的导入校验与路径规则。系统 MUST 拒绝指向 `model_cache` 之外的优化产物路径、路径穿越和错误扩展名，MUST NOT 覆盖或替换用户导入的原始模型文件。

#### Scenario: 产物写入模型缓存目录

- **WHEN** 系统为某个模型生成优化产物
- **THEN** 产物 SHALL 位于该模型在 `model_cache` 内的目录
- **AND** MUST NOT 写入版本控制目录或其他路径

#### Scenario: 拒绝缓存目录外的产物路径

- **WHEN** 管理员提交指向 `model_cache` 之外或包含路径穿越的优化产物路径
- **THEN** 系统 SHALL 拒绝该请求
- **AND** 不读取或写入该路径

#### Scenario: 产物沿用导入校验

- **WHEN** 优化产物被登记为模型可用产物
- **THEN** 系统 SHALL 按现有导入校验规则校验其输入输出与 labelmap 兼容性
- **AND** 校验不通过的产物 MUST NOT 被加载

#### Scenario: 不替换原始模型

- **WHEN** 系统生成或清理优化产物
- **THEN** 用户导入的原始模型文件 SHALL 保持不变
- **AND** 模型标识与相机分配关系保持不变

### Requirement: 优化产物的删除与引用保护

系统 SHALL 让优化产物继承现有的删除与引用保护：删除模型时 SHALL 一并清理其优化产物；被相机引用的模型 SHALL 先完成重新分配或确认回退。系统 MUST 拒绝删除 Frigate+ 模型、系统自带模型或 `model_cache` 之外的路径，删除后 MUST NOT 留下指向不存在产物的引用。

#### Scenario: 删除模型连带清理产物

- **WHEN** 管理员删除一个未被相机引用的导入模型
- **THEN** 系统 SHALL 同时删除该模型的优化产物与元数据
- **AND** 模型不再出现在目录中

#### Scenario: 删除被引用模型的产物

- **WHEN** 管理员尝试删除仍被某路相机使用的模型
- **THEN** 系统 SHALL 阻止删除或要求先重新分配
- **AND** 不会留下指向不存在模型的 scene

#### Scenario: 拒绝受保护路径

- **WHEN** 删除请求指向 Frigate+ 模型、系统自带模型或 `model_cache` 之外的路径
- **THEN** 系统 SHALL 拒绝该请求
- **AND** 不删除任何文件

### Requirement: 优化产物的权限与许可提示

优化产物的生成、删除和自动优化开关 SHALL 仅允许管理员触发，模型目录中的优化状态信息 SHALL 沿用现有目录的可见性规则。系统 SHALL 在优化产物相关界面继续显示现有许可提示，并沿用现有 URL 导入限制，继续拒绝 loopback、私网、链路本地地址以及跳转到这些地址的重定向。

#### Scenario: 非管理员触发产物变更

- **WHEN** 非管理员用户请求生成优化产物、删除优化产物或修改自动优化开关
- **THEN** API 返回 403
- **AND** 不创建、修改或删除任何产物文件

#### Scenario: 目录可见性不变

- **WHEN** 已认证用户查看模型目录
- **THEN** 优化状态信息随目录条目一起显示
- **AND** 现有目录的可见性规则保持不变

#### Scenario: 许可提示保持可见

- **WHEN** 管理员在模型管理页查看带许可约束的模型及其优化产物
- **THEN** 页面 SHALL 显示现有许可提示
- **AND** 优化产物 MUST NOT 隐藏或替换该提示

#### Scenario: URL 导入限制不变

- **WHEN** 管理员提交指向 localhost、私网或链路本地地址的产物 URL
- **THEN** 系统 SHALL 拒绝下载
- **AND** 返回 URL 不允许的错误

### Requirement: 停止模型不触发优化

已停止的模型 SHALL NOT 启动新的优化导出，也 MUST NOT 收到推理请求。优化产物的生成、失效或清理 SHALL NOT 改变管理员持久化的停止状态，也 MUST NOT 使已持久化的停止条目失效。

#### Scenario: 停止期间不导出

- **WHEN** 模型处于 stopped 或 stopping
- **THEN** 系统 MUST NOT 为该模型启动新的优化导出
- **AND** MUST NOT 向该模型的检测队列提交推理请求

#### Scenario: 优化不解除停止状态

- **WHEN** 管理员停止模型后系统生成了优化产物或已有产物失效
- **THEN** 该模型 SHALL 保持停止状态
- **AND** 重启后不会自动启动

#### Scenario: 启动时复用已有产物

- **WHEN** 管理员对 stopped 模型点击 Start 且存在有效优化产物
- **THEN** 系统 SHALL 在启动过程中加载或生成优化产物
- **AND** 全部 detector 就绪后状态变为 running

## MODIFIED Requirements

### Requirement: 模型目录与状态

系统 SHALL 在 Manage 视图列出每个已配置模型的 scene、模型文件、硬件设备、使用该模型的相机、加载状态、最近推理速度和运行时状态。运行时状态 SHALL 为 running、starting、stopping、stopped、error 之一；状态不可用时 SHALL 显示明确的未知状态，而不是错误值。已停止模型 SHALL 不再显示旧的推理速度或 PID。条目 SHALL 同时显示优化产物的后端、格式、来源与回退原因。

#### Scenario: 查看多个模型

- **WHEN** 配置中存在多个模型 scene
- **THEN** 每个 scene 显示为独立条目
- **AND** 条目列出对应文件、设备和引用它的相机

#### Scenario: 状态不可用

- **WHEN** 检测器尚未上报推理速度或加载状态
- **THEN** 对应字段显示未知状态
- **AND** 页面其余内容仍然可用

#### Scenario: 查看已停止模型

- **WHEN** 管理员停止某个模型
- **THEN** 该模型行显示 stopped
- **AND** 推理速度显示为不可用
- **AND** 不再显示停止前的 PID 或旧速度

#### Scenario: 查看优化产物信息

- **WHEN** 管理员查看某个已加载模型的条目
- **THEN** 条目显示优化状态与所选后端
- **AND** 显示产物格式、来源以及回退或降级原因

#### Scenario: 优化信息不可用

- **WHEN** 检测器尚未上报优化状态
- **THEN** 优化字段显示明确的未知状态
- **AND** 条目其余字段仍然可用
