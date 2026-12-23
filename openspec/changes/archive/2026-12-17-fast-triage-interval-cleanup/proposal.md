# Proposal

## Why

快速行为研判当前同时使用 `cooldown` 和 `retry_interval` 两个时间参数，二者语义重叠，且后端实际按两者最大值调度，造成较小配置值失效、跨 Review 与同一 Review 重试互相拖慢，配置含义不直观。同时 `total_budget` 与按阶段超时叠加，配置复杂度高但收益有限。项目仍在开发阶段，无需保留旧字段兼容层，适合直接收敛为单一间隔参数并简化超时模型。

## What Changes

- **BREAKING** 合并相机级 `cooldown` 与 `retry_interval` 为单一字段 `interval`，作为同一相机两次快速研判启动之间的最小间隔，同时约束跨 Review 启动和同一 Review 重试。
- `interval` 默认值改为 5 秒，取值范围为 1 到 3600 秒的整数。
- **BREAKING** 移除 `total_budget` 配置字段、对应校验和前端配置项。
- 单次快速研判尝试不再维护额外总预算 deadline，仍受固定 4 秒取帧等待和 `model_timeout`（默认 10 秒，范围 1 到 60 秒）约束。
- 保留 `max_attempts`、`model_timeout`、`required_zones`、`notify`、`prompt` 等既有行为；`max_attempts` 默认 5 次，包含首次尝试。
- 更新前端快速研判配置表单、默认值、校验与帮助文案，并重新生成配置翻译产物。
- 同步更新示例配置、文档、后端单测与配置界面 E2E。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-behavior-fast-triage`: 将冷却与重试间隔统一为 `interval`（默认 5 秒），更新启动、重试和冷却语义；移除总预算与 `total_budget > model_timeout` 约束，单次尝试由取帧等待上限和 `model_timeout` 约束。
- `genai-config-ui`: 合并冷却秒数与重试间隔配置项为 `interval`（默认 5 秒，范围 1 到 3600），移除总预算字段、相关校验错误与帮助文案。

## Impact

- 后端配置与处理逻辑：`myVision/config/camera/review.py`、`myVision/data_processing/post/fast_triage.py`、`myVision/data_processing/post/review_descriptions.py`。
- 后端测试：`myVision/test/test_fast_triage_config.py`、`myVision/test/test_fast_triage_processor.py`。
- 前端配置与文案：`web/src/components/config-form/section-configs/review.ts`、`web/src/components/config-form/sectionExtras/CameraReviewClassification.tsx`、设置页翻译及配置翻译生成产物。
- 前端 E2E：`web/e2e/specs/settings/fast-triage-config.spec.ts`。
- 配置与文档：`config/config.yml`、`docs/docs/configuration/genai/review_summaries.md`、`docs/myVision-PRD.md`。
- 规格：更新 `openspec/specs/genai-behavior-fast-triage/spec.md` 与 `openspec/specs/genai-config-ui/spec.md`。
- 不保留 `cooldown`、`retry_interval`、`total_budget` 旧字段兼容逻辑。
