# Tasks

## 1. 会话状态模型与持久化

- [x] 1.1 新增 REVIEW 会话状态模型、URL 查询参数解析与序列化工具，以及版本化 sessionStorage 快照读写和容错解析器，兼容 `id`、`timestamp`、`cameras`、`labels`、`zones`、`group`、`tab` 及明确时间范围参数。验证：运行 `npm exec tsc -- --noEmit` 并补充针对 URL/快照兼容与损坏数据回退的 Playwright 用例。
- [x] 1.2 实现会话状态写入辅助逻辑：URL 使用 replace 导航合并并保留必要 query，高频播放进度、播放/暂停状态与选中事件节流写入 sessionStorage，存储不可用或配额失败时静默降级。验证：Playwright 断言 URL 保持、快照恢复及禁用 sessionStorage 后仍可工作。

## 2. REVIEW 页面恢复与失效回退

- [x] 2.1 在 `web/src/pages/Events.tsx` 接入统一会话状态初始化与同步，恢复筛选、时间范围、选中事件、摄像头和 timeline 模式，移除破坏性 query 清理与 `selectedReviewData` 中的渲染副作用，并稳定 `selectedTimeRange`。验证：`npm exec tsc -- --noEmit`、`npm exec eslint` 及刷新恢复 E2E 用例。
- [x] 2.2 实现失效会话状态分级回退与简短提示：无效或过期字段丢弃，已删除或无权限事件回退，禁用摄像头遵循 `review-camera-filtering` 规则，无法恢复时回退默认 REVIEW 视图。验证：Playwright 覆盖不存在事件、禁用摄像头、越界时间范围场景且无循环提示。

## 3. 录制视图稳定挂载与选择同步

- [x] 3.1 稳定 `RecordingView` 挂载，移除依赖动态 `selectedTimeRange.before` 的重挂载方式；按恢复后的播放位置初始化播放器与时间块，恢复播放/暂停状态，刷新前播放时尝试自动续播，浏览器阻止或媒体未就绪时保持暂停并显示播放按钮，恢复过程不误标已读。验证：Playwright 断言刷新不重建播放器、位置与播放状态恢复、自动播放失败回退暂停。
- [x] 3.2 将右侧事件选择、时间线/详情视图切换和时间点击同步到选中事件、播放位置、URL 与 sessionStorage，保持刷新前最后选择。验证：Playwright 断言右侧切换事件后刷新仍停留在该事件，且 URL 可分享恢复。

## 4. 集成与回归验证

- [x] 4.1 新增或更新 Playwright 规格覆盖 URL/sessionStorage 恢复、损坏存储、分享 `timestamp` 链接、播放器稳定性、右侧事件选择刷新保持及所有回退路径。验证：运行 `npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/review-refresh-state.spec.ts`。
- [x] 4.2 运行现有 REVIEW 回归测试与静态检查，确认无控制台错误、无未授权状态持久化，并确认已读标记、摄像头筛选、风险等级和分析时间戳语义保持不变。验证：运行 `npm run lint`、`npm exec tsc -- --noEmit` 以及 `npx playwright test --config e2e/playwright.config.ts e2e/specs/review.spec.ts`。
- [x] 4.3 通过现有 reviews WebSocket（`useFrigateReviews`）实时合并 `new`、`update`、`end`、`genai` 事件到右侧事件列表，按当前摄像头、标签和区域筛选处理新事件，固定时间范围不阻断新事件；合并期间保持当前选中事件、URL、播放状态和播放器实例，并在 SWR 重新验证时保留已有列表。验证：Playwright 断言 WebSocket 推送新 review 后右侧实时出现且当前选择保持，刷新后仍保持；运行 `npm run e2e:build`、`npx playwright test --config e2e/playwright.config.ts e2e/specs/review-refresh-state.spec.ts e2e/specs/review.spec.ts`、`npm exec tsc -- --noEmit` 和 `npm run lint`。

## Workflow follow-up

- 评审与验证通过后归档变更并确认主规格同步。
