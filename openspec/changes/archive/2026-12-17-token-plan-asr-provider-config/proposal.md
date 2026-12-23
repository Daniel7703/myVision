# Proposal

## Why

`genai.bailian` 当前使用 Token Plan 网关，其 OpenAI 兼容 `/audio/transcriptions` 返回 404，正确方式是通过 DashScope multimodal generation 协议调用。现有实现依赖 `token-plan.*.maas.aliyuncs.com` 域名与 `/compatible-mode/` 路径启发式识别并硬编码端点，缺少显式配置、错误分类、重试和文档，对其他兼容网关或未来端点变化不够稳健。

## What Changes

- 为 GenAI provider 增加显式转写协议配置，允许选择标准 OpenAI audio transcription 或 DashScope multimodal generation，并支持自定义转写端点/模型参数。
- 保留对现有 bailian/Token Plan 配置的兼容回退，但不再将 host/path 判断作为唯一手段，并在日志中明确实际协议与端点。
- 改进转写错误分类，区分认证失败、端点不存在、请求参数错误、限流和超时；支持受控重试/退避与超时，不记录 API key 或音频内容。
- 增加 provider 配置文档、配置示例与单元测试，覆盖 Token Plan DashScope、普通 OpenAI 兼容与错误路径。

## Capabilities

### New Capabilities

- `genai-transcription-providers`: 定义 GenAI provider 的语音转写协议选择、端点配置、错误处理、超时重试与安全日志行为。

## Impact

- 后端：`myVision/genai/plugins/openai.py`、GenAI 配置模型/解析、`myVision/data_processing/real_time/audio_transcription.py` 与 post transcription 调用方。
- 配置与文档：`config/config.example.yml`、GenAI 配置文档与 provider 示例。
- 测试：`myVision/test/test_genai_providers.py`、音频转录相关测试。
