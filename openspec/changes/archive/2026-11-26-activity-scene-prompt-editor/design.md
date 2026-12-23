## Context

上一次改动把活动场景做成了「下拉 + 只读预览卡片 + 自定义场景卡片」，字段顺序是活动场景 → 自定义活动场景 → 活动上下文提示 → 额外关注事项。现在要把预览卡片去掉，改成选择场景时直接把提示词填进可编辑的提示词字段，并给两个提示词文本框加模型润色。

现状与约束：

- `review` 分区的字段顺序来自后端 `GenAIReviewConfig` 的 properties 顺序，`review.ts` 的 `fieldOrder` 只把 `genai.enabled` 提到最前。
- 场景正文的唯一来源是后端：内置场景在 `myVision/activity_contexts.py`，前端通过 `GET /api/genai/activity_contexts` 读取；自定义场景正文保存在表单的 `activity_context_templates` 里。
- `activity_context` 下拉目前由 `review.ts` 的 `enumI18nPrefix` 驱动，前端 `SelectWidget` 负责翻译选项。
- `BaseSection` 已经对 `sectionPath === "review"` 做了特例：用 `buildActivityContextChoices` 把自定义场景名合并进下拉，并且它持有分区权威表单数据（`pendingData || formData`），也已经在用 `AlertDialog`。
- rjsf 的自定义 widget 只能写自己绑定的字段；要同时写 `activity_context` 和 `activity_context_prompt`，必须走分区级数据更新。
- 润色要复用 `chat` 角色：`request.app.genai_manager.chat_client` 是同步接口 `chat_with_tools(...)`，未配置时为 `None`。
- 配置键、取值、校验、提示词注入、API 载荷都不能变；已有 `config.yml` 不需要迁移。

## Goals / Non-Goals

**Goals:**

- 选中活动场景后把该场景正文填入「活动上下文提示词」文本框；已有内容时先确认再覆盖。
- 「活动上下文提示」改名为「活动上下文提示词」，文本域整宽、紧贴字段标题。
- 自定义活动场景移到分区最底部。
- 两个提示词字段的标题行右端提供仅含图标的「润色」按钮，按钮与标题垂直居中；结果以 markdown 只读预览呈现，用户确认后才写回。
- 移除只读的场景正文预览卡片。

**Non-Goals:**

- 不改 `activity_context*` 的配置键、枚举值、校验规则与提示词注入逻辑。
- 不改后端模板正文，也不新增 GenAI role。
- 不做提示词版本历史、diff 对比或多候选润色。
- 不把润色结果自动保存到配置。

## Decisions

### 1. 填充逻辑放在分区数据层，不放在 widget

在 `section-special-cases.ts` 增加纯函数 `resolveActivityContextPrompt(name, templates, catalog)` 与 `applyActivityContextFill(previousData, nextData, catalog)`：前者按内置优先、其次当前表单自定义条目解析正文；后者判断「无正文保持」「文本框为空直接填」「非空需确认」三种结果。

`BaseSection` 在 review 分区对 `handleChange` 做一次包装：

- 场景值未变化 → 原样提交。
- 场景值变化且文本框为空 → 把正文合并进同一份数据后提交一次。
- 场景值变化且文本框非空 → 打开确认对话框（复用现有的 `AlertDialog`）；确认后提交合并数据，取消则丢弃这次变更，下拉回退到原值。
- 解析不到正文 → 保持文本框不变，用现有 `undefinedTemplate` 文案提示。
- 用 ref 记录已处理的「场景名 + 写入正文」，避免确认后表单再次回调时重复弹窗。

理由：widget 只拥有自己的字段，从 widget 里写兄弟字段需要解析 `props.id` 路径并调用 `formContext.onFormDataChange`，既脆弱又要复制一份路径知识；而 `BaseSection` 本来就对 review 有特例、持有整份分区数据，确认对话框也已经在用。替代方案「自定义 field 替换整个 genai 对象」影响面更大，会把下拉的 i18n 渲染也一起接管。

### 2. 一个共享的提示词文本域 widget 承担润色

