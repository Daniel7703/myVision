# genai-transcription-providers Specification

## Purpose

定义 GenAI provider 在语音转写场景下选择调用协议、配置自定义端点以及处理云端错误的契约，使管理员可以显式配置标准 OpenAI 兼容转写或 DashScope 风格协议，并获得安全、可诊断的行为。

## Requirements

### Requirement: 显式转写协议与端点配置
GenAI provider 配置 SHALL 支持显式指定转写协议（例如 OpenAI audio transcription 或 DashScope multimodal generation）、可选转写专用 base URL/完整端点，以及 provider/model/roles 等现有字段。配置缺失时系统 MAY 使用兼容默认；存在显式配置时 MUST 严格按配置调用，不得被自动域名判断覆盖。系统 MUST 支持现有 bailian/Token Plan 配置的兼容回退并输出可见日志说明实际协议。

#### Scenario: 配置 DashScope 风格转写
- **WHEN** 管理员为 transcribe provider 显式配置 DashScope multimodal generation 协议与端点
- **THEN** 转写请求 MUST 发送到配置的端点并使用约定 JSON 请求格式
- **AND** 成功响应 MUST 按协议解析文本并返回给转录调用方

#### Scenario: 配置标准 OpenAI 转写
- **WHEN** 管理员配置标准 OpenAI 兼容 `audio/transcriptions` 协议
- **THEN** 系统 MUST 使用标准 OpenAI 兼容请求路径与参数
- **AND** MUST NOT 因 base_url 域名相似而切换到其他协议

#### Scenario: 兼容现有 Token Plan 配置
- **WHEN** 现有配置未设置新协议字段但 base_url 指向已知 Token Plan 兼容入口
- **THEN** 系统 MUST 保留兼容行为并仍能完成转写
- **AND** 日志 MUST 记录实际选择的协议，便于管理员迁移到显式配置

### Requirement: 转写错误分类与安全处理
云端转写错误 SHALL 被分类并记录可诊断信息，区分认证失败、端点不存在、请求参数或音频问题、限流与超时。系统 MUST NOT 在日志或错误消息中泄露 API key、完整音频数据或其他凭据。对于可重试错误，系统 SHOULD 在有限次数与超时预算内重试或退避；对于不可重试错误 MUST 尽快失败并让音频管线继续运行。

#### Scenario: 认证失败
- **WHEN** 转写端点返回 401 或无效 API key
- **THEN** 系统 MUST 记录认证失败类别但不记录 key
- **AND** MUST 返回转写失败状态使上层不生成字幕

#### Scenario: 端点不存在或协议不匹配
- **WHEN** 转写端点返回 404 或 Api not found
- **THEN** 系统 MUST 记录协议或端点配置问题
- **AND** MUST NOT 无限重试相同请求导致日志刷屏

#### Scenario: 超时与限流
- **WHEN** 转写请求超时或返回限流错误
- **THEN** 系统 MUST 按配置限制重试次数和退避时间
- **AND** 转写线程或音频管线 MUST 保持运行并在后续窗口继续工作
