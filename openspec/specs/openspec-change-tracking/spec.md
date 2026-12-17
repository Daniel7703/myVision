# openspec-change-tracking Specification

## Purpose

定义项目使用 OpenSpec 管理能力规格与变更时的同步、归档和校验规则，确保已完成变更及时进入主规格、近期实现行为有可追溯契约且不会积累已完成却未归档的 change。

## Requirements

### Requirement: 已完成变更归档同步主规格
OpenSpec change 在全部任务完成、实现验证通过且没有未决评审阻塞时 SHALL 被归档，并将其 delta specs 同步到主 specs。归档前 MUST 运行 strict 校验，MUST 确保工作区变更不被归档流程意外破坏；归档后主 specs MUST 包含新增 capability 与 modified capability 的最新需求。

#### Scenario: 归档已完成 change
- **WHEN** change 的所有任务已完成且相关测试与验证通过
- **THEN** 变更负责人 MUST 能归档该 change 并将 delta specs 同步到主 specs
- **AND** 主 specs 中 MUST 存在对应 capability 的最新需求

#### Scenario: 已完成但未归档的 change
- **WHEN** 项目中存在全部任务完成但未归档的 change
- **THEN** 项目检查 SHOULD 提示该状态
- **AND** 负责人 MUST 在合并或发布前完成归档或说明阻塞原因

### Requirement: 行为变更与规格追溯
新增或修改用户可见行为、API、配置默认值、错误处理与界面状态时，项目 SHALL 关联对应的 OpenSpec change 或更新现有主规格。紧急修复 MAY 先实施，但 MUST 随后补充规格或归档记录，MUST NOT 长期保留无追踪的行为漂移。

#### Scenario: 修复产生新行为契约
- **WHEN** 修复引入新的默认值、错误状态、配置选项或用户可见交互
- **THEN** 实施 MUST 关联 change 或更新相关 capability 规格
- **AND** 规格 MUST 通过 strict 校验

#### Scenario: 主规格与实现不一致
- **WHEN** 检查发现主规格描述的默认值、接口或界面行为与实现不一致
- **THEN** 负责人 MUST 更新规格或修正实现
- **AND** MUST 记录处理结果

### Requirement: OpenSpec 状态校验
项目 SHALL 提供可重复的 OpenSpec 校验流程，至少覆盖活动 change strict 校验、规格列表状态检查与归档后主规格校验。检查失败时 MUST 返回非零状态并输出可定位的错误信息。

#### Scenario: 运行 OpenSpec 校验
- **WHEN** 开发者在提交或发布前运行 OpenSpec 校验流程
- **THEN** 所有活动 change 与相关主规格 MUST 通过 strict 校验
- **AND** 若存在格式或结构错误 MUST 输出具体 change 与文件位置
