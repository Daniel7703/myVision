# Spec Delta

## ADDED Requirements

### Requirement: 部署状态与启动命令只读可见

系统 SHALL 在管理员只读接口与技能管理界面中展示每个技能的最新部署状态与启动命令。状态 MUST 包含阶段、结果与可读原因，展示 MUST 只读，MUST NOT 提供修改入口。响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容、密钥、数据库信息或带凭据的依赖地址，非管理员请求 MUST 返回 403。

#### Scenario: 展示成功部署的状态与启动命令

- **WHEN** 管理员查看一个已成功部署的技能
- **THEN** 接口与界面 MUST 返回该技能的部署阶段、结果与启动命令
- **AND** 界面 MUST NOT 提供修改部署状态或启动命令的入口

#### Scenario: 展示失败或未部署的状态

- **WHEN** 管理员查看一个部署失败或从未部署的技能
- **THEN** 接口与界面 MUST 返回失败阶段与可读原因，或标明该技能尚未部署
- **AND** MUST NOT 为它返回启动命令
- **AND** MUST NOT 把它展示为可用状态

#### Scenario: 不暴露敏感内容

- **WHEN** 管理员读取部署状态与启动命令
- **THEN** 响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容、密钥或数据库信息
- **AND** MUST NOT 包含带凭据的依赖地址

#### Scenario: 非管理员请求被拒绝

- **WHEN** 非管理员用户请求部署状态或启动命令
- **THEN** 系统 MUST 返回 403
- **AND** MUST NOT 返回部署状态、启动命令或失败详情

### Requirement: 部署写回遵循既有写入校验

部署写回 MUST 通过既有技能存储路径完成，MUST 只写入用户技能根，MUST NOT 写入内置技能根。写回内容 MUST 由服务端生成，MUST NOT 接受调用方提交的清单文本，并 MUST 通过既有的名称与内容校验；写回后该技能 MUST 仍能被既有发现逻辑加载。

#### Scenario: 写回后仍可被既有发现逻辑加载

- **WHEN** 部署把启动命令与状态写回一个用户技能根中的技能
- **THEN** 该技能 MUST 仍能被既有发现逻辑加载
- **AND** 其名称与来源 MUST 保持不变

#### Scenario: 拒绝写入内置技能根

- **WHEN** 部署写回的目标位于内置技能根
- **THEN** 系统 MUST 拒绝该写回并给出可读错误
- **AND** 内置技能根 MUST 保持不变

#### Scenario: 非法写回内容被拒绝

- **WHEN** 写回内容不满足既有的名称或内容校验
- **THEN** 系统 MUST 拒绝该写回并给出指出字段的可读错误
- **AND** 磁盘 MUST NOT 产生变化

### Requirement: 部署写回保持原子性与失败回滚

部署写回 MUST 先写同目录临时文件再原子替换。写回失败时 MUST 保留原内容不变并清理临时文件，MUST NOT 留下空目录或只写了一半的内容。

#### Scenario: 原子替换

- **WHEN** 部署写回一个已有技能
- **THEN** 旧内容 MUST 在新内容完整写入后才被替换
- **AND** 过程中 MUST NOT 出现空文件或半写文件

#### Scenario: 失败保留原内容

- **WHEN** 写盘或替换失败
- **THEN** 原内容 MUST 仍可读
- **AND** 临时文件 MUST 被清理，调用方 MUST 收到可读错误

#### Scenario: 失败不留空目录

- **WHEN** 部署写回过程中失败
- **THEN** 用户技能根下 MUST NOT 留下空目录或临时文件

### Requirement: 部署写回纳入既有审计

部署的每次写回尝试 MUST 记录审计日志，包含操作者、动作、技能名称、阶段与结果；成功 MUST 记录写入大小，失败 MUST 记录可读原因。日志 MUST NOT 包含 `SKILL.md` 正文、描述全文、密钥或带凭据的依赖地址。

#### Scenario: 成功写回审计

- **WHEN** 部署成功写回启动命令与状态
- **THEN** 审计日志 MUST 包含操作者、动作、技能名称、阶段、结果与写入大小
- **AND** MUST NOT 包含 `SKILL.md` 正文或描述全文

#### Scenario: 失败写回审计

- **WHEN** 部署写回因校验或写盘失败
- **THEN** 审计日志 MUST 包含操作者、动作、技能名称、阶段与可读原因

#### Scenario: 敏感内容不入审计

- **WHEN** 依赖地址带有凭据或环境中存在密钥
- **THEN** 审计日志 MUST NOT 包含密钥或带凭据的依赖地址

### Requirement: 部署入口遵循既有权限与审批

部署入口 MUST 要求 admin 角色，MUST 作为写工具出现在既有工具注册表中并参与既有审批暂停与恢复，MUST NOT 在只读权限模式下出现，也 MUST NOT 绕过工具注册表单独暴露。命中 always-allow 策略时 MAY 自动执行，但仍 MUST 校验角色。

#### Scenario: 非管理员被拒绝

- **WHEN** 非 admin 用户调用部署入口
- **THEN** 调用 MUST 被拒绝
- **AND** 技能根 MUST 保持不变

#### Scenario: 审批拒绝不写入

- **WHEN** 管理员在审批卡中选择拒绝
- **THEN** 部署 MUST NOT 执行
- **AND** 磁盘 MUST NOT 产生变化

#### Scenario: 只读模式不暴露部署入口

- **WHEN** run 使用只读权限
- **THEN** 部署入口 MUST NOT 出现在工具列表中
- **AND** 直接调用 MUST 被拒绝

#### Scenario: 始终允许仍校验角色

- **WHEN** 管理员已对部署入口设置始终允许
- **THEN** 后续部署 MAY 不再暂停审批
- **AND** 系统 MUST 仍然校验调用者身份与 admin 角色

### Requirement: 部署不改变启用名单

部署 MUST NOT 把技能加入或移出启用名单，MUST NOT 让技能在后续 run 中自动可用。启用 MUST 仍由运维者通过既有启用名单路径显式完成，既有的创建后自动加入与删除后自动移出行为 MUST 保持不变。

#### Scenario: 部署成功后仍未启用

- **WHEN** 一次部署成功完成
- **THEN** 启用名单 MUST 保持不变
- **AND** 该技能 MUST NOT 出现在后续 run 的上下文或工具列表中

#### Scenario: 显式启用后才可用

- **WHEN** 运维者通过既有启用名单路径启用一个已部署的技能
- **THEN** 后续 run MUST 按既有启用行为暴露该技能

#### Scenario: 既有创建与删除行为不变

- **WHEN** 管理员通过既有写工具创建或删除技能
- **THEN** 既有的自动加入与自动移出启用名单行为 MUST 保持不变
