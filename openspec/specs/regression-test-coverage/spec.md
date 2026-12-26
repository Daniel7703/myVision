# regression-test-coverage Specification

## Purpose

定义项目对关键缺陷修复和核心用户流程的自动化回归测试覆盖与验证基线要求，确保近期修复和未来变更都有可重复、可定位问题的测试保护。

## Requirements

### Requirement: 近期关键修复的回归测试覆盖
项目 SHALL 为影响用户可见行为、数据结构、配置默认值、音频/字幕链路与错误状态的修复补充自动化回归测试。测试 MUST 在修复前能够复现缺陷或至少验证关键边界，并在修复后稳定通过；关键流程 MUST 覆盖后端、sidecar、前端和 E2E 中实际受影响的层级。

#### Scenario: 配置枚举本地化回归
- **WHEN** 配置枚举字段新增或修改本地化映射
- **THEN** 测试 MUST 验证中英文等受支持语言显示本地化选项而非原始值
- **AND** 缺失翻译检查 MUST 能报告遗漏

#### Scenario: 事件详情无录像回归
- **WHEN** 事件 VOD 返回无录像或错误状态
- **THEN** Playwright 测试 MUST 验证页面显示正确提示且不会永久转圈
- **AND** 网络错误与重试状态 MUST 有对应测试

#### Scenario: 附件与音频链路回归
- **WHEN** 附件模型数据库绑定、附件清理、音频模型准备或 ASR 协议发生变更
- **THEN** 对应后端/sidecar/组件测试 MUST 覆盖成功与失败路径
- **AND** 测试 MUST 不依赖真实外部网络或用户本地配置

### Requirement: 分层验证基线与确定性 Fixture
项目 SHALL 维护可重复执行的验证基线，覆盖后端单元/HTTP 测试、sidecar 测试、前端格式/类型/lint 检查、构建检查与相关 Playwright 测试。测试 MUST 使用固定的媒体、时间、网络响应和模型 mock，MUST NOT 依赖开发者机器上的私有文件或易变网络状态；浏览器测试 MUST 提供清晰失败上下文并保持桌面/移动端标记合规。

#### Scenario: 本地验证命令
- **WHEN** 开发者按文档运行回归验证基线
- **THEN** 每条命令 MUST 明确其影响范围与预期结果
- **AND** 验证失败 MUST 返回非零退出码并定位失败测试或文件

#### Scenario: 确定性测试数据
- **WHEN** 测试涉及媒体上传、VOD 播放、ASR 或配置 schema
- **THEN** 测试 fixture MUST 提供确定性的媒体字节、配置与响应 mock
- **AND** MUST NOT 依赖用户本地 `config/config.yml` 或在线 API

### Requirement: 修复与测试交付联动
每个缺陷修复或行为变更 SHALL 在变更说明中列出新增或更新的回归测试及执行结果。若无法自动化测试某场景，变更 MUST 说明原因并记录手动验证步骤；后续条件允许时 SHOULD 补齐自动化。

#### Scenario: 提交修复变更
- **WHEN** 开发者完成一个缺陷修复
- **THEN** 变更 MUST 包含对应自动化测试或明确的手动验证记录
- **AND** 相关验证命令与结果 MUST 可被复核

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

### Requirement: 确定性 E2E 配置夹具

Playwright E2E 使用的配置快照 SHALL 由仓库内生成脚本产生，生成结果 MUST NOT 随宿主机的 GPU 或硬件加速自动探测结果变化。生成脚本 MUST 固定影响配置快照的硬件相关值，重新生成后的配置快照 MUST 与当前配置 schema 和默认值约定一致，且 MUST 能直接供 E2E 路由 mock 使用。

#### Scenario: 配置快照不依赖 GPU 自动探测

- **GIVEN** 一台没有 VAAPI 或其他可用硬件加速设备的生成主机
- **WHEN** 开发者按文档重新运行 E2E mock 数据生成脚本
- **THEN** 生成的 `config-snapshot.json` 中全局与摄像头的 `ffmpeg.hwaccel_args` MUST 保持固定的预设值
- **AND** 该值 MUST NOT 变成空字符串或随宿主机的探测结果变化

#### Scenario: 重新生成与 schema 保持一致

- **WHEN** 开发者重新生成 E2E mock 数据并运行配置 schema 校验或构建
- **THEN** 生成后的配置快照 MUST 保留当前配置字段结构
- **AND** 既有 E2E 用例 MUST 能继续加载该快照

### Requirement: E2E 基线与当前产品契约同步

E2E 用例 SHALL 断言当前产品契约，包括本地化界面文案、当前配置写入负载与当前 Review 会话状态机制。目标选择 MUST 通过应用的初始 Review 会话状态进入选择模式，MUST NOT 依赖已移除的浏览器历史状态字段；快速研判标题用例 MUST 针对显式选中的 Review 验证当前选中项优先行为；全量 Playwright E2E MUST 在无重试模式下不存在失败用例。

#### Scenario: 目标选择通过当前会话状态启用

- **GIVEN** E2E 用例打开 Review 录像查看器
- **WHEN** 测试进入目标选择模式
- **THEN** 用例 MUST 通过初始 Review 会话状态传入 `selectTarget`
- **AND** 用例 MUST 验证目标视频正在播放且候选目标可选择

#### Scenario: 快速研判标题针对当前选中项

- **GIVEN** E2E 用例加载包含快速研判结果的 Review
- **WHEN** 用户打开该 Review 的录像查看器
- **THEN** 测试 MUST 验证快速研判标题或回退摘要按当前选中的 Review 渲染
- **AND** 测试 MUST NOT 依赖旧版按时间重叠回退到其他 Review 的行为

#### Scenario: 全量 E2E 基线稳定通过

- **WHEN** 开发者运行构建后的全量 Playwright E2E 基线
- **THEN** 桌面端与移动端项目 MUST 均无意外失败或超时
- **AND** 基线 MUST 在关闭重试的条件下重复通过
