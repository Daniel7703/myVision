# Design

## Context

参见 `proposal.md` 和 `specs/genai-behavior-fast-triage/spec.md`。

快速研判在 `ReviewDescriptionProcessor._run_fast_triage` 中执行：先等待并加载 4 到 6 张 preview 帧，再把 `generate_fast_behavior_triage` 提交到 `_fast_triage_executor`，最后通过 `_finish_fast_triage` 写入状态。现有结果的 `elapsed_ms` 从 worker 启动开始计时，包含等待 preview 帧和加载帧的时间，不能直接当作模型推理延迟。

增强功能统计已经有成熟链路：`DataProcessorMetrics` 保存跨进程指标，`myVision/stats/util.py` 的 `embeddings_stats` 把指标写入 `GET /api/stats` 的 `embeddings` 对象，前端 `EnrichmentMetrics` 按 `<base>_speed` 和 `<base>_events_per_second` 自动分组并复用现有图表。核查总结和目标描述已经使用 `InferenceSpeed` 与 `EventsPerSecond` 计算平均延迟和每秒完成次数。

约束：

- 不改变快速研判的触发、帧收集、冷却、重试、超时、通知和结果写入语义。
- 不新增 API 端点或配置键。
- 不改变增强功能标签页的现有可见性条件。
- 统计数据只用于展示，不持久化，也不进入 Review 数据。

## Goals / Non-Goals

### Goals

- 在模型请求成功返回有效结果后，采集快速研判的平均推理时间和每秒完成次数。
- 通过现有 `GET /api/stats` 的 `embeddings` 对象暴露两个可选数值字段。
- 在增强功能统计区域显示与核查总结、目标描述一致的“快速行为分析”卡片。
- 保持首次成功前的 API 输出和前端展示向后兼容。

### Non-Goals

- 不修改快速研判结果中的 `elapsed_ms`，该字段继续表示完整的 worker 耗时。
- 不统计失败、超时、不可用或跳过的尝试。
- 不提供按相机拆分、跨重启累计或历史持久化统计。
- 不新增图表组件、统计页面或配置项。
- 不把快速研判加入增强功能标签页的可见性判断。

## Decisions

### 1. 复用现有跨进程指标代理

在 `myVision/data_processing/types.py` 的 `DataProcessorMetrics` 中新增：

- `fast_triage_speed: ValueProxy[float]`
- `fast_triage_dps: ValueProxy[float]`

两者都通过 `manager.Value("d", 0.0)` 初始化。

理由：核查总结和目标描述已经使用同一模式，统计进程可以无锁读取；新增独立字段不会与 `review_desc_*` 或 `object_desc_*` 混淆。替代方案是复用核查总结指标，但两者模型、提示词和调用频率不同，混在一起会失去诊断价值。

### 2. 在处理器初始化时创建统计辅助对象

`ReviewDescriptionProcessor.__init__` 中新增：

- `self.fast_triage_speed = InferenceSpeed(self.metrics.fast_triage_speed)`
- `self.fast_triage_dps = EventsPerSecond()`，并调用 `start()`

理由：与 `review_desc_speed`、`review_desc_dps` 的生命周期和计算方式保持一致。`InferenceSpeed` 提供 10 个样本的平滑平均，`EventsPerSecond` 提供 10 秒滑动窗口，前端不需要理解新的统计规则。

### 3. 只对成功的模型请求计时

在 `_run_fast_triage` 中，模型提交前记录：

```python
request_started = time.monotonic()
```

该时间点放在 `self._fast_triage_executor.submit(...)` 之前。只有在以下检查全部通过并确认 `output is not None` 后，才更新指标：

```python
self.fast_triage_speed.update(time.monotonic() - request_started)
self.fast_triage_dps.update()
```

更新点位于成功分支调用 `_finish_fast_triage(..., "success", ...)` 之前。`timeout`、`failed`、`unavailable` 和 `skipped` 分支直接返回，不更新指标。

理由：现有 `elapsed_ms` 包含等待 preview 帧和加载帧的时间，可能长达数秒，会显著拉高“模型推理时间”。替代方案是把 `elapsed_ms` 换算后写入统计，但那样无法区分模型慢和帧准备慢，也不能满足“耗时不含帧准备”的要求。