新增 `ActivityPromptTextareaWidget`（`theme/widgets/`，注册名 `activityPromptTextarea`），复用 `TextareaWidget` 的尺寸与行数逻辑，在字段标题行右端叠加仅含图标的「润色」按钮（`absolute` 定位到标题行，与标题垂直居中，`aria-label` 与悬停提示随语言和请求状态变化），下方按需渲染 markdown 只读预览与「应用 / 取消」。

`review.ts` 里两处都改用它：

- `activity_context_prompt`：`ui:widget: "activityPromptTextarea"`、`size: "full"`、`rows: 8`。
- `activity_context_templates.additionalProperties`：保留 `stacked` 卡片与 key/value 标签，只把 value widget 换成同一个。

理由：润色的加载态、错误提示、预览与确认逻辑只写一份；`additionalProperties` 已经支持 `ui:widget`，卡片容器继续由 `WrapIfAdditionalTemplate` 负责，两者互不干扰。

按钮可用性通过 `GET /api/genai/roles`（已有接口，SWR 缓存）判断 chat 角色是否配置：角色数据尚未加载时按钮禁用，未配置 chat 角色时点击给出「请先分配模型」提示，已配置但请求失败时保留文本框内容并弹出可读错误。

### 3. 润色走新的轻量端点，复用 chat 角色

新增 `POST /api/genai/polish`，admin 鉴权（`require_role(["admin"])`），请求体 `{text, language}`，响应 `{markdown}`。

- 未配置 chat 角色、文本为空或超过 20000 字符 → 400。
- 提示词要求：保持原有信息与分级结构，输出结构化 markdown，使用请求指定的语言，不添加解释性开场白或结语。
- 模型返回整体被 ``` 包裹时去掉外层围栏，避免预览里出现多余代码块。
- provider 异常 → 502，消息可读。

理由：`/chat/completion` 带工具调用、系统提示与流式协议，复用成本高且会把润色暴露成一次普通对话；独立端点便于限长与鉴权，也让前端只需处理一种简单响应。接口是同步客户端调用，因此处理函数写成普通 `def`，由 FastAPI 放到线程池。

### 4. 移除只读预览组件，正文只在提示词字段

删除 `ActivityContextPreview` 组件与 `sectionExtras/registry.ts` 的注册，`review.ts` 去掉 `activity_context` 的 `ui:after`。仍然需要的「场景尚未定义提示词」文案保留并复用到填充提示，其余预览专用文案随之删除。

理由：填充后预览内容与文本框完全重复，保留两份还会出现「文本框改了、预览没改」的错觉；删除后场景正文只有一个可编辑落点。

### 5. 字段顺序仍由模型定义驱动

把 `GenAIReviewConfig.activity_context_templates` 移到 `additional_concerns` 之后，顺序变为 enabled → activity_context → activity_context_prompt → additional_concerns → activity_context_templates。与上次改动一致，用 Pydantic 字段顺序驱动界面，避免在 `fieldOrder` 里堆一长串路径。

## Risks / Trade-offs

- [填充依赖目录接口，首屏未加载完成时选场景拿不到正文] → 未解析到正文时只提示、不清空文本框，符合规格；目录接口在分区挂载时即预取。
- [确认对话框与 `handleChange` 相互触发造成循环] → 用 ref 记录已处理的场景与正文组合，只对真正的场景值变化做拦截。
- [自定义场景未保存时填充] → 解析时以即将提交的表单数据为准，未保存的新条目同样可用。
- [润色提示词被模型加围栏或多余说明] → 提示词明确约束，返回后再做一次围栏剥离。
- [8 行文本域 + 预览会让分区变长] → 用户明确要求，预览只在点击后出现，取消即收起。
- [删除预览组件可能遗留注册或文案键] → 任务包含引用搜索、`tsc`、`npm run build` 与 `i18n:extract:ci`。

## Migration Plan

无数据迁移。已保存的 `activity_context_prompt` 保持不变；没有覆盖提示词的用户在下次选择场景时才会填入正文。回滚只需还原代码与语言文件，配置键与取值前后一致。

## Open Questions

无。
