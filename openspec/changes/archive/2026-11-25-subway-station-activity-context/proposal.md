# Proposal

## Why

现有 7 个内置活动上下文模板没有地铁站场景。`generic` 只能描述中性的人、车、动物移动，站台边缘、轨道侵入、闭站滞留、遗留物这些地铁运营中的核心风险无法表达；套用住宅或零售模板会把判定带偏。地铁站是一个高频、多人、边界明确（黄线、轨道、闸机、限制区域）的场景，需要自己的判定口径。

## What Changes

- 新增 `subway_station` 内置模板，正文覆盖正常客流与候车、站台边缘与轨道侵入、闭站后滞留、遗留物、翻越闸机或护栏、进入隧道与设备间等限制区域、破坏设备等行为。
- 新增 `ActivityContextEnum.subway_station` 成员，使配置可以直接按名字选择该模板。
- 模板默认关注点覆盖轨道侵入、闭站滞留、遗留物、进入限制区域四类。
- 文档的模板清单表新增一行，说明适用场景与默认关注点。
- 不改默认模板、不改其他模板、不改字段定义与解析逻辑。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `activity-context-profiles`: 模板库新增地铁站场景，使该场景可以按名字选择并获得贴合的风险判定口径。

## Impact

- 代码：`myVision/activity_contexts.py`、`myVision/config/camera/review.py`
- 测试：`myVision/test/test_activity_contexts.py`、`myVision/test/test_genai_prompts.py`
- 文档：`docs/docs/configuration/genai/review_summaries.md`
- 配置：不新增字段，`review.genai.activity_context: subway_station` 即可使用