注意：提交到线程池后可能包含少量排队时间。这里把从提交到拿到有效结果的完整等待视为一次请求延迟，与用户感知一致；不为了排除排队时间而额外包装客户端调用。

### 4. 在统计输出中按需暴露字段

`myVision/stats/util.py` 的 `embeddings_stats` 中，当 `fast_triage_speed.value > 0.0` 时写入：

- `fast_triage_speed`: `round(fast_triage_speed.value * 1000, 2)`，单位毫秒
- `fast_triage_events_per_second`: `round(fast_triage_dps.value, 2)`

首次成功前不写入这两个键，保持现有 API 消费者兼容。统计值随进程重启归零，与核查总结、目标描述一致。

不改用配置开关判断是否输出：快速研判是相机级配置，没有单一的全局开关；按“是否已有成功样本”判断更直接，也能避免为了统计去遍历所有相机配置。

### 5. 前端复用现有分组和图表

`web/src/views/system/EnrichmentMetrics.tsx` 不新增组件，只补充 `fast_triage` 的显式处理：

- `getThreshold`：`fast_triage` 使用 `GenAIThreshold`，与核查总结、目标描述一致。
- 速度换算：`rawKey === "fast_triage_speed"` 时把毫秒除以 1000，展示为秒。
- 单位：`categoryKey === "fast_triage"` 时使用 `"s"`，否则保持现有逻辑。
- 分类名：`t("enrichments.embeddings.fast_triage")`。
- 图表系列名：使用 `t("enrichments.embeddings." + rawKey)`，因此同时补充 `fast_triage_speed` 和 `fast_triage_events_per_second` 文案。

现有自动分组已经能把 `fast_triage_speed` 和 `fast_triage_events_per_second` 归入同一个 `fast_triage` 分类，因此不需要改动分组结构。显式判断比继续扩展 `includes("description")` 更清晰，也避免未来出现命名误匹配。

`web/src/types/stats.ts` 的 `EmbeddingsStats` 增加两个可选字段：

```ts
fast_triage_speed?: number;
fast_triage_events_per_second?: number;
```

### 6. 测试策略

- 后端处理器测试：在 `myVision/test/test_fast_triage_processor.py` 的 `make_processor` 中补充 `metrics`、`fast_triage_speed` 和 `fast_triage_dps` 的 mock；成功用例断言速度更新一次且耗时为正、每秒次数更新一次；超时、失败、不可用和跳过用例断言两者都不更新。
- 后端统计测试：扩展现有统计测试，验证零值时 `embeddings_stats` 不输出两个键，设置代理值后输出毫秒和每秒次数。
- 前端构建与静态检查：`npx tsc --noEmit`、`npm run lint`、`npm run i18n:extract:ci`。
- 前端端到端：在 `web/e2e/specs/system.spec.ts` 中增加快速研判统计用例，使用固定的 `stats/history` 和实时 stats 数据，验证卡片、秒单位、次/秒单位以及无指标时不显示。测试内可以直接注册 `**/api/stats/history` 路由，避免依赖尚未统一 mock 的接口。

## Risks / Trade-offs

- [提交线程池后的排队时间被计入延迟] -> 该时间属于用户等待模型结果的一部分，且通常远小于 preview 帧等待；文档和测试明确只排除帧准备时间。
- [统计只在当前进程内有效] -> 与现有增强功能统计一致，重启后从零开始；不引入数据库或持久化复杂度。
- [首次成功前 API 缺少字段] -> 前端按字段存在性决定是否显示卡片，与现有“无指标不显示”的行为一致。
- [增强功能标签页在只启用快速研判时可能不可见] -> 这是现有页面可见性规则的既有行为，本次明确不改变；如需调整应单独提出。
- [端到端测试依赖 stats 历史接口] -> 在测试内注册局部路由，避免改动共享 mock 的默认行为；后续可单独清理 `/api/stats/history` 的 error allowlist。

## Migration Plan

1. 后端先发布指标采集和 API 字段，旧前端会忽略新增的 `embeddings` 键。
2. 前端随后发布统计卡片，缺少字段时保持现有页面不变。
3. 不需要数据库迁移或配置迁移。
4. 回滚时移除前端卡片和两个统计字段即可，已有 Review 数据和快速研判结果不受影响。

## Open Questions

无。
