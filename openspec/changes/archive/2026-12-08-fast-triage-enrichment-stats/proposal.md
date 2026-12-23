# Proposal

## Why

快速行为研判已经接入 GenAI 描述客户端并持续运行，但“设置 -> 运行健康状况 -> 增强功能”只展示语义搜索、人脸识别、车牌识别、核查总结和目标描述的运行统计，用户无法判断快速研判的模型延迟和处理吞吐是否正常。核查总结和目标描述已经提供“平均推理时间”和“每秒推理次数”两个维度，快速研判应复用同一套统计口径和展示方式。

## What Changes

- 后端新增快速研判的运行指标：成功完成一次快速研判后，记录从提交模型请求到拿到有效结果的耗时，并累计成功完成次数。
- `GET /api/stats` 的 `embeddings` 区域新增 `fast_triage_speed`（毫秒）和 `fast_triage_events_per_second` 两项。只有状态为 `success` 的结果才更新指标；`timeout`、`failed`、`unavailable` 和 `skipped` 不计入平均推理时间或每秒次数。
- 指标在首次成功研判前不输出对应键，保持现有 API 消费者向后兼容；统计只保存在当前进程内，重启后从零开始。
- “设置 -> 运行健康状况 -> 增强功能”在收到快速研判指标后显示“快速行为分析”统计卡片，包含与“核查总结”“目标描述”一致的两张图：平均推理时间和每秒推理次数。平均推理时间使用秒，每秒次数使用次/秒。
- 补充 en 和 zh-CN 文案；增强功能标签页的现有显示条件、其他增强功能卡片和统计历史接口保持不变。
- 增加后端指标单元测试和前端增强功能统计端到端覆盖。

## Capabilities

### New Capabilities

- 无

### Modified Capabilities

- `genai-behavior-fast-triage`: 增加快速研判运行统计的采集、API 暴露和增强功能页面展示要求。

## Impact

- 后端：`myVision/data_processing/types.py`、`myVision/data_processing/post/review_descriptions.py`、`myVision/stats/util.py`，以及快速研判与统计数据测试。
- 前端：`web/src/types/stats.ts`、`web/src/views/system/EnrichmentMetrics.tsx`、`web/public/locales/en/views/system.json`、`web/public/locales/zh-CN/views/system.json`，以及 `web/e2e/specs/system.spec.ts`。
- API：不新增端点；`GET /api/stats` 的 `embeddings` 对象增加两个可选数值字段，现有字段不变。
- 配置：不新增或修改配置键，不改变快速研判触发、帧数、冷却、重试、超时、通知或结果写入逻辑。
