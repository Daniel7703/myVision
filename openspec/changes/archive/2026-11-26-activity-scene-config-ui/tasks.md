## 1. 后端字段顺序与英文文案

- [x] 1.1 在 `myVision/config/camera/review.py` 把 `additional_concerns` 字段定义移动到 `activity_context_prompt` 之后，保持默认值、title、description 不变
- [x] 1.2 更新 `activity_context` 的 title 为 `Activity scene`、`activity_context_templates` 的 title 为 `Custom activity scenes`，并同步 description 用词（引用「自定义活动场景」，不枚举模板名）
- [x] 1.3 运行 `python3 generate_config_translations.py`，确认 `web/public/locales/en/config/{global,cameras}.json` 只有预期的 label/description 与顺序变化

## 2. 模板扩展

- [x] 2.1 在 `web/src/components/config-form/theme/templates/WrapIfAdditionalTemplate.tsx` 增加 `additionalPropertyValueLabel` ui 选项，缺省仍为 `configForm.additionalProperties.valueLabel`
- [x] 2.2 在同一模板增加 `additionalPropertyLayout: "stacked"`：条目渲染为独立卡片，场景名与值各占整行，卡片样式为 `rounded-lg bg-secondary p-4`，删除按钮置于卡片右上角，默认布局保持现状
- [x] 2.3 确认竖排模式下 key 的只读、重命名校验、`preventKeyRename`、错误提示等既有行为不受影响

## 3. review 分区 uiSchema

- [x] 3.1 在 `web/src/components/config-form/section-configs/review.ts` 为 `activity_context_templates` 配置 `additionalProperties`：`ui:widget: "textarea"`、`ui:options: { rows: 8, size: "full", additionalPropertyLayout: "stacked" }`
- [x] 3.2 让该字段引用新的标签键（场景名 / 上下文提示词）与场景名占位符
- [x] 3.3 核对 GenAI 分区字段实际顺序为 enabled → activity_context → activity_context_templates → activity_context_prompt → additional_concerns → 其余字段，确认 `fieldOrder` 无需新增条目

## 4. 界面文案

- [x] 4.1 更新 `web/public/locales/zh-CN/config/{global,cameras}.json`：`activity_context.label` 改为「活动场景」、`activity_context_templates.label` 改为「自定义活动场景」，并同步两条 description；`activity_context_prompt.label` 保持「活动上下文提示」
- [x] 4.2 在 `web/public/locales/{en,zh-CN}/views/settings.json` 的 review 命名空间新增场景名与上下文提示词标签（含占位符）
- [x] 4.3 运行 `npm run i18n:extract:ci`（在 `web/` 下），确认语言文件与源码同步

## 5. 文档

- [x] 5.1 更新 `docs/docs/configuration/genai/review_summaries.md` 中引用界面字段名与路径的段落
- [x] 5.2 更新 `docs/docs/configuration/genai/config.md` 中 `Activity context prompt` 与 `Additional concerns` 的界面路径描述

## 6. 验证

- [x] 6.1 在 `web/` 下运行 `npx tsc --noEmit`、`npm run lint`、`npm run build`
- [x] 6.2 浏览器实测（admin 登录）：确认两个字段新名称、额外关注事项位于活动上下文提示之后、每条自定义场景为竖排卡片、提示词文本框为整宽 8 行
- [x] 6.3 实测新增与删除多条自定义场景，确认各卡片互不影响；确认全局与相机两个层级顺序一致
- [x] 6.4 回归 `logger.logs`、`environment_vars`、`genai` provider 三个使用 `additionalProperties` 的分区，确认仍为原左右两栏布局
- [x] 6.5 检查 `web/e2e/fixtures/mock-data/config-schema.json` 是否包含过期顺序，必要时按 `PYTHONPATH=. python3 web/e2e/fixtures/mock-data/generate-mock-data.py` 重新生成
