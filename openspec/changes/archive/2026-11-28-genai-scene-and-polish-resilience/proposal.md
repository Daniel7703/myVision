## Why

活动场景目录在加载中或加载失败时，选择内置场景会被误判为“模板不存在”，提示词也不会填充；润色预览在源文本被修改后仍然可以应用，可能覆盖用户的新内容；仅含空白的自定义提示词还能绕过配置校验。这些问题会让配置界面给出错误反馈或丢失编辑。

## What Changes

- 区分活动场景目录的加载中、加载失败和场景确实不存在三种状态，目录可用后自动补填当前已选场景。
- 润色预览与生成时的源文本绑定；源文本变化后预览失效，禁止用旧预览覆盖新内容。
- `activity_context_prompt` 按去空白后的内容判断是否为空，纯空白视为未设置。
- 为 `POST /genai/polish` 增加有界超时，前端显示超时反馈并允许重试。
- 补充活动场景目录的 HTTP 测试和真实命名空间覆盖测试。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `activity-context-profiles`: 增加场景目录加载/失败状态与空白自定义提示词的校验要求。
- `genai-config-ui`: 增加润色结果随源文本失效和润色请求超时反馈的要求。

## Impact

- `web/src/components/config-form/sections/BaseSection.tsx`
- `web/src/components/config-form/sections/section-special-cases.ts`
- `web/src/components/config-form/theme/widgets/ActivityPromptTextareaWidget.tsx`
- `myVision/config/config.py`
- `myVision/api/app.py`
- `myVision/test/test_activity_contexts.py`、`myVision/test/http_api/`
- `web/e2e/specs/settings/object-caption-polish.spec.ts`
- 不改变活动场景目录、润色接口的请求/响应结构或配置字段
