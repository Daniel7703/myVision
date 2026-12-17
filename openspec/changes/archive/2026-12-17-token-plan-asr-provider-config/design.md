# Design

## Context

Token Plan 兼容入口的 `/models` 与 chat 模型可用，但 `/audio/transcriptions` 返回 404；真实转写必须使用 DashScope `/api/v1/services/aigc/multimodal-generation/generation`，把音频作为 `input_audio` data URI 放入 JSON。当前 `openai.py` 通过 host/path 判断实现该协议，能工作但耦合且错误信息不够结构化。

## Goals / Non-Goals

**Goals:**

- 将转写协议成为可配置、可文档化、可测试的行为。
- 兼容现有 bailian Token Plan 配置。
- 提供安全、分类的错误日志与受控重试。

**Non-Goals:**

- 不实现完整的 DashScope 异步任务或实时 WebSocket 转写协议。
- 不改变普通聊天 completion 的 OpenAI 客户端行为。
- 不引入新的外部依赖，继续使用现有 httpx 与 httpx/OpenAI SDK。

## Decisions

1. 在 provider 配置中增加 `transcription_protocol`/`transcription_endpoint` 等可选字段，并由 GenAI 配置解析传入 `OpenAIClient`。
2. 将现有 host/path 识别保留为 legacy fallback，仅当未显式配置协议时启用，并在初始化或首次调用时记录协议选择日志。
3. 为转写请求提取统一错误分类函数，基于状态码与响应 JSON 生成类别；对 429/5xx/超时进行有限重试，对 400/401/403/404 不重试。
4. 日志脱敏仅记录状态码、错误类别与简短响应 message，不打印 headers、API key 或 base64 音频。

## Risks / Trade-offs

- 配置模型新增字段需要保持向前兼容，旧配置文件无需修改即可工作。
- 自动重试可能增加延迟，需控制总超时预算避免拖慢实时转录线程。
- 不同网关的错误 JSON 格式不一致，分类需要容错解析。

## Migration Plan

1. 添加可选配置字段与解析逻辑，保留 legacy 自动识别。
2. 重构转写调用与错误处理，补充单测。
3. 更新配置示例和文档，建议用户显式配置协议。
