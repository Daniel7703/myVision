# Tasks

## 1. 后端配置模型与开发配置

- [x] 1.1 在 `myVision/config/camera/review.py` 的 `FastTriageConfig` 中移除 `cooldown`、`retry_interval`、`total_budget` 及 `validate_total_budget`，新增 `interval`（整数，默认 5，范围 1 到 3600）并补齐标题与描述；同步更新 `myVision/test/test_fast_triage_config.py` 的默认值、边界、继承覆盖与旧字段移除测试，运行 `python3 -u -m unittest myVision.test.test_fast_triage_config` 验证通过。
- [x] 1.2 更新 `config/config.yml` 中 `webcam` 与 `subway` 的快速研判配置，移除旧字段并改为单个 `interval`，确认配置模型加载通过且不存在已删除字段引用。

## 2. 后端调度与单次尝试超时

- [x] 2.1 在 `myVision/data_processing/post/review_descriptions.py` 中统一使用 `fast_config.interval`：替换 `_maybe_start_fast_triage`、`_on_fast_triage_timer` 和 `_finish_fast_triage` 中的 `cooldown` 与 `max(retry_interval, cooldown)` 计算；同步更新 `myVision/test/test_fast_triage_processor.py` 覆盖默认 5 秒、跨 Review 启动间隔与同一 Review 重试间隔，运行 `python3 -u -m unittest myVision.test.test_fast_triage_processor` 验证通过。
- [x] 2.2 移除 `_run_fast_triage` 的 `total_budget` deadline 与返回后 deadline 判断，模型调用和等待统一使用 `fast_config.model_timeout`，保留固定 4 秒取帧等待、attempt token 和 in-flight 释放；清理 `myVision/data_processing/post/fast_triage.py` 中未使用的预算/超时常量；更新超时、迟到结果与单次尝试测试并运行 `python3 -u -m unittest myVision.test.test_fast_triage_processor` 验证通过。

## 3. 前端配置界面与本地化

- [x] 3.1 更新 `web/src/components/config-form/section-configs/review.ts`，从 `fieldOrder` 移除 `cooldown`、`retry_interval`、`total_budget` 并加入 `interval`，移除总预算校验并补充 `interval` 的 1 到 3600 秒整数校验；更新 `web/src/components/config-form/sectionExtras/CameraReviewClassification.tsx` 的帮助文案；运行 `cd web && npm exec tsc -- --noEmit && npm exec eslint -- src/components/config-form/section-configs/review.ts src/components/config-form/sectionExtras/CameraReviewClassification.tsx` 验证通过。
- [x] 3.2 更新设置页翻译中的快速研判字段与帮助文案，移除总预算相关文案并新增间隔说明；更新 Pydantic 字段标题/描述后运行 `python3 generate_config_translations.py` 重新生成 en/zh-CN 配置翻译产物；运行 `cd web && npm run lint` 验证 ESLint、E2E lint、i18n 语言与品牌检查通过。
- [x] 3.3 更新 `web/e2e/specs/settings/fast-triage-config.spec.ts` 的选择器、默认值、范围校验、保存值和帮助文案断言，覆盖 `interval` 默认 5、范围 1 到 3600、移除总预算字段及提示；运行 `cd web && npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/fast-triage-config.spec.ts --reporter=line` 验证通过。
- [x] 3.4 将快速研判 `interval`、`max_attempts`、`model_timeout` 从滑块改为数字输入框，显示并校验允许数值范围；更新 Pydantic 描述与中英文配置翻译，补充 E2E 输入框、范围说明和越界校验断言并运行配置 E2E 验证通过。

## 4. 文档与规格引用清理

- [x] 4.1 更新 `docs/docs/configuration/genai/review_summaries.md` 与 `docs/myVision-PRD.md`，将冷却和重试间隔说明统一为 `interval`（默认 5 秒），删除总预算配置、校验与示例，说明单次尝试由 4 秒取帧等待和 `model_timeout` 约束；检查文档中不再出现旧字段或冲突的 16 秒预算描述。
- [x] 4.2 在业务代码、开发配置、前端、E2E 与文档范围内搜索 `cooldown`、`retry_interval`、`total_budget` 残留引用（排除 `openspec/` 归档与历史内容及非快速研判的通用冷却语义），确认没有遗漏的快速研判旧字段引用。

## 5. 集成验证

- [x] 5.1 运行后端相关测试 `python3 -u -m unittest myVision.test.test_fast_triage_config myVision.test.test_fast_triage_processor`、前端 `cd web && npm exec tsc -- --noEmit && npm run lint && npm run e2e:build`、快速研判配置 E2E 以及 `openspec validate fast-triage-interval-cleanup --type change --strict --json` 和根目录 `git diff --check`，确认全部通过。

## Workflow follow-up

- 实现与验证完成后按项目 review 流程检查变更。
- 归档时使用 `openspec-archive-change` 同步 `genai-behavior-fast-triage` 与 `genai-config-ui` 主规格并归档该 change。
