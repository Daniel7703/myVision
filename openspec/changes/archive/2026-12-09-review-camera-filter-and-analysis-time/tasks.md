# Tasks

## 1. 核查与历史视频摄像头筛选

- [x] 1.1 在 `web/src/utils/cameraUtil.ts` 新增 `getReviewCameras(config, allowedCameras)`，统一按当前用户可访问、`enabled_in_config === true`、`ui.review !== false`、非回放摄像头过滤，并按 `ui.order` 排序。验证：`npx tsc --noEmit` 通过，函数被后续筛选、查询和回退逻辑共同引用。

- [x] 1.2 将 `ReviewFilterGroup`、`Events.reviewCameras` 和 `RecordingView.effectiveCameras` 改为使用 `getReviewCameras`；`ReviewFilterGroup` 在配置加载后清理不在集合中的 `filter.cameras`，清理后为空时按现有语义回退为 `undefined`。验证：`npx tsc --noEmit` 通过，代码中不再保留三处重复的 `enabled_in_config`/`ui.review` 过滤。

- [x] 1.3 在 `RecordingView` 使用共享集合与 `allCameras` 的交集渲染预览和选择器，并在配置可用后规范化 `mainCamera`：当前 URL 或已保存选择无效时回退到交集第一项，无可用摄像头时置空；`onSelectCamera` 也检查该交集。验证：新增 e2e 打开指向配置关闭摄像头的深链接，断言回退到首个启用摄像头且不会选中关闭摄像头。

- [x] 1.4 扩展 `web/e2e/specs/review.spec.ts` 的摄像头筛选覆盖：配置关闭的摄像头不出现在列表；运行时关闭但配置启用的摄像头仍出现；无符合条件摄像头时显示空状态。验证：`npm run e2e:build` 后运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/review.spec.ts` 通过。

## 2. 完整 Review 摘要完成时间

- [x] 2.1 在 `myVision/data_processing/post/types.py` 的 `ReviewMetadata` 增加可选 `generated_at: float | None`，并在 `myVision/genai/prompts.py::build_review_description_response_format` 中从 JSON schema 的 `properties` 和 `required` 同时移除该字段，确保模型不能生成它。验证：扩展 `myVision/test/test_genai_prompts.py`，断言 `generated_at` 不在提示词 schema 中，测试通过。

- [x] 2.2 在 `myVision/genai/__init__.py::generate_review_description` 成功解析、软校验和规范化后设置 `metadata.generated_at = time.time()`，保留现有 `metadata.time` 为活动开始时间。验证：扩展 `myVision/test/test_genai_providers.py`，断言返回的 `generated_at` 为接近当前时间的 Unix 秒且模型提供的值不会覆盖服务端值，测试通过。

- [x] 2.3 确认 `myVision/data_processing/post/review_descriptions.py` 继续持久化 `metadata.model_dump()`，历史摘要缺少 `generated_at` 时仍可读取；补充旧数据兼容断言。验证：运行相关 review description 与 provider 测试模块通过。

## 3. AI 分析与快速研判完成时间展示

- [x] 3.1 在 `web/src/types/review.ts` 为 `ReviewData.metadata` 增加 `generated_at?: number`；在 `web/src/utils/fastTriage.ts` 的归一化结果中保留有限数值的 `generated_at`，缺失或非有限值时设为 `undefined`。验证：`npx tsc --noEmit` 通过，归一化测试或 e2e 能观察到字段被保留。

- [x] 3.2 在 `web/src/components/overlay/chip/GenAISummaryChip.tsx` 的有效 `generated_at` 存在时增加本地化完成时间字段，使用 `new Date(seconds * 1000).toLocaleString()` 并设置 `data-testid="genai-summary-completed-at"`；缺失或无效时隐藏。同步补齐 `web/public/locales/en/views/explore.json` 与 `zh-CN` 的 `aiAnalysis.completedAt`。验证：扩展 e2e 断言有效时间展示、历史/无效时间隐藏，且其他摘要字段不受影响。

- [x] 3.3 在 `web/src/components/overlay/chip/FastTriageChip.tsx` 的成功和非成功终态内容之后、帧信息之前增加本地化完成时间字段，设置 `data-testid="fast-triage-completed-at"`；缺失或无效时隐藏。同步补齐 `web/public/locales/en/views/review.json` 与 `zh-CN` 的 `dialog.completedAt`。验证：扩展 `web/e2e/specs/fast-triage.spec.ts` 覆盖成功、失败/超时/不可用/跳过和历史缺失场景。

- [x] 3.4 扩展 `web/e2e/specs/fast-triage-video-title.spec.ts` 或相邻 e2e，确认缺少 `generated_at` 的旧快速研判结果不显示完成时间且原有标题行为不变。验证：上述 e2e 在 desktop 与 mobile 项目下通过。

## 4. 集成验证

- [x] 4.1 运行后端格式、静态检查和相关测试，确认新增字段与提示词 schema 没有回归。验证：`uvx ruff format --check myVision/`、`uvx ruff check myVision/`、`mypy`、`generate_review_description`/prompt/review description 相关 unittest 通过。

- [x] 4.2 运行前端静态检查与构建，确认新增筛选函数、时间字段和 i18n 无类型或提取问题。验证：`npm run lint`、`npx tsc --noEmit`、`npm run build`、`npm run i18n:extract:ci` 通过。

- [x] 4.3 运行目标 e2e 套件，覆盖摄像头筛选、主摄像头回退、AI 分析完成时间和快速研判完成时间。验证：先执行 `npm run e2e:build`，再运行 `review.spec.ts`、`fast-triage.spec.ts`、`fast-triage-video-title.spec.ts`，desktop 与 mobile 全部通过。

- [x] 4.4 运行 OpenSpec 严格校验，确认 change 的 specs、design 和 tasks 结构有效。验证：`/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate review-camera-filter-and-analysis-time --strict` 通过。

## Workflow follow-up

- 完成实现与验证后，按项目流程审查并归档该 change。
- 归档后确认主 specs 已同步且无残留 delta 标题。
