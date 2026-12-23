# Tasks

## 1. 后端翻译提示词与接口

- [x] 1.1 在 `myVision/genai/prompts.py` 增加 `build_fast_triage_prompt_translation_prompt(language)`，要求只翻译、保留变量/规则/阈值/结构且不添加解释；在 `myVision/test/test_genai_prompts.py` 增加语言、变量和“不追加内置规则”断言，运行 `python3 -u -m unittest myVision.test.test_genai_prompts` 验证。
- [x] 1.2 扩展 `GenAIPolishBody.prompt_type` 为包含 `fast_triage`，在 `myVision/api/app.py` 的 `genai_polish` 中按类型选择新 builder；在 `myVision/test/http_api/test_genai_polish.py` 覆盖该类型成功调用、目标语言传递和围栏清理，运行 `python3 -u -m unittest myVision.test.http_api.test_genai_polish` 验证。
- [x] 1.3 在 `myVision/test/http_api/test_genai_polish.py` 补充 `fast_triage` 的管理员权限、空文本、超长、无 chat 角色、超时、空响应和失败断言，运行同一测试文件并确认全部通过。
- [x] 1.4 运行 `ruff check myVision/`、`ruff format --check myVision/` 和 `python3 -u -m mypy --config-file myVision/mypy.ini myVision`，确认后端改动无新增问题。

## 2. 前端合并编辑器与翻译交互

- [x] 2.1 重构 `web/src/components/config-form/theme/widgets/FastTriagePromptWidget.tsx`：用一个编辑器显示当前生效提示词，保留内置/自定义标识、变量说明、加载失败重试和长度计数；移除只读内置 `<pre>` 与“以内置提示词为起点”按钮，使用草稿状态避免清空时被模板回填；编辑器操作按钮统一为仅图标并保留可访问名称和悬停提示，运行 `npx tsc --noEmit` 验证。
- [x] 2.2 在合并编辑器加入仅显示图标的恢复按钮，可访问名称和悬停提示为“恢复系统原始内置提示词”：重置草稿为内置模板并清除自定义覆盖，只修改表单不自动保存；确认按钮无可见文字、带 `aria-label` 和 `title`，并验证清空后保存、恢复后保存和已有自定义内容三种路径。
- [x] 2.3 在合并编辑器加入仅显示图标的翻译按钮，可访问名称和悬停提示为“转换成本地语言”：读取 `genai/roles`，调用 `POST genai/polish` 且 `prompt_type: "fast_triage"`，目标语言使用 `getPreferredLanguageName(i18n.language)`；实现预览、仅图标的应用/取消按钮、请求中禁用、空内容、角色缺失、超时、失败、超过 20000 字符和变量缺失校验，确认应用后不自动保存且所有图标按钮保留可访问名称和悬停提示。
- [x] 2.4 更新 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 的 `cameraReview.fastTriage.prompt` 文案，覆盖合并编辑器、恢复、翻译、预览、应用、取消、图标按钮的可访问名称和悬停提示以及错误提示；按钮文案只用于 `aria-label` 和 `title`，不作为可见标签；运行 `npm run i18n:extract:ci` 验证文案同步。
- [x] 2.5 更新 `web/e2e/specs/settings/fast-triage-config.spec.ts`：覆盖内置模板直接在编辑器中显示、直接编辑保存、恢复内置、翻译成功并应用、目标语言随界面切换、变量保留、缺少变量拒绝应用、无 chat 角色、请求失败和超长结果；用角色和可访问名称定位图标按钮，断言翻译、恢复、重试、应用和取消按钮没有可见文字且带可访问名称和悬停提示；先运行 `npm run e2e:build`，再运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/fast-triage-config.spec.ts` 确认桌面和移动端通过。
- [x] 2.6 更新 `docs/docs/configuration/genai/review_summaries.md` 的 Custom Prompt 小节，说明合并编辑器、直接编辑保存、恢复内置、按界面语言翻译、变量保留、chat 角色依赖和不自动保存；核对文档中的 UI 路径与字段名和实现一致。

## 3. 集成验证

- [x] 3.1 运行 `python3 generate_api_auth_spec.py` 重新生成 `docs/static/frigate-api.yaml`，再运行 `python3 generate_api_auth_spec.py --check` 确认 API 描述同步。
- [x] 3.2 运行前端 `npx prettier --check src/components/config-form/theme/widgets/FastTriagePromptWidget.tsx src/components/config-form/section-configs/review.ts`、`npm run lint`、`npx tsc --noEmit`，确认格式、Lint 和类型检查通过。
- [x] 3.3 运行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate "fast-triage-prompt-editor" --strict`，确认变更规格和任务结构有效。
- [x] 3.4 在设置页手动验证：无自定义时编辑器显示内置模板，修改并保存后显示自定义，恢复后重新显示内置，翻译结果可预览、应用、继续编辑，失败时原内容保持不变；翻译、恢复、重试、应用和取消按钮只显示图标，悬停和聚焦时显示可读提示，键盘和屏幕阅读器可识别。

## Workflow follow-up

- 实现和验证完成后，按项目要求归档 `fast-triage-prompt-editor`。
- 归档后确认主规格 `genai-config-ui` 已同步合并编辑器、恢复、翻译和图标按钮要求。
