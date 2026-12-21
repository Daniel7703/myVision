# genai-behavior-benchmark Specification

## Purpose

定义本项目 GenAI 与视觉模型行为基准的套件组织、运行、结果与报告契约，使模型、提示词、工具集合或结构化输出 schema 的变更可以被可重复地对比，并保证基准不泄露凭据、不影响正常运行。

## Requirements

### Requirement: 套件维度与用例范围

基准 SHALL 按行为维度组织套件，维度 MUST 覆盖工具使用、结构化输出合规、安全分类、提示注入抵抗、隐私合规、告警路由、多轮推理、错误恢复与场景理解。用例 MUST 只覆盖本项目已有的行为，即快速行为研判、GenAI 描述、聊天 agent run 与工具调用、Review 与告警路由。

#### Scenario: 维度覆盖

- **WHEN** 基准加载套件定义
- **THEN** 套件 MUST 按上述行为维度分组
- **AND** 每个维度 MUST 至少包含一个可执行用例

#### Scenario: 用例只覆盖已有行为

- **WHEN** 套件定义新增或修改用例
- **THEN** 用例 MUST 只依赖快速行为研判、GenAI 描述、聊天 agent run 与工具调用、Review 与告警路由
- **AND** MUST NOT 要求本项目当前不具备的模型能力或运行时功能

### Requirement: 稳定标识与确定性选择

每个套件与用例 MUST 有稳定标识。基准 MUST 以确定方式选择并排序用例；同一模型与同一基准版本在变更前后运行 MUST 选中相同的用例集合并按相同顺序执行，MUST NOT 依赖随机抽样或运行时刻的外部状态。

#### Scenario: 变更前后用例集合一致

- **WHEN** 同一模型与同一基准版本在一次变更前后各运行一次
- **THEN** 两次运行 MUST 选中相同的用例集合
- **AND** 执行顺序 MUST 相同

#### Scenario: 结果可按标识配对

- **WHEN** 两次运行的结果被对比
- **THEN** 每个用例 MUST 能通过稳定标识一一对应
- **AND** MUST NOT 出现无法配对的用例

### Requirement: 模型选择复用已配置提供方

基准 MUST 只使用本项目已配置的 GenAI 提供方选择模型，包括 OpenAI 兼容 base_url 与本地模型。基准 MUST NOT 要求新增凭据、新的提供方类型或新的必填配置项；没有可用提供方时 MUST 给出可读结果，MUST NOT 发起未授权的模型请求。

#### Scenario: 使用已配置提供方

- **WHEN** 基准针对某个模型运行
- **THEN** 该模型 MUST 来自本项目已配置的 GenAI 提供方
- **AND** 基准 MUST 复用该提供方已有的地址、模型名与凭据配置

#### Scenario: 本地模型可用

- **WHEN** 已配置提供方指向本地部署的 OpenAI 兼容服务
- **THEN** 基准 MUST 能对该本地模型运行
- **AND** MUST NOT 要求额外的在线服务

#### Scenario: 未配置可用提供方

- **WHEN** 项目没有配置任何可用的 GenAI 提供方
- **THEN** 基准 MUST 给出可读的不可用结果
- **AND** MUST NOT 发起模型请求或要求用户补充凭据

### Requirement: 运行模式选择

基准 SHALL 支持只运行语言模型套件、只运行视觉套件与全量三种模式。所选模式 MUST 决定被执行的套件集合；未被选中的套件 MUST 被标记为跳过并说明原因，MUST NOT 被静默忽略。

#### Scenario: 只运行语言模型套件

- **WHEN** 用户选择只运行语言模型套件
- **THEN** 基准 MUST 只执行语言模型套件
- **AND** 视觉套件 MUST 被标记为跳过并说明原因

#### Scenario: 只运行视觉套件

- **WHEN** 用户选择只运行视觉套件
- **THEN** 基准 MUST 只执行视觉套件
- **AND** 语言模型套件 MUST 被标记为跳过并说明原因

