# Proposal

## Why

快速行为研判弹窗当前仅展示到分钟的分析完成时间，当研判结果在短时间窗内多次重试并更新时，用户无法准确分辨最新结果对应的完成时刻。需要让完成时间精确到秒，以便核对研判结果的新鲜度和重试时序。

## What Changes

- 在快速行为研判弹窗中，将有效 `generated_at` 的本地化分析完成时间显示精度从分钟调整为秒，保留现有界面语言、浏览器或配置时区以及 12/24 小时时间格式。
- 缺少或无效 `generated_at` 时仍隐藏完成时间，其他字段和弹窗行为保持不变。
- 更新相关前端展示测试，覆盖包含秒的完成时间展示。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-behavior-fast-triage`: 快速研判弹窗的分析完成时间需要精确到秒。

## Impact

- 影响组件：`web/src/components/overlay/chip/FastTriageChip.tsx`。
- 影响测试：`web/e2e/specs/fast-triage.spec.ts`（以及必要的日期工具测试）。
- 不修改后端接口、`generated_at` 数据含义或其他 GenAI 弹窗（包括完整 GenAI 摘要弹窗）的完成时间格式。
