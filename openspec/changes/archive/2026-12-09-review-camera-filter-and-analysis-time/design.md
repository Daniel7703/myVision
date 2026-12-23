# Design

## Context

参见 `proposal.md` 的动机。当前实现有三个相关缺口：

- `ReviewFilterGroup`、`Events.reviewCameras` 和 `RecordingView.effectiveCameras` 各自使用“允许摄像头 + `ui.review !== false`”计算历史/核查摄像头集合，没有检查 `enabled_in_config`，也没有统一处理已失效的主摄像头选择。
- 完整 Review 摘要的 `ReviewMetadata` 只有表示活动开始时间的 `time`，没有记录摘要生成完成时间；模型提示词 schema 目前会显式移除 `time`，新增的服务端字段也必须从 schema 中移除。
- 快速研判结果后端已经写入 `generated_at`，但前端 `normalizeFastTriageResult` 丢弃了该字段，弹窗也没有展示。

本变更不涉及数据库迁移，只增加可选元数据字段并调整前端筛选和展示逻辑。

## Goals / Non-Goals

**Goals:**

- 为核查和历史视频建立唯一的“可参与 Review 的配置启用摄像头”集合，供筛选列表、Review 查询和主摄像头回退共同使用。
- 在完整 Review 摘要中写入服务端权威完成时间，并在 AI 分析弹窗和快速研判弹窗中一致、本地化地展示。
- 保持历史数据、权限、摄像头分组、排序和运行时暂停状态的既有行为。

**Non-Goals:**

- 不改变 `enabled_in_config` 与运行时 `enabled` 的语义，也不改变摄像头管理页的开关行为。
- 不修改 Review 数据库表结构、API 响应结构或排序规则。
- 不把完成时间添加到 Review 卡片、通知或其他非目标弹窗。

## Decisions

### 1. 用共享工具函数定义 Review 摄像头集合

在 `web/src/utils/cameraUtil.ts` 增加 `getReviewCameras(config, allowedCameras)`，统一返回按 `ui.order` 排序的摄像头名称，过滤条件为：

- 在 `allowedCameras` 中；
- `config.cameras[name].enabled_in_config === true`；
- `config.cameras[name].ui.review !== false`；
- 不是回放摄像头。

`ReviewFilterGroup`、`Events.reviewCameras` 和 `RecordingView.effectiveCameras` 都改用该函数。这样避免三个组件各自维护过滤条件，也确保下拉列表、Review 查询和主摄像头回退使用同一集合。

备选方案是只在 `ReviewFilterGroup` 过滤。该方案无法阻止 URL 或已保存状态把配置关闭的摄像头设为主摄像头，也无法保证 `Events` 的接口查询使用同一集合。只在 `CamerasFilterButton` 过滤同样不足，因为按钮只负责展示选项，不负责清理已选状态。

### 2. 清理无效筛选并规范化主摄像头

`ReviewFilterGroup` 在配置加载后检查 `filter.cameras`，移除不在当前 Review 摄像头集合中的名称；清理后为空时按现有语义设为 `undefined`（表示全部摄像头）。

`Events` 使用共享函数生成 `reviewCameras`，并继续把它传给 `RecordingView`。`RecordingView` 在 `allCameras` 与共享集合的交集上渲染预览和选择器，并用一个受 `config` 保护的 effect 规范化 `mainCamera`：当前选择无效时回退到交集的第一项；没有可用摄像头时置空。`onSelectCamera` 也改为检查该交集，避免其他入口绕过过滤。

备选方案是仅在首次渲染时计算回退。配置通过 SWR 异步到达，首次渲染时集合可能为空，因此必须在配置和可用集合变化时重新校正。

### 3. 完整摘要完成时间由服务端生成

在 `myVision/data_processing/post/types.py` 的 `ReviewMetadata` 增加可选字段 `generated_at: float | None`。在 `myVision/genai/__init__.py::generate_review_description` 成功解析、软校验和规范化之后，设置 `metadata.generated_at = time.time()`，与现有 `metadata.time = review_data["start"]` 放在同一后处理阶段。

`myVision/genai/prompts.py::build_review_description_response_format` 从 `model_json_schema()` 生成的 `properties` 和 `required` 中同时移除 `generated_at`，与 `time` 一样只允许服务端写入。

备选方案是复用 `time` 或让前端使用当前时间。前者语义错误（活动开始时间不是分析完成时间），后者会受浏览器时钟和时区影响，也无法代表服务端实际完成时刻。

### 4. 前端保留并格式化完成时间

- `web/src/types/review.ts` 的 `ReviewData.metadata` 增加 `generated_at?: number`，`FastTriageResult` 已存在该字段。
- `web/src/utils/fastTriage.ts` 在归一化时保留有限数值的 `generated_at`；缺失或非有限数值时设为 `undefined`。
- `GenAISummaryChip.tsx` 和 `FastTriageChip.tsx` 在有效时间存在时增加一个 `AnalysisField`，值为 `new Date(seconds * 1000).toLocaleString()`，与现有页面一致地使用浏览器本地时区和界面语言。
- AI 分析时间放在摘要字段之后；快速研判时间放在成功/非成功内容之后、帧信息之前，因此成功和失败终态都能展示。
- 使用 `data-testid` 便于 e2e：AI 分析为 `genai-summary-completed-at`，快速研判为 `fast-triage-completed-at`。

备选方案是新增统一的时间格式化工具。当前两个弹窗只需要浏览器本地化展示，直接复用 `toLocaleString()` 更小；如果后续更多界面需要，再抽取工具函数。

### 5. 文案与测试边界

新增 `views/explore.json` 的 `aiAnalysis.completedAt` 和 `views/review.json` 的 `dialog.completedAt`，同时补齐 zh-CN。所有用户可见文本继续通过 `t()`。

测试覆盖：

- `getReviewCameras` 的过滤、排序和权限行为；
- 摄像头筛选下拉不出现配置关闭的摄像头，运行时关闭但配置启用的摄像头仍出现；
- 初始主摄像头和 URL 回退不落到配置关闭摄像头；
- `ReviewMetadata` 包含近期 `generated_at`，提示词 schema 不包含该字段；
- AI 分析和快速研判弹窗在有效时间下展示、历史/无效时间下隐藏。

## Risks / Trade-offs

- **配置异步加载导致误清空筛选** → 清理 effect 仅在 `config` 可用后运行，并且只移除无效项；清理后为空时回退为“全部”。
- **主摄像头回退产生额外渲染或短暂空查询** → 仅在配置可用且当前选择无效时更新；使用交集的第一项，避免反复切换。
- **运行时暂停的摄像头仍显示** → 这是用户确认的产品语义；筛选只反映配置启用状态，不监听运行时开关。
- **浏览器本地化导致 e2e 期望值不稳定** → 测试中使用同一 `toLocaleString()` 计算期望值并断言标签可见，不硬编码时区文本。
- **历史记录缺少完成时间** → 字段保持可选，弹窗条件渲染；旧数据不报错、不显示占位值。

## Migration Plan

1. 先发布后端字段和提示词 schema 变更；新生成的摘要开始写入 `generated_at`。
2. 前端随同发布，旧摘要因字段缺失继续正常显示。
3. 无需数据回填或数据库迁移；回滚时旧代码会忽略新增字段。