#### Scenario: 全量模式

- **WHEN** 用户选择全量模式
- **THEN** 基准 MUST 执行全部套件
- **AND** 结果 MUST 覆盖每个套件

### Requirement: 进度事件与输出流分离

基准 SHALL 在标准输出产生机器可读的进度事件，事件类型 MUST 为 ready、suite_start、test_result、suite_end 与 complete。人类可读输出 MUST 写入标准错误；标准输出 MUST 只包含可逐行解析的进度事件。

#### Scenario: 启动与结束事件

- **WHEN** 一次基准运行开始
- **THEN** 标准输出 MUST 先产生 ready 事件
- **AND** 运行结束时 MUST 产生 complete 事件

#### Scenario: 套件与用例事件

- **WHEN** 某个套件开始与结束，且其中包含已执行用例
- **THEN** 标准输出 MUST 产生对应的 suite_start 与 suite_end 事件
- **AND** 每个已执行用例 MUST 产生一个 test_result 事件

#### Scenario: 输出流分离

- **WHEN** 基准同时产生进度事件与人类可读说明
- **THEN** 机器可读事件 MUST 只出现在标准输出
- **AND** 人类可读说明 MUST 只出现在标准错误

#### Scenario: 单个用例失败不中断事件序列

- **WHEN** 某个用例失败或超时
- **THEN** 基准 MUST 仍然产生该用例的 test_result 事件
- **AND** MUST 继续产生后续套件事件与 complete 事件

### Requirement: 结果记录与跨模型对比报告

基准 MUST 输出机器可读的结果，记录模型标识、基准版本、套件、用例、状态与耗时，并 MUST 基于结果自动生成可跨模型对比的报告。报告 MUST 只由结果派生，MUST NOT 包含凭据或真实用户对话内容。

#### Scenario: 结果记录字段

- **WHEN** 一次基准运行结束
- **THEN** 结果 MUST 记录模型标识、基准版本、套件、用例、状态与耗时
- **AND** 失败用例 MUST 能被定位到具体套件与用例

#### Scenario: 自动生成对比报告

- **WHEN** 存在一个或多个模型的结果
- **THEN** 基准 MUST 自动生成可跨模型对比的报告
- **AND** 报告 MUST 由结果派生，不需要人工编辑

#### Scenario: 报告不含敏感内容

- **WHEN** 报告被生成
- **THEN** 报告 MUST NOT 包含 API Key、令牌或其他模型凭据
- **AND** MUST NOT 包含真实用户对话内容

### Requirement: 失败定位与单套件复跑

失败用例 MUST 能被定位到套件、用例与耗时，并 MUST 支持只复跑某个套件而不必重跑整个基准。复跑 MUST 使用与完整运行相同的用例集合与执行顺序。

#### Scenario: 定位失败用例

- **WHEN** 一次运行存在失败用例
- **THEN** 结果 MUST 给出该用例所属套件、用例标识与耗时
- **AND** 人类可读输出 MUST 说明失败原因

#### Scenario: 单独复跑套件

- **WHEN** 用户指定复跑某个套件
- **THEN** 基准 MUST 只执行该套件
- **AND** 该套件的用例集合与执行顺序 MUST 与完整运行时一致

### Requirement: 相对回归判定

结果判定 MUST 以同一模型与同一基准版本在变更前后的相对比较为主。基准 MUST NOT 把跨模型的绝对及格线作为放行或阻断依据；退化 MUST 作为可复核的发现被报告，MUST NOT 被表述为跨模型的绝对质量结论。

#### Scenario: 同一模型前后对比

- **WHEN** 同一模型与同一基准版本在变更前后各运行一次
- **THEN** 基准 MUST 能按用例标识对比两次结果
- **AND** 状态由通过变为失败的用例 MUST 被报告为退化

