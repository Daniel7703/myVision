## Why

配置界面用「活动上下文」这套模板术语来命名场景选择，与用户理解「这个摄像头在看什么场景」的方式不一致；自定义模板用「键 / 值」两栏并排的单行输入，一段几百字的提示词在窄输入框里几乎无法阅读和校对；「额外关注事项」又排在提示词相关字段之前，打断了「选场景、看提示词、补关注点」的阅读顺序。

## What Changes

- 调整配置界面的字段显示名（只改文案，配置键不变）：
  - 「活动上下文」→「活动场景」
  - 「活动上下文模板」→「自定义活动场景」
  - 自定义条目里的「键」→「场景名」，「值」→「上下文提示词」
  - 「活动上下文提示」保持原名称不变（用户明确要求）
- 调整字段排列：把「额外关注事项」移到「活动上下文提示」之后，让模板、提示词、关注点连续阅读。
- 重做「自定义活动场景」编辑器：每个场景一个竖排卡片，上方是场景名输入，下方是占满整行、高度 8 行的提示词文本框，外观与「活动场景」下方的提示词预览卡片保持一致。
- 同步更新英文界面文案与文档中的界面路径描述。
- 无 **BREAKING**：`activity_context`、`activity_context_templates`、`activity_context_prompt`、`additional_concerns` 四个配置键、取值、校验规则、API 载荷和提示词注入行为全部不变。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `activity-context-profiles`: 修改配置界面的字段显示名、字段排列顺序，并新增自定义活动场景编辑器的排版要求。

## Impact

- 前端：`web/src/components/config-form/section-configs/review.ts`（字段顺序与字典编辑器 uiSchema）、`web/src/components/config-form/theme/templates/WrapIfAdditionalTemplate.tsx`（新增值标签覆盖与竖排卡片布局选项）、`web/public/locales/{en,zh-CN}`（配置字段文案与通用标签）。
- 后端：`myVision/config/camera/review.py` 中 `GenAIReviewConfig` 的字段定义顺序（schema 顺序决定配置界面顺序），随后重新生成英文配置翻译。
- 文档：`docs/docs/configuration/genai/review_summaries.md`、`docs/docs/configuration/genai/config.md` 中引用界面字段名与路径的段落。
- 不受影响：运行时模板解析与提示词注入、配置校验、`GET /api/genai/activity_contexts`、已有 `config.yml` 与 e2e mock 数据中的取值。
