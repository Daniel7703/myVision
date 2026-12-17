# Tasks

## 1. 快速研判弹窗完成时间精度

- [x] 1.1 更新 `web/src/components/overlay/chip/FastTriageChip.tsx` 中完成时间格式化参数，使有效 `generated_at` 使用包含秒的时间样式并保留现有语言、时区与 12/24 小时格式；运行 `cd web && npm exec tsc -- --noEmit && npm exec eslint -- src/components/overlay/chip/FastTriageChip.tsx` 验证通过。

## 2. 回归测试

- [x] 2.1 更新 `web/e2e/specs/fast-triage.spec.ts`，断言成功和失败结果的完成时间标签值包含时、分、秒，并补充中文界面/指定时区与 12/24 小时格式下秒级展示以及缺失或非有限 `generated_at` 隐藏完成时间的场景；运行 `cd web && npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/fast-triage.spec.ts --reporter=line` 验证通过。

## 3. 集成验证

- [x] 3.1 运行 `cd web && npm exec tsc -- --noEmit && npm run lint`、`openspec validate fast-triage-completion-seconds --type change --strict --json` 与根目录 `git diff --check`，确认全部通过且未改变后端及其他弹窗行为。

## Workflow follow-up

- 完成实现并验证后，按项目要求归档并同步 `genai-behavior-fast-triage` 主规格。
