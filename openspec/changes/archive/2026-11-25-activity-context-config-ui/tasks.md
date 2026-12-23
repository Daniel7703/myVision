# Tasks

## 1. 后端字段文案

- [x] 1.1 修改 `myVision/config/camera/review.py` 中 `activity_context` 的 `description`，不再枚举具体模板名，改为说明可选择内置模板或 `activity_context_templates` 中的名字；验证：`.venv/bin/python -c "from myVision.config.camera.review import GenAIReviewConfig as G; print(G.model_fields['activity_context'].description)"` 输出中不含 `residential_exterior` 等模板名列表
- [x] 1.2 运行 `.venv/bin/python generate_config_translations.py`，重新生成 `web/public/locales/en/config/{cameras,global}.json`；验证：`git diff --stat web/public/locales/en/config/` 只有 `cameras.json` 与 `global.json` 两个文件，且 `activity_context.description` 为新文案，其他字段无差异

## 2. 翻译补齐

- [x] 2.1 在 `web/public/locales/zh-CN/config/cameras.json` 的 `review.genai` 下补 `activity_context` 与 `activity_context_templates` 的 `label`、`description`；验证：`python3 -c "import json;print(json.load(open('web/public/locales/zh-CN/config/cameras.json'))['review']['genai']['activity_context'])"` 输出中文 `label` 与 `description`
- [x] 2.2 在 `web/public/locales/zh-CN/config/global.json` 的 `review.genai` 下补同样的两个条目；验证：脚本打印该路径存在且 `label` 为中文，两项均不为英文回退文案
- [x] 2.3 在 `web/public/locales/en/views/settings.json` 与 `web/public/locales/zh-CN/views/settings.json` 的 `review` 下新增 `activityContext`，覆盖 8 个内置模板名；验证：脚本对比两个文件的键集合与 `ActivityContextEnum` 的 8 个值完全一致，且 JSON 可解析

## 3. 前端下拉

- [x] 3.1 在 `web/src/types/frigateConfig.ts` 的 `review.genai` 类型中补 `activity_context?: string` 与 `activity_context_templates?: Record<string, string>`；验证：`cd web && npx tsc --noEmit`（或 `npm run build` 的 type 阶段）不再报该字段不存在
- [x] 3.2 在 `web/src/components/config-form/sections/section-special-cases.ts` 增加 `review` 分区的 schema 特例：从解析后的 `anyOf` 枚举分支取内置模板名，拼接已保存的 `activity_context_templates` 键与当前取值，把 `genai.activity_context` 扁平化为带 `enum` 的字符串字段；验证：打开 Settings > Global configuration > Review > GenAI，活动上下文为单个下拉，选项包含 8 个内置模板，页面上不再出现类型选择器
- [x] 3.3 在 `web/src/components/config-form/sections/BaseSection.tsx` 增加实时覆盖：用 `currentFormData` 中的 `genai.activity_context_templates` 键与当前取值重建 `enum`，选项集合未变化时返回原 schema 引用；验证：在模板字段中输入新名字 `lobby`（不保存），活动上下文下拉立即出现 `lobby`，可选中并保存成功
- [x] 3.4 在 `web/src/components/config-form/section-configs/review.ts` 的 `genai` uiSchema 中为 `activity_context` 增加 `enumI18nPrefix: "review.activityContext"` 与 `enumI18nOptional: true`；验证：中文界面下选项显示中文名称，自定义模板名按原名显示
- [x] 3.5 在 `docs/docs/configuration/genai/review_summaries.md` 的模板章节补充说明：配置界面以列表选择活动上下文，自定义模板名在编辑时立即出现在选项中；验证：文档渲染后该段落出现在模板清单附近

## 4. 集成验证

- [x] 4.1 运行 `cd web && npm run lint`，无新增错误或警告
- [x] 4.2 运行 `cd web && npm run build`，构建成功
- [x] 4.3 在运行实例上验证：全局与相机级 review 的活动上下文都是下拉；在模板字段输入新名字后下拉立即出现该名字且无需保存即可选中；中文界面下两个字段的标签与描述为中文；整体页面刷新后无配置保存错误；`GET /api/config` 返回的 `activity_context` 仍为模板名而非展开文本
- [x] 4.4 运行 `openspec validate activity-context-config-ui --strict`，零警告

## Workflow follow-up

- 运行 `/opsx-verify-change` 校验实现与工件一致
- 运行 `/opsx-archive-change` 归档本 change，并把两条新要求同步进主 spec `activity-context-profiles`

## 验证记录（2026-11-25）

- `cd web && npx tsc --noEmit` 通过；`npm run lint` 通过（4 个 prettier 警告已用 `npx prettier --write` 修正）；`npm run build` 成功（`✓ built in 3.17s`）
- 浏览器实测（http://localhost:5173，中文界面）：
  - 设置 > 全局配置 > 核查 > 生成式 AI 配置：标签为「活动上下文」「活动上下文模板」，描述均为中文；活动上下文是单个 select，8 个本地化选项，当前值为「室内办公室」
  - 模板字段添加 `lobby` 后未保存时，下拉立即出现 `lobby`，选中并保存成功；`GET /api/config` 返回 `activity_context: "lobby"`、`activity_context_templates: {"lobby": "New Value"}`
  - 移除该模板行并切回 `indoor_office` 后保存，`GET /api/config` 恢复 `activity_context: "indoor_office"`、`activity_context_templates: {}`，刷新后下拉不再包含 `lobby`
  - 摄像头级（摄像头设置 Webcam > 核查 > 生成式 AI 配置）同样是单个下拉，8 个中文选项，继承值 `indoor_office`
  - `activity_context` 始终以模板名存储，不会展开为提示文本
- `openspec validate activity-context-config-ui --strict` 通过
