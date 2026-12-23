# Tasks

## 1. 配置模型与默认值

- [x] 1.1 在 `myVision/config/camera/review.py` 的 `FastTriageConfig` 增加 `retry_interval=60`、`max_attempts=5`、`model_timeout=10`、`total_budget=16`，设置范围与 `title`/`description`，并添加 `total_budget > model_timeout` 的 `model_validator`；运行 `python3 -u -m unittest myVision.test.test_fast_triage_config`，确认默认值和字段可解析。
- [x] 1.2 在 `myVision/test/test_fast_triage_config.py` 增加默认值、边界值、`total_budget <= model_timeout` 失败以及旧配置无迁移的测试；运行该测试文件，确认全部通过。
- [x] 1.3 更新 `docs/docs/configuration/genai/review_summaries.md` 的选项表和 YAML 示例，加入四个新字段及默认值；检查文档中的配置键与 `FastTriageConfig` 一致。

## 2. GenAI 请求级 thinking 与重试控制

- [x] 2.1 在 `myVision/genai/__init__.py` 的 `_send` 增加 `max_retries: int | None = None`，将 `enable_thinking` 默认值改为 `bool | None = None`，并在 `generate_fast_behavior_triage` 中显式传 `enable_thinking=False`、`max_retries=0`；运行相关 GenAI 测试，确认其他描述调用仍保持原有 thinking 行为。
- [x] 2.2 更新 `myVision/genai/plugins/openai.py`，在 `runtime_options` 基础上合并 `extra_body` 中的 `enable_thinking`，保留其他键；当 `max_retries` 不为 `None` 时使用 `self.provider.with_options(max_retries=max_retries)`；运行 `TestOpenAIProvider`，确认请求参数和超时路径正常。
- [x] 2.3 更新 `myVision/genai/plugins/llama_cpp.py`、`ollama.py`、`gemini.py` 的 `_send` 签名以接受 `max_retries`，llama.cpp 和 Ollama 在 `enable_thinking is None` 时按原 `False` 处理，Gemini 忽略新参数；运行各 provider 现有测试，确认无回归。
- [x] 2.4 在 `myVision/test/test_genai_providers.py` 增加用例：快速研判请求携带 `enable_thinking=false`、`extra_body` 其他字段保留、`max_retries=0` 使用 `with_options`、非快速研判调用不带强制 thinking；运行该测试文件，确认全部通过。

## 3. 快速研判重试状态机

- [x] 3.1 在 `myVision/data_processing/post/review_descriptions.py` 用 `_fast_triage_attempts`、`_fast_triage_scheduled`、`_fast_triage_review_data`、`_fast_triage_stopped`、带 token 的 `_fast_triage_inflight` 替换 `_fast_triage_seen`，并实现首次尝试、冷却、定时重试和 Review `end` 清理；运行现有快速研判处理器测试，确认基础调度不回归。
- [x] 3.2 实现 token 感知的 `_release_fast_triage(camera, review_id, token)` 与下一次尝试调度，确保旧 worker 的 done callback 不会清掉新尝试；新增“旧 worker 迟到不释放新 inflight”的单元测试并运行通过。
- [x] 3.3 修改 `_run_fast_triage` 使用相机配置的 `total_budget` 和 `model_timeout`，保留取帧常量，并传递 `enable_thinking=False`、`max_retries=0`；新增自定义预算覆盖默认常量的测试并运行通过。
- [x] 3.4 实现终止与结果覆盖：`needs_review=true` 或 `unavailable` 停止，`timeout`/`failed`/`skipped`/成功但无行为继续重试，达到 `max_attempts` 或 Review 结束停止调度，只有当前 token 可以写入最新结果；补充对应测试并运行 `python3 -u -m unittest myVision.test.test_fast_triage_processor`。
- [x] 3.5 更新 `docs/docs/configuration/genai/review_summaries.md` 的时间预算与重试说明、`docs/docs/configuration/review.md` 的快速研判段落、`docs/docs/configuration/notifications.md` 的去重说明；核对默认总预算 16 秒、模型超时 10 秒、60 秒重试、最多 5 次和命中即停的描述与实现一致。

## 4. 配置 UI 与本地化

- [x] 4.1 在 `web/src/components/config-form/section-configs/review.ts` 的 `fieldOrder` 加入 `retry_interval`、`max_attempts`、`model_timeout`、`total_budget`，确认配置表单能渲染四个数值字段及其帮助文案。
- [x] 4.2 在 `web/public/locales/en/views/settings.json` 和 `zh-CN/views/settings.json` 的 `cameraReview.fastTriage.*` 增加标签、单位和帮助文案，说明 `max_attempts` 包含首次、总预算包含取帧；运行 `cd web && npm run i18n:extract`，确认没有未提取的硬编码文案。
- [x] 4.3 运行 `python3 generate_config_translations.py`，检查 `web/public/locales/{en,zh-CN}/config/cameras.json` 只包含预期的字段标题和描述变化，不手改生成文件。
- [x] 4.4 在配置表单中验证：默认值正确显示；`total_budget <= model_timeout` 或字段越界时无法保存；修改重试参数后只写入 `review.genai.fast_triage` 对应键，其他 Review GenAI 配置保持不变。

## 5. 集成验证

- [x] 5.1 运行 `python3 -u -m unittest myVision.test.test_fast_triage_config myVision.test.test_fast_triage_processor myVision.test.test_fast_triage_trigger_frames myVision.test.test_fast_triage_webpush myVision.test.test_genai_providers`，确认快速研判、通知和 provider 测试全部通过。
- [x] 5.2 运行 `ruff format --check myVision/` 和 `ruff check myVision/`，确认 Python 格式与 lint 通过。
- [x] 5.3 运行 `cd web && npm run lint`，确认前端 lint 通过；如改动影响构建，再运行 `npm run build`。
- [x] 5.4 运行 `npx --offline --yes --package=@fission-ai/openspec@2.2.0 -- openspec validate fast-triage-retry-timeout --strict`，确认 spec 与 delta 校验通过。
- [x] 5.5 用一条持续超过 60 秒的 Review 做手工验证：首次尝试后按间隔重试，最多 5 次；出现 `needs_review=true` 后停止；旧结果不会覆盖新结果；通知最多发送一次。

## Workflow follow-up

- 在代码审查和验证通过后，按项目要求归档该变更；归档前确认 specs 已同步。
- 归档后重新运行 `openspec validate --specs`，确认主 specs 无回归。
