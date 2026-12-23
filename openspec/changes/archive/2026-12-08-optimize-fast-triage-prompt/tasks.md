# Tasks

## 1. 重写内置提示词与风险等级定义

- [x] 1.1 重写 `myVision/genai/prompts.py` 中的 `FAST_TRIAGE_PROMPT_TEMPLATE`，保持英文，压缩到 2000 字符以内，保留六个变量，按“任务与范围 / 报告与排除 / 输出字段 / Sequence”组织内容；明确 `title`、`summary`、`score`、`risk_level` 与 UI 的对应关系，定义 `risk_level` 0 无风险、1 可疑行为或现象、2 严重行为或现象，并写明提示词列举的翻越、逃票、打斗、摔倒、人群骚乱、着火/烟雾/爆炸、追赶/投掷/破坏、进入限制区域等行为或现象一旦识别必须使用 2；验证 `len(FAST_TRIAGE_PROMPT_TEMPLATE) <= 2000` 且六个 `$variable` 均存在。
- [x] 1.2 更新 `myVision/test/test_genai_prompts.py`，增加模板长度、变量完整性、危险行为范围、正常活动排除、字段语义、风险等级三档定义、列举行为固定为 2、直接标题和模糊措辞禁令的断言；把旧的 `Your task is to review a short sequence` 回退断言改为新模板中的稳定文本；运行 `python3 -u -m unittest myVision.test.test_genai_prompts` 并确认通过。
- [x] 1.3 更新 `myVision/test/test_fast_triage_models.py` 中 `test_behaviors_require_a_review_or_security_risk_level` 的命名和注释，使其反映“可疑行为或现象 / 严重行为或现象”语义；不改变 `FastTriageOutput` 的字段和校验逻辑；运行 `python3 -u -m unittest myVision.test.test_fast_triage_models` 并确认通过。
- [x] 1.4 更新 `docs/docs/configuration/genai/review_summaries.md` 中关于内置模板、自定义提示词、风险等级和输出字段的说明：写明 0 无风险、1 可疑行为或现象、2 严重行为或现象，提示词列举的行为或现象使用 2，UI 只展示标题、描述、评分和风险等级，`behaviors` 用于判定是否需要人工复核；核对字段名与 `FastTriageOutput` 一致。
- [x] 1.5 更新 `docs/docs/configuration/review.md`、`docs/docs/configuration/genai/review_summaries.md` 等用户文档中出现的旧风险等级措辞（如“正常 / 需要复核 / 安全关注”或“0 normal / 1 needs review / 2 security concern”），确保快速研判相关描述与新语义一致。

## 2. 更新前端文案

- [x] 2.1 更新 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 中的 `cameraReview.fastTriage.prompt.replacementHelp`，说明快速研判弹窗只展示标题、描述、评分和风险等级，`behaviors` 不作为独立字段展示，并保留危险行为范围、正常活动排除、清晰标题、可见依据和人工复核措辞；运行 `npm run i18n:extract:ci` 并确认两个语言的键和值都存在。
- [x] 2.2 更新 `web/e2e/specs/settings/fast-triage-config.spec.ts` 中对替换说明的断言，确认自定义提示词警告和帮助文本仍可见；在 `web/` 下运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/fast-triage-config.spec.ts` 并确认通过。
- [x] 2.3 在 `web/public/locales/en/views/review.json` 和 `web/public/locales/zh-CN/views/review.json` 中新增快速研判专属风险等级键（如 `risk.noRisk`、`risk.suspicious`、`risk.serious`），英文为 `No risk`、`Suspicious behavior or phenomenon`、`Serious behavior or phenomenon`，简体中文为“无风险”“可疑行为或现象”“严重行为或现象”；更新 `web/src/components/overlay/chip/FastTriageChip.tsx` 的 `FastTriageRiskLevel` 使用这些键，MUST NOT 修改 `views/events` 中供完整摘要弹窗和告警标签复用的 `normalActivity`、`needsReview`、`securityConcern`。
- [x] 2.4 更新 `web/e2e/specs/fast-triage.spec.ts` 中风险等级 0/1/2 的英文和中文断言：0 显示 `No risk`/“无风险”，1 显示 `Suspicious behavior or phenomenon`/“可疑行为或现象”，2 显示 `Serious behavior or phenomenon`/“严重行为或现象”；确认完整摘要弹窗和告警标签仍显示原有文案；在 `web/` 下运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/fast-triage.spec.ts` 并确认通过。

## 3. 集成验证

- [x] 3.1 运行 `python3 -u -m unittest myVision.test.test_genai_prompts myVision.test.http_api.test_genai_fast_triage_prompt myVision.test.test_fast_triage_client myVision.test.test_fast_triage_processor myVision.test.test_fast_triage_models myVision.test.test_fast_triage_storage`，确认内置模板、只读接口、自定义替换、schema 校验、风险等级校验和结果存储均未回归。
- [x] 3.2 运行 `ruff check myVision/genai/prompts.py myVision/test/test_genai_prompts.py myVision/test/test_fast_triage_models.py`、`ruff format --check myVision/genai/prompts.py myVision/test/test_genai_prompts.py myVision/test/test_fast_triage_models.py`，并在 `web/` 下运行 `npm run lint`，确认后端和前端静态检查通过。
- [x] 3.3 在未配置自定义提示词的测试摄像头上分别使用正常活动、跌倒或打斗、以及未列入严重清单的较低严重度危险行为片段触发快速研判，确认正常活动返回空 `behaviors`、`score` 和 `risk_level` 为 0；列举的跌倒、打斗、逃票等行为返回 `risk_level` 2；未列入严重清单的较低严重度危险行为返回 `risk_level` 1；确认 `title` 可直接展示且与 `summary` 不重复；记录模板长度和一次请求的耗时作为人工检查结果。人工验证结果：正常活动返回空 `behaviors`、`score` 0、`risk_level` 0；跌倒、打斗、逃票均返回 `risk_level` 2，标题可直接展示且与摘要不重复；模板长度 1948 字符，请求耗时约 2.7-8.8 秒。现有素材中未观察到未列入严重清单的 `risk_level` 1 场景（多次尝试被判为正常活动或 `risk_level` 2），经用户确认豁免该场景的实机验证。
- [x] 3.4 复查 `git diff`，确认没有修改 `FastTriageOutput` 的字段和数值校验、请求参数、触发条件、超时、通知逻辑、数据库列或 API 结构；确认按批准范围在既有 `fast_triage` JSON 中写入 `score` 和 `risk_level`，风险等级语义和快速研判弹窗文案已更新，且没有覆盖工作区中与本变更无关的未提交修改。
- [x] 3.5 在 `myVision/data_processing/post/review_descriptions.py` 的 `_finish_fast_triage` 中透传并存储模型返回的 `output.score` 和 `output.risk_level`，成功结果写入既有 `fast_triage` JSON，失败结果不新增空字段；更新 `myVision/test/test_fast_triage_processor.py` 的 `make_output` 及成功/无行为断言，必要时更新 `myVision/test/test_fast_triage_storage.py`；运行 `python3 -u -m unittest myVision.test.test_fast_triage_processor myVision.test.test_fast_triage_storage` 并确认通过。

## Workflow follow-up

- 在项目评审通过后归档本变更。
- 归档后运行 `openspec validate --specs`，确认规格合并结果有效。
