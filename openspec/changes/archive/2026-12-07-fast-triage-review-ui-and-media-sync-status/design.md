# Design: 快速研判核查展示与媒体同步状态

## Context

快速行为研判已经能输出总体标题、危险行为列表和摘要，但核查页面仍用固定的“需要复核”文案代替分析标题，弹窗字段也与完整 GenAI 摘要弹窗不一致。快速研判结果目前没有总体分值和风险等级，因此无法直接复用完整摘要弹窗的标题、描述、分值、风险等级四个字段。

媒体同步页面用 `useJobStatus` 读取 `media_sync` 任务状态。只要存在上一次任务，右侧状态卡、时间、结果和错误就会一直显示；没有任务时也会显示“状态”标题和“未运行”。用户要求状态信息在同步执行完成前保持隐藏。

本变更同时涉及后端结构化输出、前端结果兼容、核查页面展示和设置页面可见性，需要明确字段语义、旧结果回退和任务状态边界。

## Goals / Non-Goals

### Goals

- 快速研判结果新增总体分值 `score` 和风险等级 `risk_level`，并写入内置提示词和结构化输出 schema。
- 成功结果的弹窗只展示标题、描述、分值、风险等级四个字段，字段标签复用完整 GenAI 摘要弹窗的文案。
- 核查页缩略图下方优先显示快速研判标题；没有标题时回退到“需要复核”，再回退到状态。
- 核查视频窗口顶部中间显示快速研判标题，位置、尺寸、圆角和配色与完整 GenAI 摘要标题一致。
- 旧的四字段结果以及缺少新字段的结果继续可读，不抛出异常。
- 媒体同步状态区域只在任务进入成功、失败或取消状态后显示；排队、运行中和没有任务时隐藏。

### Non-Goals

- 不改变快速研判的触发条件、帧数上限、冷却、重试、超时和通知规则。
- 不改变完整 GenAI 摘要的生成、存储或优先级。
- 不新增快速研判配置项或 API 端点。
- 不改变媒体同步任务的执行、删除、重置或结果计算逻辑。
- 不为核查页缩略图新增视频播放器，缩略图下方的标题仍由 `ReviewCard` 渲染。

## Decisions

### 1. 后端输出新增 `score` 和 `risk_level`

`myVision/genai/types.py` 的 `FastTriageOutput` 增加：

- `score: float`，范围 0 到 1，表示本次总体判断的可信度或紧急程度。
- `risk_level: int`，范围 0 到 2，语义与完整 Review 的 `ThreatLevel` 一致：0 正常，1 需要复核，2 安全关注。

保留 `title`、`behaviors`、`summary` 和 `extra="forbid"`。增加模型级校验：

- `behaviors` 为空时，`score` 必须为 0，`risk_level` 必须为 0。
- `behaviors` 非空时，`risk_level` 必须为 1 或 2。
- 分值越界、风险等级越界或与行为列表矛盾时按非法响应处理。

内置提示词明确要求模型输出两个字段，并说明分值是总体判断，不是单个行为的置信度。`build_fast_behavior_triage_response_format()` 继续使用 `FastTriageOutput.model_json_schema()`，因此客户端会自动带上新字段。

### 2. 前端归一化保留旧结果回退

`web/src/types/review.ts` 的 `FastTriageResult` 增加可选 `score?: number` 和 `risk_level?: number`。`web/src/utils/fastTriage.ts` 的 `NormalizedFastTriageResult` 增加 `score: number` 和 `risk_level: number`，并统一处理：

- `score` 合法时限制在 0 到 1；缺失或非法时使用已检测行为的最高置信度，没有行为时使用 0。
- `risk_level` 合法时限制在 0 到 2；缺失或非法时有行为使用 1，没有行为使用 0。
- 有行为但 `risk_level` 显式为 0 时视为矛盾，回退为 1。
- 描述使用 `summary`；缺失时依次回退到首个行为的 `evidence`、首个行为的标题、`noBehavior` 文案。
- `needs_review` 仍由成功状态和行为列表是否非空推导。

旧四字段结果继续转换为行为条目，并使用上面同一套分值和风险等级回退，因此弹窗、卡片标题和通知无需区分新旧结构。

### 3. 弹窗成功字段与完整 GenAI 摘要一致

`FastTriageDialog` 在成功状态下只渲染四个 `AnalysisField`：

- 标题：复用 `views/explore:details.title.label`。
- 描述：复用 `views/explore:details.description.label`。
- 分值：复用 `views/explore:details.score.label`，显示 `Math.round(score * 100)` 加 `%`。
- 风险等级：复用 `views/explore:concerns.label`，使用当前界面语言的风险文案。

风险等级文案新增到 `views/review` 的 `dialog.riskLevel`：

- 0：`Normal` / `正常`
- 1：`Needs review` / `需要复核`
- 2：`Security concern` / `安全关注`

