# Proposal

## Why

配置界面里选择 `activity_context` 之后，用户看不到该模板实际会发送给生成式 AI 的提示词。模板正文只存在于 `myVision/activity_contexts.py` 和运行时的提示词拼装过程中，配置界面既不展示内置模板的判定标准，也不展示自定义模板写了什么。用户因此无法在选中模板后核对它是否适合当前场景，也无法确认自定义模板是否真的被采用；要判断效果只能等下一次核查结果生成后从描述里反推。

模板名只是一个引用，模板内容才是行为。选择动作应当能把内容一并呈现出来。

## What Changes

- 后端新增只读的模板目录：`myVision/activity_contexts.py` 提供 `activity_context_catalog()`，按注册顺序返回每个内置模板的 `name`、`title`、`description`、`prompt` 与 `concerns`。
- 新增 API `GET /api/genai/activity_contexts`，使用 `allow_any_authenticated`，返回上述目录。提示词文本仍以后端常量为唯一来源，不在前端复制。
- 前端在 `review.genai.activity_context` 字段下方新增只读预览：显示当前选中模板的本地化名称、模板标题、提示词正文和默认关注事项。切换下拉选项时立即更新，不需要保存。
- 自定义模板名显示 `activity_context_templates` 中对应条目的提示词文本；引用了未定义的名字时给出明确提示。
- 当 `activity_context_prompt` 有内容时，预览注明该自定义提示词优先于模板正文，与运行时的解析顺序一致。
- 预览只读，不写入表单数据，也不改变已保存的配置或 `activity_context` 的取值。
- 新增文案同时补入 `en` 与 `zh-CN` 的 `views/settings.json`；文档说明选择模板后可以在配置界面查看模板内容。
- **BREAKING** 无。API 为新增只读接口，配置格式与运行时行为不变。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `activity-context-profiles`: 新增一条要求，规定配置界面在选择活动上下文后必须展示该模板实际使用的提示词与默认关注事项，并说明自定义提示词覆盖模板时的优先级。

## Impact

- 后端代码：`myVision/activity_contexts.py`（目录函数）、`myVision/api/app.py`（新接口）。无数据库变更。
- 前端代码：新增 `web/src/components/config-form/sectionExtras/ActivityContextPreview.tsx`；`web/src/components/config-form/sectionExtras/registry.ts` 注册渲染器；`web/src/components/config-form/section-configs/review.ts` 为 `genai.activity_context` 增加 `ui:after`。
- 翻译文件：`web/public/locales/{en,zh-CN}/views/settings.json`。
- 文档：`docs/docs/configuration/genai/review_summaries.md`。
- 生成的 API 文档：运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`。
- 测试：`myVision/test/test_activity_contexts.py` 增加目录序列化测试。
