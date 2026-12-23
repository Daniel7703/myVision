## 1. 后端润色能力扩展

- [x] 1.1 `myVision/api/defs/request/app_body.py`：`GenAIPolishBody` 增加可选 `prompt_type`（`activity_context` / `object_caption`，缺省保持现有行为）
- [x] 1.2 `myVision/genai/prompts.py`：新增 `build_object_prompt_polish_prompt(language)`，要求模型保留原提示词意图、只做结构化 Markdown 与措辞优化、不新增事实
- [x] 1.3 `myVision/api/app.py`：`POST /genai/polish` 按 `prompt_type` 选择提示词构建器，未传时继续使用活动上下文润色提示词
- [x] 1.4 测试：为对象字幕提示润色提示词与端点 `prompt_type` 分支补充用例，验证缺省兼容
- [x] 1.5 运行 `python3 generate_api_auth_spec.py`，确认 `docs/static/frigate-api.yaml` 与端点请求体保持同步

## 2. 润色 widget 参数化并接入字幕提示

- [x] 2.1 `ActivityPromptTextareaWidget.tsx`：从 `ui:options` 读取 `polishI18nPrefix`（默认 `review.activityPromptPolish`）与 `polishPromptType`（默认 `activity_context`），替换硬编码文案键
- [x] 2.2 在 `views/settings` 补充对象字幕润色复用的文案键，保证活动上下文润色现有键与行为不变
- [x] 2.3 `section-configs/objects.ts`：`objects.genai.prompt` 改用 `activityPromptTextarea`（`size: "full"`、`rows: 6`、`polishPromptType: "object_caption"`），`object_prompts` 值保持普通 textarea
- [x] 2.4 浏览器验证：字幕提示润色按钮位置、请求中状态、Markdown 预览、应用与取消、空内容与无 chat 角色提示
- [x] 2.5 前端检查：`npx tsc --noEmit`、`npm run lint`、`npm run i18n:extract:ci`、`npm run build`

## 3. 首选语言改为语言下拉

- [x] 3.1 `section-special-cases.ts`：新增语言选项构造逻辑，基于 `supportedLanguageKeys`、现有语言 key 映射与 `Intl.DisplayNames(["en"], { type: "language" })` 生成「英文语言名」取值
- [x] 3.2 在 review schema 中为 `preferred_language` 注入 enum，并把已保存但不在列表中的值追加为额外选项
- [x] 3.3 `section-configs/review.ts`：`preferred_language` 使用 `enumI18nPrefix: "review.preferredLanguage"`，显示名继续使用 `menu.language.*` 翻译
- [x] 3.4 在 `views/settings` 补齐 34 个语言名称的中英文案（缺失键回退原始取值）
- [x] 3.5 浏览器验证：已有值回显、切换语言后标签变化但保存值不变、未知旧值仍可见、保存后配置只写英文语言名

## 4. 回复风格选项本地化

- [x] 4.1 `section-configs/review.ts`：`response_style` 增加 `enumI18nPrefix: "review.responseStyle"`
- [x] 4.2 在 `views/settings` 补充 `default` / `natural` / `concise` / `detailed` 的中英文案
- [x] 4.3 浏览器验证：中文界面不再显示原始枚举值，英文界面显示英文名称，保存值仍为原枚举

## 5. 新建人脸时从摄像头抓拍样本

- [x] 5.1 在 `snapshotUtil` 或人脸模块新增 `blob → File` 辅助函数，复用 `fetchCameraSnapshot` 与 `latest.jpg`
- [x] 5.2 `FaceCreateWizardDialog` 上传步骤增加来源选择（本地图片 / 从摄像头抓拍），抓拍时从 `config.cameras` 选择相机并展示快照预览，支持重新抓拍
- [x] 5.3 确认后将快照提交到现有 `POST /faces/{name}/register`；无人脸或请求失败时在向导内提示并允许重试或改用上传
- [x] 5.4 确保原有本地上传流程、人脸名称校验与成功后的列表刷新行为不变
- [x] 5.5 更新 Playwright `face-library.spec.ts`：覆盖抓拍成功保存、抓拍无人脸提示、切回本地上传
- [x] 5.6 浏览器实测抓拍流程（选择相机、预览、保存、错误提示）

## 6. 文档与整体验证

- [x] 6.1 `docs/docs/configuration/face_recognition.md`：补充从摄像头抓拍人脸样本的 UI 步骤与限制
- [x] 6.2 `docs/docs/configuration/genai/review_summaries.md` 与 `config.md`：说明首选语言下拉、回复风格本地化、字幕提示润色
- [x] 6.3 全量检查：`npx tsc --noEmit`、`npm run lint`、`npm run i18n:extract:ci`、`npm run build`、相关后端测试、`openspec validate genai-config-and-face-sample-ux`
