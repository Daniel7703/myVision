## Why

GenAI 配置界面和 Face Library 还有几处需要用户在浏览器之外手工操作的地方：新增人脸样本只能先准备一张图片文件；目标「字幕提示」只能自己写，无法像活动上下文提示词那样交给模型润色；「首选语言」是自由文本，「回复风格」显示未本地化的原始枚举值，容易写错也与界面语言不一致。

## What Changes

- Face Library 新建人脸时，除了上传本地图片，还可以选择摄像头并抓取当前画面作为人脸样本；抓到的画面沿用现有注册接口，由后端自动检测、裁剪并保存。
- 目标「字幕提示」（`objects.genai.prompt`）增加与活动上下文提示词一致的润色按钮：调用 chat 角色，按当前界面语言生成结构化 markdown，先预览再应用。
- 核查 → 生成式 AI 配置的「首选语言」改为下拉选择，选项与设置中的界面语言列表一致，并使用当前界面语言显示语言名称；已保存的非列表值继续保留。
- 「回复风格」的下拉选项文案随界面语言本地化，不再显示 `concise` 等原始枚举值。

## Capabilities

### New Capabilities

- `genai-config-ui`: GenAI 配置界面的编辑体验，包括目标提示词润色、首选语言下拉与回复风格本地化。

### Modified Capabilities

- `face-recognition-training`: 新增人脸样本时支持从摄像头实时抓拍。

## Impact

- 前端人脸：`web/src/pages/FaceLibrary.tsx`、`web/src/components/overlay/detail/FaceCreateWizardDialog.tsx`、`web/src/utils/snapshotUtil.ts`（复用 `fetchCameraSnapshot`）。
- 前端配置表单：`web/src/components/config-form/theme/widgets/ActivityPromptTextareaWidget.tsx`（文案键参数化）、`web/src/components/config-form/section-configs/objects.ts`、`web/src/components/config-form/section-configs/review.ts`、`web/src/components/config-form/sections/section-special-cases.ts`、`web/src/components/menu/GeneralSettings.tsx`（复用语言名称映射）。
- 后端：`myVision/api/defs/request/app_body.py`、`myVision/api/app.py`、`myVision/genai/prompts.py`（新增对象提示词润色构建器）。
- 文案：`web/public/locales/{en,zh-CN}/{views/settings,views/faces,common}.json`。
- 测试与文档：`myVision/test`, `web/e2e/specs/face-library.spec.ts`, `web/e2e/specs/settings/genai.spec.ts`, `docs/docs/configuration/face_recognition.md`, `docs/docs/configuration/genai/*`。
- 无数据库迁移，无配置键或存储格式变更；`preferred_language` 后端仍为字符串，避免破坏已有 YAML。
