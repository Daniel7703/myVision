# Proposal

## Why

快速行为研判的提示词编辑区目前把内置提示词和自定义提示词分成两个区域：内置模板只能只读查看，用户必须先点击“以内置提示词为起点”复制到另一个编辑框才能修改。用户无法直接看到并编辑当前真正生效的提示词，也无法把提示词一键转换为当前界面语言。内置内容与自定义内容分离还让“恢复系统原始提示词”和“当前使用哪一份提示词”不够直观。

## What Changes

- 把快速行为研判的内置提示词展示和自定义提示词编辑合并为一个编辑器。编辑器直接显示当前生效的提示词：已有自定义提示词时显示自定义内容，否则显示后端返回的内置模板。
- 用户可以直接在同一个编辑器中修改内容并保存，保存后写入 `review.genai.fast_triage.prompt`；不再需要“以内置提示词为起点”的复制步骤。
- 增加仅显示图标的恢复按钮，其可访问名称和悬停提示为“恢复系统原始内置提示词”。点击后编辑器重新显示内置模板，并清除自定义覆盖；该操作只修改表单，不自动保存，保存后后续研判使用内置提示词。
- 增加仅显示图标的翻译按钮，其可访问名称和悬停提示为“转换成本地语言”。点击后使用已配置的 chat 角色模型，把当前编辑器内容翻译为当前界面语言，保留变量、结构、阈值和规则；结果先以预览形式展示，用户确认后才写入编辑器，且不自动保存。
- 编辑器中的翻译、恢复、加载失败重试以及翻译预览的应用/取消按钮只显示图标，不显示可见文字标题；每个按钮仍提供可访问名称和悬停提示，禁用、处理中和错误行为保持不变。
- 翻译结果必须保留 `$camera`、`$review_start`、`$zones`、`$people_tracked`、`$frame_times`、`$preferred_language` 等变量；缺少变量、超过 20000 字符、未配置 chat 角色、超时或请求失败时给出可读提示并保持原内容不变。
- 保留变量说明、当前使用内置或自定义提示词的标识、加载失败重试和原有长度校验；内置模板继续从只读接口获取，不在前端复制维护。
- 更新配置文档、翻译文案、后端翻译提示词与接口测试、前端配置 e2e，并重新生成 OpenAPI 描述。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-config-ui`: 合并快速研判内置提示词展示和自定义提示词编辑，增加恢复内置提示词、按当前界面语言翻译提示词以及操作按钮仅显示图标的要求。

## Impact

- 前端：`web/src/components/config-form/theme/widgets/FastTriagePromptWidget.tsx`、`web/public/locales/en/views/settings.json`、`web/public/locales/zh-CN/views/settings.json`、`web/e2e/specs/settings/fast-triage-config.spec.ts`。
- 后端：`myVision/genai/prompts.py` 增加快速研判提示词翻译指令；`myVision/api/defs/request/app_body.py` 和 `myVision/api/app.py` 扩展现有 `POST /api/genai/polish` 的 `prompt_type`，复用 chat 角色、超时、围栏清理和错误处理。
- API：`POST /api/genai/polish` 的请求体新增 `fast_triage` 类型，需要重新生成 `docs/static/frigate-api.yaml`。
- 测试：后端提示词构建和 `test_genai_polish.py`，前端 `fast-triage-config.spec.ts` 的合并编辑、恢复、翻译、变量保留、失败场景以及图标按钮的可访问名称和可见文字断言。
- 文档：`docs/docs/configuration/genai/review_summaries.md`。
- 配置结构不变，已有自定义提示词无需迁移；不改变快速研判运行时提示词替换语义、结构化输出 schema、变量替换或通知行为；无新增依赖。
