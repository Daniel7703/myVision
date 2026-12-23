## 1. 后端润色端点

- [x] 1.1 在 `myVision/genai/prompts.py` 增加提示词构建函数（如 `build_activity_prompt_polish_prompt(language)`），要求保持原信息与分级结构、输出结构化 markdown、使用指定语言且不加解释性开场与结语
- [x] 1.2 在 `myVision/api/app.py` 增加 `POST /genai/polish`（`require_role(["admin"])`，body `{text, language}`）：文本为空、超过 20000 字符、未配置 chat 角色返回 400，成功返回 `{markdown}`，provider 异常返回 502
- [x] 1.3 在端点内对模型返回做外层 markdown 围栏剥离，避免预览出现多余代码块
- [x] 1.4 在 `myVision/test/test_genai_prompts.py` 补提示词构建测试（语言约束、markdown 要求、不要求枚举模板名）
- [x] 1.5 在 `myVision/test/http_api/` 补端点测试：无 chat 角色 400、空文本 400、超长 400、成功返回 markdown、provider 异常 502
- [x] 1.6 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，并用 `--check` 确认同步

## 2. 字段顺序与移除只读预览

- [x] 2.1 在 `myVision/config/camera/review.py` 把 `activity_context_templates` 移到 `additional_concerns` 之后，其余字段顺序不变
- [x] 2.2 运行 `.venv/bin/python generate_config_translations.py`，确认英文配置文案只有顺序变化
- [x] 2.3 从 `web/src/components/config-form/section-configs/review.ts` 移除 `activity_context` 的 `"ui:after": { render: "ActivityContextPreview" }`
- [x] 2.4 删除 `web/src/components/config-form/sectionExtras/ActivityContextPreview.tsx` 与 `sectionExtras/registry.ts` 中的注册，确认没有其他引用
- [x] 2.5 清理仅被预览组件使用的文案键，保留填充提示需要的 `undefinedTemplate` 文案

## 3. 选择场景后填充提示词

- [x] 3.1 在 `web/src/components/config-form/section-special-cases.ts` 增加 `resolveActivityContextPrompt` 与 `applyActivityContextFill` 纯函数：内置场景优先、其次当前表单自定义条目，返回「保持 / 填充 / 需确认」三种结果
- [x] 3.2 在 `BaseSection` 的 review 分区预取 `genai/activity_contexts` 目录，并在提交前拦截 `genai.activity_context` 变化
- [x] 3.3 文本框为空时直接把场景正文合并进同一份表单数据；文本框非空时用现有 `AlertDialog` 确认，确认后覆盖，取消则丢弃变更并保持原场景
- [x] 3.4 场景解析不到正文时保持文本框不变并提示该场景尚未定义提示词
- [x] 3.5 用 ref 记录已处理的「场景名 + 正文」组合，避免确认后重复弹窗或重复写入
- [x] 3.6 确认相机级与全局配置都走同一逻辑，且只影响当前分区的表单数据

## 4. 提示词润色按钮与预览

- [x] 4.1 新增 `web/src/components/config-form/theme/widgets/ActivityPromptTextareaWidget.tsx`：复用文本域尺寸与行数逻辑，在字段标题行右端渲染仅含图标的「润色」按钮（与标题垂直居中，`aria-label` 与悬停提示可访问）
- [x] 4.2 在 `theme/frigateTheme.ts` 注册该 widget（名称 `activityPromptTextarea`）
- [x] 4.3 点击润色时读取当前语言调用 `POST /api/genai/polish`，请求中禁用按钮并显示处理中状态，重复点击不重复提交
- [x] 4.4 成功后在文本框下方渲染只读 markdown 预览（复用 `react-markdown`）与「应用 / 取消」：应用写入当前字段，取消关闭预览且不改内容
- [x] 4.5 文本框为空时提示先填写提示词且不发请求；通过 `GET /api/genai/roles` 判断 chat 角色，未配置时点击给出提示，角色数据未加载时禁用按钮；请求失败显示可读错误
- [x] 4.6 在 `review.ts` 把 `activity_context_prompt` 改用新 widget（`size: "full"`、`rows: 8`），并把 `activity_context_templates.additionalProperties` 的 value widget 换成同一个，保留 `stacked` 布局与场景名/提示词标签

## 5. 文案与布局

- [x] 5.1 更新 `web/public/locales/zh-CN/config/{global,cameras}.json`：`activity_context_prompt.label` 改为「活动上下文提示词」，英文保持 "Activity context prompt"
- [x] 5.2 在 `web/public/locales/{en,zh-CN}/views/settings.json` 新增润色相关文案键：按钮、处理中、预览标题、应用、取消、空内容提示、未配置 chat 提示、失败提示、覆盖确认标题与正文
- [x] 5.3 确认「活动上下文提示词」文本域整宽并直接位于字段标题与说明之后，不被预览或相邻字段挤压
- [x] 5.4 在 `web/` 下运行 `npm run i18n:extract:ci`，确认语言文件与源码同步

## 6. 文档

- [x] 6.1 更新 `docs/docs/configuration/genai/review_summaries.md`：说明选择场景即填充提示词、覆盖前需确认、只读预览卡片已移除、自定义场景位于分区底部
- [x] 6.2 在同一文档补充润色按钮、预览与应用流程，以及需要配置 chat 角色的前提
- [x] 6.3 更新 `docs/docs/configuration/genai/config.md` 中 GenAI 分区的字段顺序与新字段名

## 7. 验证

- [x] 7.1 后端：`.venv/bin/python -m unittest myVision.test.test_genai_prompts` 与新增端点测试通过，`uv tool run ruff@0.14.5 check` 通过
- [x] 7.2 前端：`npx tsc --noEmit`、`npm run lint`、`npm run build` 通过
- [x] 7.3 浏览器实测：选择内置场景填满空文本框；已有内容时确认覆盖与取消回退两条路径；选择自定义场景填入自定义正文；解析不到的场景名保持原值并提示
- [x] 7.4 浏览器实测润色：主提示词与自定义场景两处按钮分别工作，预览为 markdown，应用后写回，取消不改内容，空内容与未配置 chat 时有对应提示
- [x] 7.5 浏览器实测布局与顺序：活动场景 → 活动上下文提示词 → 额外关注事项 → 自定义活动场景（最底部），文本域整宽紧贴标题，无残留预览卡片，全局与相机一致
- [x] 7.6 重新生成 `web/e2e/fixtures/mock-data/config-schema.json`，确认只包含字段顺序变化
