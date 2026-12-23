# Proposal

## Why

快速行为研判目前只识别跌倒、打斗和翻越三类行为。对于地铁闸机场景，像 `subway-run1` 中尾随他人通过宽闸机、贴身过闸或未刷卡通过的逃票行为，只要没有人攀爬，模型就会输出“没有可疑行为”。这使早期研判在真实的闸机逃票场景中失去作用。

## What Changes

- 在快速行为研判的固定输出中新增第四类行为 `possible_fare_evasion`，覆盖未支付或未验证票卡而通过闸机、护栏或收费区域的行为，包括尾随他人过闸、贴身通过宽闸机或无障碍闸机、冒用他人票卡，以及未刷卡或未投币直接通过。
- 更新研判提示词和严格 JSON Schema，要求模型同时输出四类行为，并说明 `possible_fare_evasion` 与 `possible_climb` 的区别：攀爬翻越仍记入 `possible_climb`；如果攀爬的目的是逃避付费，可以同时标记两类行为。
- 更新 Review 前端类型、快速研判详情行和英文文案，展示“Possible fare evasion”。
- 更新快速研判通知的行为名称映射，使通知标题可以包含 fare evasion，并正确处理与其他行为同时出现的情况。
- 更新配置与 GenAI 文档中的行为列表和说明。
- 更新后端单元测试、通知测试和前端端到端测试，覆盖四类行为、旧的三类历史结果以及新增行为的展示与通知。
- **BREAKING**：快速研判的模型输出契约从三类行为变为四类行为，旧模型或旧测试桩如果仍只返回三类字段，将被判定为无效响应。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-behavior-fast-triage`: 行为输出语义从三类扩展为四类，新增 `possible_fare_evasion`，并更新提示词、结果展示和通知要求。

## Impact

- 后端：`myVision/genai/types.py`、`myVision/genai/prompts.py`、`myVision/comms/webpush.py`。
- 前端：`web/src/types/review.ts`、`web/src/components/overlay/chip/FastTriageChip.tsx`、`web/public/locales/en/views/review.json`。
- 文档：`docs/docs/configuration/review.md`、`docs/docs/configuration/genai/review_summaries.md`。
- 测试：`myVision/test/test_fast_triage_models.py`、`test_fast_triage_client.py`、`test_fast_triage_processor.py`、`test_fast_triage_storage.py`、`test_fast_triage_webpush.py`、`test_genai_prompts.py`，以及 `web/e2e/specs/fast-triage.spec.ts`。
- 兼容性：新结果始终包含四类行为；已存储在数据库中的三类历史结果仍需能在前端正常展示，不得导致页面报错。
