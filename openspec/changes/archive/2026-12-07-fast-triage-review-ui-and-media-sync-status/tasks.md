# Tasks

## 1. 后端快速研判输出新增分值与风险等级

- [x] 1.1 在 `myVision/genai/types.py` 的 `FastTriageOutput` 中新增必填 `score: float`（0 到 1）和 `risk_level: int`（0 到 2），并添加模型级校验：行为列表为空时必须为 0/0，行为列表非空时风险等级必须为 1 或 2；运行 `python3 -u -m unittest myVision.test.test_fast_triage_models` 验证边界值和矛盾组合被拒绝
- [x] 1.2 更新 `myVision/genai/prompts.py` 的内置快速研判提示词和规则，明确分值是总体判断而非单个行为置信度，风险等级使用 0 正常、1 需要复核、2 安全关注，且与行为列表保持一致；运行 `python3 -u -m unittest myVision.test.test_genai_prompts` 验证提示词和结构化输出 schema 包含新字段
- [x] 1.3 更新 `docs/docs/configuration/genai/review_summaries.md` 中快速研判结果字段说明，补充 `score` 和 `risk_level` 的含义、取值范围及与行为列表的关系，并确认文档中的示例与实际 schema 一致

## 2. 前端类型与结果归一化

- [x] 2.1 在 `web/src/types/review.ts` 的 `FastTriageResult` 中增加可选 `score` 和 `risk_level`，保持历史结果兼容；运行 `npm run build` 验证类型检查通过
- [x] 2.2 在 `web/src/utils/fastTriage.ts` 的 `NormalizedFastTriageResult` 中增加 `score` 和 `risk_level`，实现合法值裁剪、缺失时按最高行为置信度和行为是否存在回退、有行为但风险等级为 0 时回退为 1，并按 `summary`、首个行为依据、首个行为标题的顺序生成描述回退

## 3. 快速研判弹窗四字段

- [x] 3.1 改造 `web/src/components/overlay/chip/FastTriageChip.tsx` 的成功结果弹窗，只渲染标题、描述、分值、风险等级四个 `AnalysisField`，分值使用四舍五入百分比，风险等级使用本地化文案，并添加 `fast-triage-description`、`fast-triage-score`、`fast-triage-risk-level` 测试标识；保留失败状态的状态、说明、原因、范围提示和帧信息
- [x] 3.2 在 `web/public/locales/en/views/review.json` 和 `web/public/locales/zh-CN/views/review.json` 中补充风险等级文案，并复用 `views/explore` 的标题、描述、分值、风险等级标签；运行 `npm run i18n:extract:ci` 验证语言文件与源码同步
- [x] 3.3 更新 `web/e2e/specs/fast-triage.spec.ts` 中成功、无行为、失败和历史结果场景，断言四个字段、百分比、风险等级、旧结果回退以及不再展示状态和行为列表；运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/fast-triage.spec.ts` 验证通过

## 4. 核查卡片标题

- [x] 4.1 为 `web/src/components/overlay/chip/FastTriageChip.tsx` 的 `FastTriageChip` 增加 `showTitle` 属性，按总体标题、需要复核、未观察到危险行为、状态文案的顺序选择标签，并保持图标、截断和现有 `data-*` 属性
- [x] 4.2 在 `web/src/components/card/ReviewCard.tsx` 中为缩略图下方的快速研判徽标传入 `showTitle`，确认完整 GenAI 摘要标题仍按原位置展示；在 `web/e2e/specs/fast-triage.spec.ts` 增加卡片标题、缺少标题回退和点击打开弹窗断言，并运行该 spec 验证通过

## 5. 视频窗口顶部标题

- [x] 5.1 对齐 `web/src/components/overlay/chip/FastTriageChip.tsx` 中 `FastTriageSummaryChip` 与 `GenAISummaryChip` 的显示过渡和样式类，确认 `web/src/views/recording/RecordingView.tsx` 桌面主播放器和移动端时间线都由 `FastTriageDialog` 包裹，且完整摘要标题存在时不显示快速研判标题
- [x] 5.2 更新 `web/e2e/specs/fast-triage-video-title.spec.ts`，覆盖顶部居中标题、完整摘要优先、正常行为不显示、失败不显示、点击打开弹窗和历史标题回退；运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/fast-triage-video-title.spec.ts` 验证通过

## 6. 媒体同步状态可见性

- [x] 6.1 在 `web/src/views/settings/MediaSyncSettingsView.tsx` 中按成功、失败、取消三种终态控制右侧状态区域渲染，没有任务、排队中或运行中时隐藏状态标题、状态、起止时间、结果和错误，同时保留运行中控制项禁用逻辑
- [x] 6.2 在 `web/src/views/settings/MediaSyncSettingsView.tsx` 中记录已隐藏的上一任务 ID，提交新任务后立即隐藏旧结果，直到新任务进入终态；请求失败或冲突时不改变隐藏状态
- [x] 6.3 更新 `web/e2e/specs/settings/media-sync-reset.spec.ts`，覆盖无任务隐藏、排队/运行隐藏、成功/失败/取消后显示、新任务提交后旧结果隐藏以及重置模式结果标签；运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/media-sync-reset.spec.ts` 验证通过

## 7. 集成验证

- [x] 7.1 运行 `ruff format --check myVision/`、`ruff check myVision/` 和 `python3 -u -m unittest myVision.test.test_fast_triage_models myVision.test.test_genai_prompts`，确认后端格式、静态检查和快速研判模型与提示词测试通过
- [x] 7.2 运行 `npm run lint`、`npm run build` 和 `npm run i18n:extract:ci`，确认前端类型、Lint、构建和语言文件检查通过
- [x] 7.3 运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/fast-triage.spec.ts e2e/specs/fast-triage-video-title.spec.ts e2e/specs/settings/media-sync-reset.spec.ts`，确认三个受影响的端到端测试全部通过

## Workflow follow-up

- 在项目评审要求满足后归档该变更。
- 归档后运行 `openspec validate "fast-triage-review-ui-and-media-sync-status" --strict` 确认归档结果。
