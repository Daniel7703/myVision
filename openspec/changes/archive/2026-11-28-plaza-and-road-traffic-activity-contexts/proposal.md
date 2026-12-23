# Proposal

## Why

现有内置活动上下文模板偏重住宅、办公、零售、仓储与地铁站，没有覆盖开放广场与公路车流这两类户外高频场景。广场的人流聚集、遗留物、翻越围栏，公路的车道占用、行人上路、路面障碍，都无法用现有模板准确描述；套用 `parking_lot` 或 `generic` 会把判定带偏。

## What Changes

- 新增 `plaza` 内置模板，正文覆盖广场人流、摊贩与表演、无人看管物品、翻越围栏、进入封闭区域、人群冲突、破坏公共设施等行为。
- 新增 `road_traffic` 内置模板，正文覆盖持续车流、拥堵与变道、应急车辆、道路施工、车辆长时间停在车道或路肩、行人走上公路、路面障碍、逆行、事故与车辆起火等行为。
- 在 `ActivityContextEnum` 增加 `plaza` 与 `road_traffic` 成员，使配置可以直接按名字选择。
- 两个模板各带 3 条默认关注点。
- 中英文界面补充场景名翻译，文档模板清单表新增两行。
- 不改默认模板、不改其他模板、不改字段定义与解析逻辑。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `activity-context-profiles`: 模板库新增广场与公路车流场景。

## Impact

- 代码：`myVision/activity_contexts.py`、`myVision/config/camera/review.py`
- 测试：`myVision/test/test_activity_contexts.py`
- 文案：`web/public/locales/{en,zh-CN}/views/settings.json`
- 文档：`docs/docs/configuration/genai/review_summaries.md`
- 配置：`review.genai.activity_context: plaza` 或 `road_traffic` 即可使用
