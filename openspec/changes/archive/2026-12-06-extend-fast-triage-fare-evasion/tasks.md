# Tasks

## 1. 后端输出契约与提示词

- [x] 1.1 在 `myVision/genai/types.py` 的 `FastTriageOutput` 新增必填字段 `possible_fare_evasion: FastBehaviorFinding`，更新模型 docstring，并保证严格 Schema 自动包含该字段；运行 `python3 -u -m unittest myVision.test.test_fast_triage_models`，确认四类字段缺失任一都会校验失败。
- [x] 1.2 在 `myVision/genai/prompts.py` 的 `FAST_TRIAGE_BEHAVIORS` 新增 `possible_fare_evasion` 定义，在 `build_fast_behavior_triage_prompt` 的行为列表中加入该行，并写明与 `possible_climb` 的边界以及没有收费设施时必须未检测；运行 `python3 -u -m unittest myVision.test.test_genai_prompts`，确认提示词包含逃票定义且 Schema 属性集合为四类行为加 `summary`。
- [x] 1.3 更新 `myVision/test/test_fast_triage_models.py`、`test_fast_triage_client.py`、`test_fast_triage_processor.py`、`test_fast_triage_storage.py` 的合法响应和测试桩，加入 `possible_fare_evasion`，把“三类”断言改为四类；运行这四个测试文件，确认全部通过。
- [x] 1.4 更新 `myVision/config/camera/review.py` 中快速研判字段的描述，使其包含逃票行为；运行 `python3 -u -m unittest myVision.test.test_fast_triage_config`，确认配置字段和默认值未受影响。

## 2. 通知

- [x] 2.1 在 `myVision/comms/webpush.py` 的 `behavior_names` 增加 `"possible_fare_evasion": "fare evasion"`；更新 `myVision/test/test_fast_triage_webpush.py` 的行为夹具，新增 fare evasion 单独出现和与其他行为组合的标题断言；运行该测试文件，确认通知标题、去重和触发条件全部通过。

## 3. 前端展示与本地化

- [x] 3.1 在 `web/src/types/review.ts` 的 `FastTriageBehaviors` 增加可选字段 `possible_fare_evasion?: FastBehaviorFinding`，在 `web/src/components/overlay/chip/FastTriageChip.tsx` 的行为列表增加 `Possible fare evasion` 行；更新 `web/public/locales/en/views/review.json` 和 `zh-CN/views/review.json` 的 `behavior.fareEvasion`；运行 `cd web && npm run i18n:extract`，确认键已提取且无未翻译硬编码。
- [x] 3.2 更新 `web/e2e/specs/fast-triage.spec.ts` 的 mock 行为数据，加入 `possible_fare_evasion`，新增一个 fare evasion 成功且需要复核的场景，并同步调整 Review 数量和 alert 计数断言；构建后运行 `npx playwright test --config e2e/playwright.config.ts e2e/specs/fast-triage.spec.ts`，确认桌面和移动端通过。
- [x] 3.3 更新 `web/public/locales/en/views/settings.json` 与 `zh-CN/views/settings.json` 中快速研判的配置说明，使其包含逃票行为；运行 `python3 generate_config_translations.py` 更新 `web/public/locales/en/config/{global,cameras}.json`，并手动同步 `zh-CN/config/{global,cameras}.json` 的描述；运行 `git diff --check`，确认没有格式问题。

## 4. 文档

- [x] 4.1 更新 `docs/docs/configuration/review.md` 和 `docs/docs/configuration/genai/review_summaries.md`，把行为说明从三类扩展为四类，并在结果字段列表中加入 `possible_fare_evasion`；用 `grep -n "possible_fare_evasion" docs/docs/configuration` 确认两处文档均已覆盖。
- [x] 4.2 在 `docs/docs/configuration/genai/review_summaries.md` 补充逃票行为的边界说明：尾随、宽闸机、无障碍闸机、冒用票卡和未验证通过属于该行为，攀爬翻越仍属于 `possible_climb`；确认文档描述与规格中的场景一致。

## 5. 集成验证

- [x] 5.1 运行 `python3 -u -m unittest myVision.test.test_fast_triage_models myVision.test.test_fast_triage_client myVision.test.test_fast_triage_processor myVision.test.test_fast_triage_storage myVision.test.test_fast_triage_webpush myVision.test.test_genai_prompts myVision.test.test_fast_triage_config`，确认快速研判相关后端测试全部通过。
- [x] 5.2 运行 `ruff format --check myVision/`、`ruff check myVision/` 和 `python3 -u -m mypy --config-file myVision/mypy.ini myVision`，确认 Python 格式、lint 和类型检查通过。
- [x] 5.3 在 `web/` 运行 `npm run lint`、`npm run build` 和 `npm run i18n:extract:ci`，确认前端构建、lint 和文案同步全部通过。
- [x] 5.4 运行 `npx --offline --yes --package=@fission-ai/openspec@2.2.0 -- openspec validate extend-fast-triage-fare-evasion --strict`，确认变更规格校验通过。
- [x] 5.5 重启 `frigate-dev.service`，用 `subway-run1` 的固定测试视频触发一次 Review，检查 `ReviewSegment.data.fast_triage.behaviors.possible_fare_evasion.detected` 为真且 `needs_review` 为真；如果模型未命中，记录实际摘要和证据并调整提示词措辞后重试。

## Workflow follow-up

- 代码审查和验证通过后，按项目要求归档该变更；归档前确认主规格已同步。
- 归档后运行 `openspec validate --specs`，确认主 specs 无回归。