成功状态不再显示状态徽标、行为列表或证据字段。非成功状态保留状态徽标、可读说明和已知原因。范围提示和帧信息保留在四个字段之外。桌面端继续使用 `Dialog`，移动端继续使用 `Drawer`，容器和间距保持不变。

新增测试标识：

- `fast-triage-description`
- `fast-triage-score`
- `fast-triage-risk-level`

### 4. 核查卡片和视频标题复用快速研判标题

`FastTriageChip` 增加 `showTitle?: boolean` 属性，默认 `false`。`ReviewCard` 传入 `showTitle`，其他使用位置保持现状。

标题选择顺序：

1. `showTitle` 为真、状态成功、`needs_review` 为真且有总体标题时，显示总体标题。
2. 状态成功且需要复核但没有标题时，显示原有“需要复核”。
3. 状态成功且没有行为时，显示原有“未观察到危险行为”文案。
4. 非成功状态显示状态文案。

旧结果的 `titleKey` 在组件内翻译，和现有 `FastTriageSummaryChip` 的行为一致。图标、截断、`data-status` 和 `data-needs-review` 保持不变。

视频窗口顶部继续使用 `FastTriageSummaryChip`。该组件已经具备左侧居中定位、圆角、配色和完整摘要标题优先级，只需要补齐与 `GenAISummaryChip` 一致的过渡类，并确认桌面端主播放器和移动端时间线都继续由 `FastTriageDialog` 包裹。标题完整摘要优先、失败不显示、正常行为不显示的条件保持不变。

`ReviewCard` 的缩略图是图片，不在缩略图上添加绝对定位的视频标题。视频标题只出现在 `RecordingView` 的主播放器和移动端时间线。

### 5. 媒体同步状态只在任务完成后显示

`MediaSyncSettingsView` 增加终端状态判断：

```ts
const isTerminalJob =
  currentJob?.status === "success" ||
  currentJob?.status === "failed" ||
  currentJob?.status === "cancelled";
```

只有 `isTerminalJob` 为真时才渲染右侧状态卡、开始时间、结束时间、结果和错误。没有任务、排队中或运行中时不渲染整个状态区域，包括移动端分隔线。

为了在新任务提交后立即隐藏上一次结果，组件记录上一次已完成任务的 `id`：

- 请求返回 202 时，把当前 `currentJob?.id` 记录为 `hiddenJobId`。没有旧任务时使用一个不会与真实任务 ID 冲突的占位值。
- 当 `currentJob.id` 与 `hiddenJobId` 不同且状态为终端状态时，显示新的状态和结果。
- 请求失败或冲突时不改变 `hiddenJobId`，避免误隐藏已有结果。
- 页面刷新后不保留 `hiddenJobId`，如果服务端仍返回上一次已完成任务，则正常显示该任务结果。

普通同步和重置模式共用同一套可见性规则。重置结果字段和标签保持不变。

### 6. 测试策略

- 后端在 `myVision/test/test_genai_prompts.py` 覆盖提示词包含分值和风险等级要求，在快速研判相关测试中覆盖 schema 校验、空行为归零和有行为时风险等级不能为 0。
- 前端为 `normalizeFastTriageResult` 增加新旧结果、缺失字段、越界字段和矛盾字段的单元测试。
- Playwright 更新 `web/e2e/specs/fast-triage.spec.ts`，覆盖核查卡片标题、四字段弹窗、分值百分比、风险等级和旧结果回退。
- Playwright 更新 `web/e2e/specs/fast-triage-video-title.spec.ts`，继续覆盖顶部标题、完整摘要优先级和失败不显示。
- Playwright 更新 `web/e2e/specs/settings/media-sync-reset.spec.ts`，覆盖无任务隐藏、排队/运行隐藏、成功/失败/取消后显示，以及提交新任务后旧结果立即隐藏。

## Risks / Trade-offs

- 新增必填字段会让使用旧自定义提示词且模型没有输出新字段的响应被判为非法。内置提示词和结构化输出 schema 会要求新字段，但已有自定义提示词可能需要用户补充说明。保留前端回退可以保证历史结果仍可展示。
- 成功弹窗移除行为列表和证据字段后，用户只能在通知或结果数据中看到行为详情。这个取舍是为了严格匹配完整 GenAI 摘要弹窗的四个字段。
- 媒体同步用 `hiddenJobId` 隐藏上一次结果，依赖任务 ID 稳定。任务 ID 由后端生成且不会重复，满足当前实现。
- 风险等级沿用 0 到 2 的整数语义，前端新增独立文案，避免依赖完整摘要弹窗中“无”或“正常”的差异。
- 视频顶部标题继续只在快速研判成功、需要复核、存在标题且没有完整摘要标题时显示，避免两个标题重叠。

## Migration Plan

不需要数据库迁移。旧的快速研判结果按现有 JSON 读取，前端归一化补充分值和风险等级。新结果由后端 schema 保证包含 `score` 和 `risk_level`。媒体同步状态只改变前端渲染条件，不改变后端任务数据。

## Open Questions

无。
