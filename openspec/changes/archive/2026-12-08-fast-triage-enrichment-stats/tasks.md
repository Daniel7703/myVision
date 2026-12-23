# Tasks

## 1. 后端指标采集

- [x] 1.1 在 `myVision/data_processing/types.py` 的 `DataProcessorMetrics` 中新增 `fast_triage_speed` 和 `fast_triage_dps` 两个 `ValueProxy[float]` 字段，并用 `manager.Value("d", 0.0)` 初始化；验证初始化后两个字段的值均为 `0.0`。
- [x] 1.2 在 `myVision/data_processing/post/review_descriptions.py` 的 `ReviewDescriptionProcessor.__init__` 中创建 `InferenceSpeed(self.metrics.fast_triage_speed)` 和 `EventsPerSecond()`，并启动每秒次数窗口；验证现有快速研判处理器测试仍通过。
- [x] 1.3 在 `_run_fast_triage` 提交模型请求前记录 `time.monotonic()`，只在成功返回有效 `output` 后更新平均耗时和每秒次数；验证成功路径会调用两个统计对象，`timeout`、`failed`、`unavailable` 和 `skipped` 路径不会调用。
- [x] 1.4 在 `myVision/stats/util.py` 的 `embeddings_stats` 中按 `fast_triage_speed.value > 0.0` 输出 `fast_triage_speed`（毫秒）和 `fast_triage_events_per_second`（次/秒）；验证零值时不输出这两个键，设置代理值后输出正确四舍五入的结果。
- [x] 1.5 更新 `myVision/test/test_fast_triage_processor.py` 的 `make_processor`，为 `metrics`、`fast_triage_speed` 和 `fast_triage_dps` 提供 mock，并补充成功与非成功路径断言；验证该测试文件通过。
- [x] 1.6 在现有统计测试中补充 `embeddings_stats` 的快速研判用例，验证首次成功前省略字段、首次成功后输出毫秒和每秒次数；验证相关统计测试通过。

## 2. 前端统计展示

- [x] 2.1 在 `web/src/types/stats.ts` 的 `EmbeddingsStats` 中增加可选的 `fast_triage_speed` 和 `fast_triage_events_per_second` 字段；验证 `npx tsc --noEmit` 通过。
- [x] 2.2 在 `web/src/views/system/EnrichmentMetrics.tsx` 中为 `fast_triage` 增加显式处理：速度从毫秒换算为秒、单位使用 `s`、阈值使用 `GenAIThreshold`、分类名使用本地化键；验证系统页的快速研判卡片显示平均推理时间图（秒）和每秒推理次数图。
- [x] 2.3 在 `web/public/locales/en/views/system.json` 和 `web/public/locales/zh-CN/views/system.json` 的 `enrichments.embeddings` 下增加 `fast_triage`、`fast_triage_speed` 和 `fast_triage_events_per_second` 文案；验证 `npm run i18n:extract:ci` 通过。
- [x] 2.4 在 `web/e2e/specs/system.spec.ts` 中增加快速研判统计用例，使用固定的 `stats/history` 和实时 stats 数据覆盖有指标时显示两张图、无指标时不显示、单位与本地化文案正确；验证对应的 Playwright 用例通过。

## 3. 集成验证

- [x] 3.1 运行后端相关单元测试和 `uvx ruff format --check myVision/`、`uvx ruff check myVision/`，验证全部通过。
- [x] 3.2 运行前端 `npm run lint`、`npm run build`、`npm run i18n:extract:ci`，验证全部通过。
- [x] 3.3 运行 `openspec validate fast-triage-enrichment-stats --strict`，验证变更规格和任务清单通过严格校验。
