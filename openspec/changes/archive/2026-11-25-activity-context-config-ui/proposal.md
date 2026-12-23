# Proposal

## Why

`review.genai.activity_context` 在配置界面里不是下拉列表。Pydantic 类型是 `ActivityContextEnum | str`，JSON Schema 因此生成 `anyOf: [枚举, 字符串]`，RJSF 会把字段渲染成一个"先选类型、再填值"的组合控件，用户既看不到有哪些内置模板，也容易把模板名拼错（拼错要到启动时才报错）。同时，`activity_context` 与 `activity_context_templates` 两个字段的 label / description 没有进入中文翻译文件，中文界面下这两个字段的说明是英文，与同一张表单里其他字段的语言不一致；字段描述里还硬编码了 7 个模板名，新增 `subway_station` 后已经与实际的 8 个模板不符。

## What Changes

- 配置界面把 `activity_context` 渲染为单一列表选择控件，选项由三部分组成：8 个内置模板、当前表单中 `activity_context_templates` 已定义的自定义模板名（包括尚未保存的新名字）、当前已保存的取值（用于保留历史配置）。不再出现 anyOf 的类型选择器，也不能再手动输入任意字符串。
- 自定义模板名实时联动：在 `activity_context_templates` 中新增或重命名名字时，`activity_context` 的选项立即更新，不需要先保存分区。
- 复用 `detect.scene` 已有的机制：在配置分区 schema 的特例处理中，把该字段的 `anyOf` 扁平化为带 `enum` 的字符串字段。后端字段类型、校验规则、运行时解析逻辑都不变。
- 选项标签本地化：内置模板名在配置界面显示为当前界面语言的名称（例如中文显示"室内办公"），自定义模板名按用户定义的原样显示。
- 补齐中文翻译：`web/public/locales/zh-CN/config/{cameras,global}.json` 增加 `review.genai.activity_context` 与 `activity_context_templates` 的 label / description，与同表单其他字段一致；`views/settings.json` 增加内置模板名的选项文案（中英）。
- 修正字段描述：`myVision/config/camera/review.py` 中 `activity_context` 的 description 不再枚举具体模板名（避免每次新增模板都要改描述并重新生成翻译），改为说明"内置模板 + 自定义模板"的选择方式；重新生成 `web/public/locales/en/config/*.json`。
- 文档：在 `docs/docs/configuration/genai/review_summaries.md` 的模板章节说明配置界面提供下拉选择，自定义模板名在编辑时立即出现在列表中。
- **BREAKING** 无。配置格式不变，已有 `activity_context` 取值继续有效。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `activity-context-profiles`: 新增两条要求，规定活动上下文在配置界面必须以列表选择方式呈现（选项包含内置模板、已定义的自定义模板与当前取值），以及这两个字段的文案与选项名称必须走配置翻译机制并随界面语言显示。

## Impact

- 前端代码：`web/src/components/config-form/sections/section-special-cases.ts`（新增 review 分区的 schema 特例与实时选项合并）、`web/src/components/config-form/sections/BaseSection.tsx`（用当前表单状态覆盖已保存的选项列表）、`web/src/components/config-form/section-configs/review.ts`（uiSchema 选项）、`web/src/types/frigateConfig.ts`（补 `review.genai` 的字段类型，供 schema 特例读取已保存与实时的自定义模板）。
- 后端代码：`myVision/config/camera/review.py` 只改字段 description 文本，无逻辑变更。
- 翻译文件：`web/public/locales/{en,zh-CN}/config/{cameras,global}.json`、`web/public/locales/{en,zh-CN}/views/settings.json`。en 由 `generate_config_translations.py` 生成，zh-CN 手工补齐；其余语言沿用 en 回退，后续通过 Weblate 同步。
- 文档：`docs/docs/configuration/genai/review_summaries.md`。
- 无 API 变更、无数据库变更、无配置格式变更。
