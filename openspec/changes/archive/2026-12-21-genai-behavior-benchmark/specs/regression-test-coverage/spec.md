# Spec Delta

## ADDED Requirements

### Requirement: 行为基准纳入分层验证基线

项目 SHALL 把 GenAI 行为基准作为分层验证基线中的一层。基准 MUST 可由文档化的命令重复执行，命令 MUST 说明其影响范围与预期结果。基准 MUST NOT 改变现有后端、sidecar、前端、构建与 Playwright 层的范围，也 MUST NOT 成为这些层的放行或阻断条件。

#### Scenario: 文档化命令可重复执行

- **WHEN** 开发者按文档运行行为基准层
- **THEN** 命令 MUST 说明其影响范围与预期结果
- **AND** 同一模型与同一基准版本重复执行 MUST 产出可对比的结果

#### Scenario: 不改变其他验证层

- **WHEN** 行为基准层被纳入验证基线
- **THEN** 现有各验证层的范围 MUST 保持不变
- **AND** 基准 MUST NOT 成为其他层的放行或阻断条件

#### Scenario: 结果以可复核方式呈现

- **WHEN** 基准运行完成且存在失败或退化用例
- **THEN** 结果 MUST 以可复核的报告形式呈现
- **AND** MUST NOT 以绝对及格线判定整个验证基线失败

### Requirement: 行为基准夹具确定且不依赖私有配置

行为基准 MUST 使用确定性夹具，夹具 MUST 来自基准自带的固定内容，MUST NOT 依赖开发者机器上的私有媒体、对话或凭据文件。基准 MUST 复用项目已有的 GenAI 提供方配置，MUST NOT 要求新增必填配置；除已配置的模型提供方外，基准 MUST NOT 依赖在线服务。

#### Scenario: 夹具不依赖私有文件

- **WHEN** 行为基准在某台开发机上运行
- **THEN** 用例输入 MUST 来自基准自带的固定夹具
- **AND** MUST NOT 依赖开发者机器上的私有媒体、对话或凭据文件

#### Scenario: 视觉夹具为合成素材

- **WHEN** 基准使用视觉输入
- **THEN** 输入 MUST 为 AI 生成或合成的素材
- **AND** MUST NOT 使用真实人员或真实家庭的监控影像

#### Scenario: 缺少可用提供方

- **WHEN** 项目没有配置可用的模型提供方
- **THEN** 基准 MUST 给出可读的不可用结果
- **AND** MUST NOT 使验证基线整体失败

#### Scenario: 不依赖额外在线服务

- **WHEN** 基准运行
- **THEN** 基准 MUST 只访问已配置的模型提供方
- **AND** MUST NOT 依赖其他在线服务或易变网络状态
