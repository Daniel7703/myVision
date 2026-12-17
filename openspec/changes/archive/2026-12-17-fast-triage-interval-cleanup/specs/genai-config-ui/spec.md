# Spec Delta

## MODIFIED Requirements

### Requirement: 快速行为研判配置字段与默认值

配置界面 SHALL 在 Review 的 GenAI 分区提供快速行为研判配置，写入 `review.genai.fast_triage`。字段 MUST 包含启用开关、限制区域、复核通知开关、间隔秒数、最大尝试次数和模型超时；默认值 MUST 分别为关闭、空列表、关闭、5 秒、5 次和 10 秒。间隔秒数、最大尝试次数和模型超时 MUST 使用可键入的数字输入框，不得使用滑块；界面 MUST 在对应字段旁展示允许的数值范围说明（间隔 1 到 3600 秒、最大尝试次数 1 到 20、模型超时 1 到 60 秒）。间隔与模型超时以秒为单位；最大尝试次数包含首次尝试，1 表示不重试。相机级限制区域 MUST 以该相机已定义的区域作为多选项，空选择表示不限制区域。所有标签与帮助文案 MUST 使用现有 i18n 机制，不得硬编码在组件中。

#### Scenario: 显示默认配置

- **WHEN** 用户打开尚未配置快速行为研判的 Review GenAI 分区
- **THEN** 启用开关 MUST 处于关闭状态
- **AND** 限制区域 MUST 为空
- **AND** 复核通知开关 MUST 处于关闭状态
- **AND** 间隔秒数 MUST 为 5
- **AND** 最大尝试次数 MUST 为 5
- **AND** 模型超时 MUST 为 10 秒
- **AND** 间隔秒数、最大尝试次数和模型超时 MUST 渲染为可键入的数字输入框
- **AND** 界面 MUST 显示各自的允许数值范围

#### Scenario: 输入数值并显示范围说明

- **WHEN** 用户查看或编辑间隔秒数、最大尝试次数或模型超时字段
- **THEN** 这些字段 MUST 接受直接键入的整数值
- **AND** 每个字段 MUST 显示其允许范围：间隔 1 到 3600 秒、最大尝试次数 1 到 20、模型超时 1 到 60 秒

#### Scenario: 选择限制区域

- **WHEN** 用户在相机配置中打开限制区域选择
- **THEN** 选项 MUST 来自该相机已定义的区域
- **AND** 选中的区域 MUST 以字符串列表写入 `review.genai.fast_triage.required_zones`

#### Scenario: 清空限制区域

- **WHEN** 用户取消选择全部限制区域
- **THEN** 系统 MUST 保存空列表
- **AND** 界面 MUST 说明空列表表示任何区域都可触发

#### Scenario: 修改重试参数

- **WHEN** 用户修改间隔秒数、最大尝试次数或模型超时
- **THEN** 界面 MUST 说明间隔和模型超时以秒为单位
- **AND** MUST 说明间隔是同一相机两次快速研判启动之间的最小间隔
- **AND** MUST 说明最大尝试次数包含首次尝试，1 表示不重试

#### Scenario: 保存配置

- **WHEN** 用户修改快速行为研判字段并保存
- **THEN** 启用状态、区域、通知开关、间隔秒数、最大尝试次数和模型超时 MUST 写入对应配置键
- **AND** 既有 Review GenAI 配置 MUST 保持不变

## REMOVED Requirements

### Requirement: 快速行为研判配置校验与提示

**Reason**: 快速研判移除 `total_budget` 配置和冷却/重试间隔分离字段，统一为 `interval` 并使用新的校验与提示要求。

**Migration**: 更新配置表单字段与校验提示，删除总预算校验及文案；无需旧字段兼容。

## ADDED Requirements

### Requirement: 快速行为研判配置校验与字段约束

配置界面 SHALL 校验快速行为研判配置：间隔秒数 MUST 为 1 到 3600 的整数；最大尝试次数 MUST 为 1 到 20 的整数；模型超时 MUST 为 1 到 60 的整数；限制区域 MUST 只接受非空字符串。启用快速行为研判但缺少 descriptions 模型时，界面 MUST 显示可读警告，但 MUST NOT 阻止用户保存其他配置。启用通知时，界面 MUST 说明通知只用于 alert 级别且需要复核的结果。

#### Scenario: 间隔秒数越界

- **WHEN** 用户输入小于 1、非整数或大于 3600 的间隔秒数
- **THEN** 界面 MUST 显示校验错误
- **AND** MUST NOT 保存该无效值

#### Scenario: 重试参数越界

- **WHEN** 用户输入不在允许范围内的最大尝试次数或模型超时
- **THEN** 界面 MUST 显示对应的校验错误
- **AND** MUST NOT 保存该无效值

#### Scenario: 配置组合不需要总预算

- **WHEN** 用户同时配置合法的间隔秒数和模型超时
- **THEN** 界面 MUST 允许保存该组合
- **AND** MUST NOT 要求配置总预算字段或校验两者之间的大小关系

#### Scenario: 缺少 descriptions 模型

- **WHEN** 用户启用快速行为研判但没有配置 descriptions 模型
- **THEN** 界面 MUST 显示可读警告
- **AND** 用户仍 MUST 能保存配置

#### Scenario: 通知说明

- **WHEN** 用户查看复核通知开关
- **THEN** 界面 MUST 说明它只影响 alert 级别且 `needs_review` 为真的快速研判结果
- **AND** MUST 说明该通知不会创建新的告警

#### Scenario: 配置文案国际化

- **WHEN** 用户切换界面语言
- **THEN** 快速行为研判的字段标签、帮助文本、校验错误和警告 MUST 使用对应语言
- **AND** MUST NOT 回退为硬编码英文或原始配置键名
