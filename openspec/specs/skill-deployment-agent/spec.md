# skill-deployment-agent Specification

## Purpose

定义技能部署 agent 的行为契约：在受控范围内读取技能清单与依赖声明，探测环境与硬件，隔离安装依赖，执行冒烟测试，把启动命令与部署状态写回技能注册信息，并在失败或取消时回滚清理，使运维者可以可观察、可审批、可回滚地把一个技能部署为可用状态。

## Requirements

### Requirement: 部署阶段划分与阶段事件

部署 MUST 按计划、探测、安装、冒烟、注册、回滚六个阶段推进。每个阶段 MUST 发出可观察的阶段事件，事件 MUST 标明阶段、结果与可读原因，并 MUST 按阶段顺序发出。阶段事件总量 MUST 受上限约束。

#### Scenario: 阶段事件按序发出

- **WHEN** 一次部署开始执行
- **THEN** 系统 MUST 依次发出计划、探测、安装、冒烟、注册阶段的阶段事件
- **AND** 每个事件 MUST 标明阶段与结果

#### Scenario: 失败阶段带可读原因

- **WHEN** 某个阶段失败
- **THEN** 系统 MUST 发出该阶段的失败事件并给出可读原因
- **AND** MUST 标明失败发生在哪个阶段

#### Scenario: 阶段事件有上限

- **WHEN** 一次部署产生的阶段事件达到上限
- **THEN** 系统 MUST 停止推送后续事件并给出可读提示
- **AND** MUST NOT 无限累积事件

### Requirement: 环境与硬件探测

部署 MUST 在安装前探测运行环境与硬件能力，并 MUST 输出可读诊断。探测 MUST 只读，MUST NOT 修改环境、配置或任何运行中组件。探测结果不满足技能声明的要求时 MUST 明确拒绝部署。

#### Scenario: 探测结果可读

- **WHEN** 部署进入探测阶段
- **THEN** 系统 MUST 输出可读的环境与硬件诊断
- **AND** 诊断 MUST 指出技能声明的要求是否被满足

#### Scenario: 硬件不满足时拒绝部署

- **WHEN** 探测结果与技能声明的硬件或平台要求不匹配
- **THEN** 系统 MUST 拒绝继续部署并给出可读原因
- **AND** MUST NOT 进入安装阶段

#### Scenario: 探测不改动环境

- **WHEN** 探测阶段执行完成
- **THEN** 运行中的 Frigate 环境、检测器与活动配置 MUST 保持不变

### Requirement: 依赖来源默认白名单

部署 MUST 只从技能声明且被配置允许的来源安装依赖。默认 MUST 拒绝未声明的来源，配置 MAY 收紧或放宽允许的来源集合。来源被拒绝时 MUST 给出可读原因并留下记录。

#### Scenario: 声明来源被允许

- **WHEN** 技能声明的依赖来源在允许集合内
- **THEN** 系统 MUST 允许从该来源安装依赖

#### Scenario: 未声明来源被拒绝

- **WHEN** 依赖声明指向允许集合之外的来源
- **THEN** 系统 MUST 拒绝安装并给出可读原因
- **AND** MUST NOT 向该来源发起请求

#### Scenario: 未配置来源时全部拒绝

- **WHEN** 配置没有声明任何允许来源
- **THEN** 系统 MUST 拒绝所有依赖安装
- **AND** MUST 给出说明如何声明来源的可读原因

### Requirement: 依赖安装与运行环境隔离

依赖安装产生的改动 MUST NOT 落到运行中的 Frigate 环境上，MUST NOT 修改其解释器、其已安装的包或共享运行环境，MUST NOT 触碰运行中的检测器与活动配置。

#### Scenario: 安装不改动运行中环境

- **WHEN** 部署安装一个技能的依赖
- **THEN** 运行中的 Frigate 解释器与已安装包 MUST 保持不变

#### Scenario: 不影响检测器

- **WHEN** 依赖安装正在进行或刚结束
- **THEN** 运行中的检测器 MUST 继续工作
- **AND** MUST NOT 被重启、中断或改变配置

#### Scenario: 不修改活动配置

