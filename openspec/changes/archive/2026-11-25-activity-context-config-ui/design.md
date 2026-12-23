# Design

## Context

现状由两个既有机制决定：

- 配置表单的分区 schema 在 `web/src/components/config-form/sections/BaseSection.tsx` 里先经 `extractSectionSchema` 解析（内联 `$ref`），再交给 `modifySchemaForSection` 做分区特例处理，最后在 `ConfigForm` 里由 `transformSchema` 生成 uiSchema：字段带 `enum` 时自动使用 `select` 控件。
- `detect.scene` 已经是同类问题的既有解法：后端字段是自由字符串，前端在 `modifySchemaForSection` 里把已配置的场景名注入成 `enum`，从而得到下拉框。
- 字段文案来自 `web/public/locales/<lang>/config/{global,cameras}.json`，由 `generate_config_translations.py` 从 Pydantic 的 `title` / `description` 生成英文，其他语言由 Weblate 维护；`configForm` 之外的动态选项文案由各分区 uiSchema 的 `enumI18nPrefix` 指向 `views/settings` 命名空间。

## Goals / Non-Goals

**Goals:**

- 活动上下文字段只呈现一个列表选择控件，选项与后端真正接受的名字集合一致。
- 两个字段的中文文案与同表单其他字段一致，内置模板名可读。
- 改动可回退，且不改变配置格式、API 或运行时解析。

**Non-Goals:**

- 不改变后端的字段类型、启动期校验与模板解析。
- 不在本 change 里为所有语言补齐模板名翻译（只有 en 与 zh-CN 手工维护，其余语言沿用 en 回退）。
- 不重做 `activity_context_templates` 的编辑形态（仍是名称到正文的键值编辑）。

## Decisions

### 决策 1：在分区 schema 特例里把 `anyOf` 扁平化为 `enum`

在 `section-special-cases.ts` 增加 `review` 分支：取出 `genai.activity_context`，从解析后的 `anyOf` 中带 `enum` 的分支读出内置模板名，拼上已保存配置里 `activity_context_templates` 的键和当前取值，写成 `{ ...rest, type: "string", enum: choices }`，并丢弃 `anyOf` / `oneOf`。

理由：`transformSchema` 对带 `enum` 的字段自动生成 `select` 控件，不需要新控件；选项来源仍是后端枚举，不会与 `myVision/activity_contexts.py` 漂移。

备选方案：

- 新增自定义 widget 并在 `uiSchema` 指定 `ui:widget`。要在 widget 里同时拿到内置模板名和实时的自定义模板名，需要读 `LiveFormDataContext` 或 `registry.rootSchema`，代码更多，而且 RJSF 仍会按注入的 `enum` 校验，收益不明显。
- 用 `suppressMultiSchema: true` 只渲染第一个 `anyOf` 分支。RJSF 会按 `formData` 匹配分支，自定义模板名落到字符串分支时控件会失去枚举选项。

### 决策 2：编辑过程中实时更新选项

选项列表分两层生成：

1. `modifySchemaForSection` 的 review 分支基于已保存配置生成基线 `enum`（内置模板 + 已保存的自定义模板 + 当前取值）。这一层保证分区 schema 在没有活动表单状态时也自洽。
2. `BaseSection` 在把 schema 交给 `ConfigForm` 之前，用 `currentFormData`（RJSF 的实时表单状态，含未保存的编辑）再覆盖一次 `activity_context` 的 `enum`，把实时的 `activity_context_templates` 键与当前取值并入。

理由：RJSF 会按 schema 的 `enum` 做校验，如果只在 widget 层把未保存的名字塞进下拉，选中它就会触发"取值不在允许范围内"而无法保存。把实时名字并入 schema，校验与选项始终一致。

为避免每敲一个字符就重建 schema 导致 RJSF 重新挂载，覆盖函数在选项集合未变化时返回原 schema 引用；只有在模板键集合或当前取值变化时才生成新对象。

备选方案：

- 自定义 widget 读取 `LiveFormDataContext` 合并选项。控件可以做出来，但 RJSF 仍按 schema `enum` 校验，选中未保存的名字会报错；若同时去掉 `enum`，内置模板名就失去来源，需要新增接口或在 `web/src` 里硬编码清单，两者都比覆盖 schema 更重。
- 用 `suppressMultiSchema: true` 只渲染第一个 `anyOf` 分支。RJSF 会按 `formData` 匹配分支，自定义模板名落到字符串分支时控件会失去枚举选项。

### 决策 3：始终保留当前已保存的取值

即使该名字既不是内置模板也不在当前 `activity_context_templates` 中（例如模板在别处被删除），也要把它加入选项，避免下拉框显示空白并让表单校验失败。该值是否可用由后端启动期校验负责，前端不静默改写。

### 决策 4：选项文案走 `review.activityContext.*`

在 `views/settings.json` 增加 `review.activityContext.<template>` 文案（en 与 zh-CN），uiSchema 里给该字段加：

```json
"ui:options": { "enumI18nPrefix": "review.activityContext", "enumI18nOptional": true }
```

`SelectWidget` 已支持 `enumI18nPrefix`；`enumI18nOptional` 让没有翻译条目的自定义模板名按原名显示，而不是显示缺失键的占位文案。命名沿用同分区已有的 `review.imageSource.*`、`review.frameMode.*` 约定。

### 决策 5：字段文案修正与翻译补齐

`activity_context` 的 Pydantic description 不再枚举具体模板名，改为说明"内置模板或自定义模板名"，避免每次新增模板都要改后端与翻译。英文由 `generate_config_translations.py` 重新生成；zh-CN 在 `config/cameras.json` 与 `config/global.json` 里补上 `activity_context` 与 `activity_context_templates` 的 `label` / `description`。

### 决策 6：补前端类型

`web/src/types/frigateConfig.ts` 的 `review.genai` 目前只有 4 个字段，schema 特例读取 `activity_context_templates` 时需要类型。补 `activity_context?: string` 与 `activity_context_templates?: Record<string, string>`，不改其余类型。

## Risks / Trade-offs

- **[扁平化后前端校验比后端更严]** 下拉只允许内置模板与已定义的自定义模板名，用户无法在 UI 里手填任意名字 → 这是需求本身；仍可通过 `activity_context_prompt` 自由文本覆盖，后端 YAML 编辑不受影响。
- **[实时覆盖导致 schema 频繁变化]** 模板键集合未变时返回原引用，只有键或当前取值变化才重建；重建时 RJSF 会重渲染整个分区，输入焦点由同一批输入元素保持，实测若出现焦点跳动则改为仅在模板键编辑结束（blur）时合并。
- **[未翻译语言显示英文选项名]** → 与现有字段文案的回退行为一致，后续由 Weblate 补齐。
- **[模板库新增模板时忘记补选项文案]** → `enumI18nOptional` 保证至少按原名显示，不会出现空选项或缺失键文案。

## Migration Plan

1. 修改后端 description，用 `.venv/bin/python generate_config_translations.py` 重新生成英文配置翻译。
2. 补 zh-CN 配置翻译与 en / zh-CN 的选项文案。
3. 前端 schema 特例、实时选项覆盖、uiSchema、类型定义。
4. `npm run lint` 与 `npm run build` 通过后，在运行中的实例上打开 Settings > Review > GenAI 验证下拉选项、实时新增模板名与文案。

回滚：还原上述文件即可，配置与数据库无需迁移。

## Open Questions

（无）