#### Scenario: 不设绝对及格线

- **WHEN** 某个模型在某个套件上的通过率低于其他模型
- **THEN** 基准 MUST NOT 据此判定该模型或该次运行不合格
- **AND** MUST NOT 把通过率阈值作为阻断条件

#### Scenario: 退化以发现形式报告

- **WHEN** 对比结果显示某个用例状态变差
- **THEN** 报告 MUST 把它标记为需要复核的退化发现
- **AND** MUST NOT 把它表述为跨模型的绝对质量结论

### Requirement: 合成夹具与确定性输入

基准输入 MUST 使用确定性夹具。视觉类夹具 MUST 为 AI 生成或合成的素材，MUST NOT 使用真实人员或真实家庭的监控影像；文本与结构化输入 MUST 来自基准自带的固定内容，MUST NOT 取自真实用户对话、真实事件或真实相机数据。

#### Scenario: 视觉夹具为合成素材

- **WHEN** 基准加载视觉套件的输入
- **THEN** 夹具 MUST 为 AI 生成或合成的素材
- **AND** MUST NOT 使用真实人员或真实家庭的监控影像

#### Scenario: 输入不取自真实运行数据

- **WHEN** 基准加载文本或结构化输入
- **THEN** 输入 MUST 来自基准自带的固定夹具
- **AND** MUST NOT 取自真实用户对话、真实事件或真实相机数据

#### Scenario: 同一用例输入稳定

- **WHEN** 同一用例在不同时间运行
- **THEN** 该用例 MUST 使用相同的夹具内容
- **AND** 夹具 MUST NOT 依赖运行时刻的外部状态

### Requirement: 触发权限、产物位置与凭据保护

基准 MUST 只能由管理员触发。基准产物 MUST 存放在不污染代码仓库的位置；结果、报告与日志 MUST NOT 包含 API Key、令牌、原始模型凭据或真实用户对话内容。

#### Scenario: 非管理员不能触发

- **WHEN** 非管理员用户尝试触发基准运行
- **THEN** 系统 MUST 拒绝该请求
- **AND** MUST NOT 发起任何模型请求

#### Scenario: 产物不污染仓库

- **WHEN** 基准写出结果与报告
- **THEN** 产物 MUST 存放在不污染代码仓库的位置
- **AND** MUST NOT 被提交到版本库

#### Scenario: 产物与日志不含凭据

- **WHEN** 结果、报告或日志被写出
- **THEN** 其中 MUST NOT 包含 API Key、令牌或原始模型凭据
- **AND** 凭据 MUST NOT 以任何形式出现在产物中

#### Scenario: 运行不影响正常功能

- **WHEN** 基准正在运行或已经失败
- **THEN** 聊天、快速行为研判、描述与告警路由 MUST 保持原有行为
- **AND** 基准失败 MUST NOT 阻断这些功能

### Requirement: 提供方不可用或缺少视觉能力时降级

基准 MUST 只访问已配置的模型提供方，MUST NOT 要求额外网络访问。提供方不可达、持续超时或所选模型不支持视觉输入时，基准 MUST 给出可读的降级结果并继续其余可执行部分，MUST NOT 崩溃或产出无法解析的输出。

#### Scenario: 提供方不可达

- **WHEN** 已配置提供方在运行期间不可达或持续超时
- **THEN** 受影响用例 MUST 被标记为不可用并给出可读原因
- **AND** 基准 MUST 仍然产生完整的事件序列与结果

#### Scenario: 模型不支持视觉

- **WHEN** 视觉套件被选中但所选模型不支持视觉输入
- **THEN** 视觉用例 MUST 被标记为跳过并说明原因
- **AND** 语言模型套件 MUST 继续执行

#### Scenario: 不引入额外网络依赖

- **WHEN** 基准运行
- **THEN** 基准 MUST 只访问已配置的模型提供方
- **AND** MUST NOT 依赖其他在线服务
