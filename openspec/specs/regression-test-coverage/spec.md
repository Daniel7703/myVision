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