- **WHEN** 依赖安装成功或失败
- **THEN** 活动配置 MUST 保持不变

### Requirement: 冒烟测试与可用性判定

部署 MUST 在注册前执行冒烟测试，并在限定时间内给出结果。未通过冒烟测试的部署 MUST NOT 被登记为可用状态，MUST 给出可读原因。冒烟测试 MUST NOT 改变运行中的 Frigate 状态。

#### Scenario: 冒烟通过后登记可用

- **WHEN** 冒烟测试在限定时间内通过
- **THEN** 系统 MUST 允许把该技能登记为可用状态

#### Scenario: 冒烟失败不登记可用

- **WHEN** 冒烟测试失败
- **THEN** 系统 MUST NOT 把该技能登记为可用状态
- **AND** MUST 给出可读失败原因

#### Scenario: 冒烟超时

- **WHEN** 冒烟测试超过限定时间仍未给出结果
- **THEN** 系统 MUST 判定冒烟失败并给出可读原因
- **AND** MUST NOT 把该技能登记为可用状态

#### Scenario: 冒烟不改变运行状态

- **WHEN** 冒烟测试执行完成
- **THEN** 摄像头、事件、导出与配置状态 MUST 保持不变

### Requirement: 部署读写范围收敛

部署 MUST 只读取技能目录约定内的清单与依赖声明，MUST 只把产物与注册写回落在用户技能根的技能目录约定内。部署 MUST NOT 写入内置技能根，MUST NOT 读写技能根以外的路径、配置根、数据库或凭据，并 MUST 拒绝绝对路径与 `..` 越界。

#### Scenario: 注册写回落在技能目录约定内

- **WHEN** 部署通过冒烟测试并完成注册
- **THEN** 注册信息 MUST 包含启动命令与部署状态
- **AND** 本次部署的全部产物 MUST 位于用户技能根内该技能的目录约定中

#### Scenario: 内置技能根保持只读

- **WHEN** 部署目标是一个只存在于内置技能根的技能
- **THEN** 部署 MUST 被拒绝并给出可读原因
- **AND** 内置技能根 MUST 保持不变

#### Scenario: 越界路径被拒绝

- **WHEN** 清单或依赖声明指向含 `..` 或绝对路径的资源
- **THEN** 部署 MUST 拒绝该资源并给出可读原因
- **AND** MUST NOT 读取或写入该路径

#### Scenario: 不接触配置根与凭据

- **WHEN** 部署读取清单与依赖声明
- **THEN** 部署 MUST NOT 读取配置根、数据库或任何凭据
- **AND** 部署可获得的环境 MUST NOT 包含运行令牌与摄像头凭据

### Requirement: 失败重试与回滚清理

部署失败时 MUST 读取失败输出并在有限次数内重试可恢复的阶段。达到重试上限、遇到不可恢复失败或部署被取消时，部署 MUST 回滚本次产生的全部改动并清理临时文件，MUST NOT 留下半安装状态。每次尝试 MUST 记录阶段与原因。

#### Scenario: 可恢复失败被重试

- **WHEN** 某个阶段失败且失败输出表明该失败可恢复
- **THEN** 系统 MUST 读取失败输出并在重试上限内重试该阶段
- **AND** MUST 记录每次尝试的阶段与原因

#### Scenario: 达到上限后回滚

- **WHEN** 重试次数达到上限仍未成功
- **THEN** 系统 MUST 停止部署并回滚本次产生的全部改动
- **AND** MUST 给出可读原因

#### Scenario: 取消时回滚

- **WHEN** 运维者在部署进行中取消
- **THEN** 系统 MUST 停止后续阶段并回滚本次产生的全部改动
- **AND** MUST NOT 继续执行任何写入

#### Scenario: 不留半安装状态

- **WHEN** 一次部署以失败或取消结束
- **THEN** 技能目录约定内 MUST NOT 留下临时文件或只安装了一半的产物
- **AND** 该技能 MUST NOT 被登记为可用状态

### Requirement: 部署权限与审批

