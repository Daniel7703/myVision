# Proposal

## Why

`review.genai.activity_context_prompt` 目前只有一个内置默认值，内容是住宅室外防盗语境（driveways、porches、包裹、break-in tools）。任何非住宅场景都只能整段手写 2497 字符的替换文本，既没有可复用的模板，也没有按名字选择的语义，写错了要到运行后看输出才能发现。已落库的 45 条 review 描述里，28 条出现与该场景无关的模板词汇，`potential_threat_level` 45/45 恒为 0，说明这套单一语境对室内办公等场景已经失效。

## What Changes

- 新增内置场景模板库 `myVision/activity_contexts.py`，包含 7 个模板：`residential_exterior`、`indoor_office`、`indoor_home`、`retail`、`parking_lot`、`warehouse`、`generic`。每个模板提供活动上下文正文和该场景的默认关注点。
- `GenAIReviewConfig` 新增 `activity_context` 字段，按名字选择模板（enum 或自定义模板名）；`activity_context_prompt` 保留为自由文本覆盖，设置了就优先使用。
- 新增 `activity_context_templates` 字段，允许在配置里定义自定义模板（名字到正文的映射），与内置模板一起参与解析。
- 默认行为保持不变：`activity_context` 默认 `residential_exterior`，展开后与当前 `activity_context_prompt` 的默认文本逐字相同；`residential_exterior` 的默认关注点为空，因此结构化输出 schema 也不变。
- 模板的默认关注点只在 `additional_concerns` 为空时生效，用户显式配置的关注点始终优先。
- 启动期校验：`activity_context` 无法解析时立即报错并列出可用模板名，而不是把拼错的名字当成正文发给模型。
- **BREAKING** 无。配置字段只增不减，现有 `activity_context_prompt` 用法继续有效。

## Capabilities

### New Capabilities

- `activity-context-profiles`: 场景模板的命名、选择、解析与校验规则，以及模板默认关注点的生效条件。

### Modified Capabilities

（无）

## Impact

- 代码：新增 `myVision/activity_contexts.py`；修改 `myVision/config/camera/review.py`、`myVision/config/config.py`、`myVision/data_processing/post/review_descriptions.py`。
- 配置：`review.genai` 增加 `activity_context` 与 `activity_context_templates` 两个字段，`activity_context_prompt` 默认值改为 `None`。
- 文档：`docs/docs/configuration/genai/review_summaries.md` 扩充模板说明。
- 生成文件：`python3 generate_config_translations.py` 重新生成 `web/public/locales/en/config/{global,cameras}.json`。
- 无 API 变更，无数据库变更，无破坏性配置变更。
