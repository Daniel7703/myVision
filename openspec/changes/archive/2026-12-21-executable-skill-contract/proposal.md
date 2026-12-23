# Proposal

## Why

本项目的 agent skill 是提示词型（`SKILL.md` 只要求 name 与 description），无法承载带参数、带运行期能力（例如实时抽帧、分割、标注）的可执行技能。DeepCamera 用清单、类型化参数、进程协议与注册表把技能变成可安装、可替换的运行单元。

## What Changes

- 扩展 skill 清单：front matter 可选声明 `version`、`parameters`（类型化参数）与 `capabilities`（运行期能力），既有只含 name 与 description 的技能 MUST 继续可用。
- 新增技能注册信息：来源、状态、平台要求、能力与可解锁界面项，由管理 API 与界面展示；无效清单继续按现有规则报告失败原因。
- 新增可执行技能运行时：技能以独立进程运行，通过版本化的行协议交换事件（就绪、能力声明、请求、结果、错误、性能统计），日志输出与协议输出分离。
- 运行时 MUST 明确与聊天 harness 的边界：沿用现有的运行令牌、摄像头过滤、审批与 MCP 边界，技能 MUST NOT 直接读取配置根目录、数据库或凭据。
- 运行时 MUST 施加路径约束（复用现有技能目录收敛校验）、资源上限与超时，技能异常时 MUST 隔离失败而不影响会话。
- 首批不迁移现有内置技能；不引入 DeepCamera 的环境变量、端口与帧文件路径约定。

## Capabilities

### New Capabilities
- `executable-skill-runtime`: 定义可执行技能的进程生命周期、版本化行协议、能力协商、沙箱与资源约束，以及与聊天 harness 的边界。

### Modified Capabilities
- `chat-agent-skills`: 清单校验扩展为支持可选的版本、类型化参数与能力声明，注册信息在管理 API 与界面中可见，且既有技能保持向后兼容。

## Impact

- 受影响代码：`myVision/genai/agent_skills.py`、`agent_skill_store.py`、聊天 harness 侧技能目录与工具暴露、管理 API 与前端技能页面。
- 受影响配置：技能启用列表语义不变，新增运行时启用开关；资源上限与超时在本变更内为代码级默认值，不新增配置项。
- 依赖：技能进程需要独立运行环境，进程级隔离起步，容器化作为后续可选。
- 风险：协议与沙箱是最容易出安全问题的部分，MUST 先定义边界再放开能力；范围过大时先落地清单与注册信息这一层。