部署 MUST 要求 admin 角色，并 MUST 作为写操作参与既有审批暂停与恢复。未获批准时 MUST NOT 执行任何安装、写入或注册。命中 always-allow 策略时 MAY 自动执行，但仍 MUST 校验角色。只读权限模式下 MUST NOT 暴露部署能力。

#### Scenario: 非管理员被拒绝

- **WHEN** 非 admin 用户发起部署
- **THEN** 系统 MUST 拒绝该部署
- **AND** 技能根与运行环境 MUST 保持不变

#### Scenario: 审批拒绝不执行

- **WHEN** 运维者在审批卡中选择拒绝
- **THEN** 系统 MUST NOT 执行任何安装、写入或注册
- **AND** MUST 返回可读的拒绝结果

#### Scenario: 始终允许仍校验角色

- **WHEN** 运维者已对部署设置始终允许
- **THEN** 后续部署 MAY 不再暂停审批
- **AND** 系统 MUST 仍然校验调用者身份与 admin 角色

#### Scenario: 只读模式不暴露部署

- **WHEN** run 使用只读权限
- **THEN** 部署能力 MUST NOT 出现在可用工具中
- **AND** 直接调用 MUST 被拒绝

### Requirement: 部署审计

每次部署尝试 MUST 记录审计日志，包含操作者、动作、技能名称、阶段与结果；失败 MUST 记录可读原因。日志 MUST NOT 包含密钥、带凭据的依赖地址、清单正文或脚本内容。

#### Scenario: 成功审计

- **WHEN** 一次部署成功完成
- **THEN** 审计日志 MUST 包含操作者、动作、技能名称、阶段与结果
- **AND** MUST NOT 包含清单正文或脚本内容

#### Scenario: 失败审计

- **WHEN** 一次部署失败
- **THEN** 审计日志 MUST 包含操作者、动作、技能名称、失败阶段与可读原因

#### Scenario: 敏感内容不入日志

- **WHEN** 依赖地址中带有凭据或环境中存在密钥
- **THEN** 审计日志 MUST NOT 包含密钥或带凭据的依赖地址

### Requirement: 部署不自动启用

部署成功 MUST NOT 自动启用或自动激活该技能。启用 MUST 仍然是运维者通过既有启用名单路径完成的显式操作，部署 MUST NOT 修改启用名单。

#### Scenario: 部署成功仍未启用

- **WHEN** 一次部署成功完成
- **THEN** 该技能 MUST NOT 出现在后续 run 的上下文或工具列表中
- **AND** 启用名单 MUST 保持不变

#### Scenario: 显式启用后才可用

- **WHEN** 运维者通过既有启用名单路径显式启用一个已部署的技能
- **THEN** 后续 run MUST 按既有启用行为暴露该技能

#### Scenario: 部署不写启用名单

- **WHEN** 部署成功、失败或被取消
- **THEN** 启用名单 MUST 保持不变

### Requirement: 部署不绕过可执行技能契约

部署 MUST NOT 创建或激活进程型技能，除非该技能已按可执行技能契约完成清单校验与能力声明。部署 MUST NOT 代替契约生成能力声明，也 MUST NOT 在没有运行期能力声明时把技能登记为进程型。

#### Scenario: 未声明能力不得登记为进程型

- **WHEN** 部署目标没有声明运行期能力
- **THEN** 部署 MUST NOT 把该技能登记为进程型技能
- **AND** 该技能 MUST 继续按提示词型技能处理

#### Scenario: 部署不生成能力声明

- **WHEN** 部署过程试图为技能补充或改写运行期能力声明
- **THEN** 系统 MUST 拒绝该写入并给出可读原因
- **AND** 清单 MUST 保持不变

#### Scenario: 运行时不可用时不登记可用

- **WHEN** 部署目标声明了运行期能力但可执行技能运行时不可用
- **THEN** 部署 MUST NOT 把该技能登记为可用状态
- **AND** MUST 给出可读原因

#### Scenario: 通过契约校验后允许部署

- **WHEN** 部署目标已按可执行技能契约声明能力并通过校验
- **THEN** 部署 MAY 为它安装依赖并写回启动命令
- **AND** 运行时 MUST 仍然按契约校验并协商该技能的能力
