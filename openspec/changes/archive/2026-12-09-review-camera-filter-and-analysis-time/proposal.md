# Proposal

## Why

核查历史视频的摄像头筛选列表目前会列出已在配置中关闭的摄像头，用户选择后容易得到空结果或误以为录像缺失。AI 分析弹窗和快速行为研判弹窗只展示分析内容，不展示分析完成时间，用户难以判断结果的新旧程度和是否对应本次查看的录像。

本变更把“开启的摄像头”定义为配置启用状态 `enabled_in_config === true`，不采用运行时的暂停/启用状态。关闭的摄像头和回放摄像头不再出现在核查与历史视频的摄像头筛选列表中。

## What Changes

- 核查、历史视频右上角的摄像头筛选列表只展示同时满足以下条件的摄像头：
  - 当前用户有权限访问；
  - `cameras.<name>.enabled_in_config === true`；
  - `cameras.<name>.ui.review !== false`；
  - 不是回放摄像头。
- 摄像头选择器不再把关闭的摄像头作为可选值，初始主摄像头和筛选结果不得回退到关闭的摄像头。
- 保持现有 `ui.review` 过滤、摄像头分组、排序和权限行为不变。
- AI 分析弹窗增加“分析完成时间”字段：
  - 后端在完整 Review 摘要生成完成时写入服务端时间戳；
  - 该时间戳由服务端填充，不来自模型输出；
  - 前端以当前界面语言格式化展示；
  - 历史数据缺少时间戳时不展示该字段。
- 快速行为研判弹窗增加“分析完成时间”字段：
  - 复用结果中已有的 `generated_at`；
  - 成功、失败、超时、不可用和跳过等已有完成时间的结果均可展示；
  - 历史结果缺少 `generated_at` 时不展示该字段。
- 补充 en 和 zh-CN 文案，所有新增用户可见文本使用 `t()`。
- 更新相关后端测试、前端测试和 e2e，覆盖关闭摄像头被隐藏、时间戳展示和历史兼容。

## Capabilities

### New Capabilities

- `review-camera-filtering`：定义核查和历史视频摄像头筛选列表只展示配置启用、权限允许且参与 Review 的摄像头。
- `review-analysis-timestamps`：定义 AI 分析摘要与快速行为研判结果的完成时间来源、展示格式和历史兼容行为。

### Modified Capabilities

- `genai-behavior-fast-triage`：快速研判弹窗的字段要求从“仅标题、描述、分值、风险等级”扩展为在存在完成时间时额外展示分析完成时间。

## Impact

- 前端：
  - `web/src/components/filter/ReviewFilterGroup.tsx`
  - `web/src/views/recording/RecordingView.tsx`
  - `web/src/pages/Events.tsx`
  - `web/src/components/overlay/chip/GenAISummaryChip.tsx`
  - `web/src/components/overlay/chip/FastTriageChip.tsx`
  - `web/src/utils/fastTriage.ts`
  - `web/src/types/review.ts`
  - `web/public/locales/{en,zh-CN}/views/{explore,review}.json`
- 后端：
  - `myVision/data_processing/post/types.py`
  - `myVision/genai/__init__.py`
  - `myVision/genai/prompts.py`
  - Review 摘要持久化与相关测试
- 测试：
  - 新增或更新 review/recording 摄像头筛选 e2e；
  - 更新 AI 分析弹窗与快速研判弹窗 e2e；
  - 增加后端元数据生成、提示词 schema 排除服务端字段的测试。
- 不涉及数据库迁移；`metadata.generated_at` 和 `fast_triage.generated_at` 均为兼容的可选字段。
