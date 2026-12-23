# Proposal

## Why

快速研判目前使用固定的 8 秒模型超时和 12 秒总预算，而 `qwen4-max` 在开启 thinking 时处理打架场景约需 8.2 秒，导致请求稳定超时，前端只能显示 `timeout`，无法给出行为结论。同时每条 Review 只研判一次，长时间 Review 中后续才出现的打架、摔倒或翻越行为不会被重新检查；OpenAI SDK 默认还会在超时后自动重试两次，使 worker 被占用约 27 秒，进一步拖慢其他相机。

## What Changes

- 快速研判请求显式传入 `enable_thinking=false`，并让 OpenAI provider 真正应用该参数；聊天和完整 Review 描述的 thinking 行为不受影响。
- 快速研判请求禁用 OpenAI SDK 自动重试，使用 `max_retries=0`，避免超时后 worker 被长时间占用。
- 为快速研判新增摄像头级配置字段：
  - `retry_interval`：周期重新研判间隔，默认 60 秒。
  - `max_attempts`：单条 Review 最大尝试次数（含首次），默认 5 次。
  - `model_timeout`：单次模型调用超时，默认 10 秒。
  - `total_budget`：单次尝试总预算（含取帧），默认 16 秒。
- 对长时间 Review 周期性重新研判：默认每 60 秒一次，最多 5 次；一旦 `needs_review=true` 立即停止，失败、超时或无行为结论时继续重试；最新结果覆盖旧结果，通知仍按 Review 去重。
- 增加配置校验：`max_attempts >= 1`、`total_budget > model_timeout`，并补充对应 UI 字段、说明和本地化。
- 更新快速研判行为规范、配置 UI 规范、设计文档、任务清单和相关测试。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-behavior-fast-triage`: 修改快速研判的时延上限、去重与冷却语义，新增周期重新研判、请求级关闭 thinking、禁用 OpenAI SDK 自动重试、最新结果生效等要求。
- `genai-config-ui`: 修改快速行为研判配置字段与默认值，新增重试间隔、最大尝试次数、模型超时和总预算字段及校验提示。

## Impact

- 配置模型：`myVision/config/camera/review.py`
- 快速研判触发与帧选择：`myVision/data_processing/post/fast_triage.py`
- 快速研判调度、重试、状态与结果发布：`myVision/data_processing/post/review_descriptions.py`
- GenAI 调用与 provider：`myVision/genai/__init__.py`、`myVision/genai/plugins/openai.py`、`llama_cpp.py`、`ollama.py`、`gemini.py`
- 配置 UI：`web/src/components/config-form/section-configs/review.ts`、`web/src/components/config-form/sectionExtras/CameraReviewClassification.tsx`
- 本地化与生成配置：`web/public/locales/*/views/settings.json`、`python3 generate_config_translations.py`、`npm run i18n:extract`
- 测试：`myVision/test/test_fast_triage_processor.py`、`test_fast_triage_trigger_frames.py`、`test_fast_triage_webpush.py`、`test_genai_providers.py`，以及配置/UI 相关测试
- 兼容性：新增配置字段均有默认值，旧配置无需迁移；行为变化仅限于快速研判，不影响聊天和完整 Review 描述。
