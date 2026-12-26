# Tasks

## 1. 确定性 E2E 配置快照

- [x] 1.1 在 `web/e2e/fixtures/mock-data/generate-mock-data.py` 的配置输入中固定全局 `ffmpeg.hwaccel_args` 为 `preset-vaapi`，重新生成 `web/e2e/fixtures/mock-data/config-snapshot.json`，并用脚本验证全局、摄像头与导出的 `hwaccel_args` 均为 `preset-vaapi`
- [x] 1.2 运行 `npx playwright test --config e2e/playwright.config.ts specs/settings/hwaccel-args.spec.ts` 验证硬件加速相关 E2E 在桌面端与移动端通过

## 2. GenAI 配置表单与下拉交互

- [x] 2.1 在 `web/src/lib/config-schema/transformer.ts` 中让 `applySchemaDefaults` 对 `additionalProperties` 字典条目补齐默认值，并在 `web/src/components/config-form/sections/BaseSection.tsx` 中按当前数据结构生成对照默认值，验证 `npx tsc --noEmit` 与 `specs/settings/genai.spec.ts` 双项目通过
- [x] 2.2 在 `web/src/components/config-form/sections/BaseSection.tsx` 中仅在存在待保存修改时自动填充 `review.genai.activity_context_prompt`，并在 `web/e2e/specs/settings/object-caption-polish.spec.ts` 的活动上下文语言用例中显式填写提示词，验证 `specs/settings/review-genai-config.spec.ts` 与 `specs/settings/object-caption-polish.spec.ts` 通过
- [x] 2.3 在 `web/e2e/specs/settings/review-genai-config.spec.ts` 的 `openGenaiSection` 中等待展开卡片的动画完成，验证该文件在桌面端与移动端全部通过

## 3. E2E 预期与会话状态同步

- [x] 3.1 更新 `local-camera-wizard.spec.ts`、`browser-camera-publisher.spec.ts` 与 `zones.spec.ts` 中过期的来源类型、状态标签、错误文案与区域负载期望，验证三个文件双项目通过
- [x] 3.2 更新 `genai.spec.ts` 的本地化提供方选项名称，并在 `fast-triage-video-title.spec.ts` 中改为选中目标 Review，验证两个文件双项目通过
- [x] 3.3 在 `target-selection.spec.ts` 的页面初始化脚本中写入初始 Review 会话历史状态，并在导航前注册候选与快照请求等待器，验证该文件全部通过
- [x] 3.4 消除 `fast-triage-config.spec.ts` 与 `object-caption-polish.spec.ts` 的偶发失败并重复运行验证稳定通过

## 4. 集成验证与通知渠道收口

- [x] 4.1 运行 `npx tsc --noEmit`、`npm run lint`、`node --experimental-strip-types --test e2e/unit/*.test.ts` 与 `npm run e2e:build`，确认全部通过
- [x] 4.2 在无重试模式下运行全量 `npm run e2e`，确认桌面端与移动端无失败、无超时且无偶发失败
- [x] 4.3 全量 E2E 通过后勾选 `openspec/changes/notifications-channels-consolidation/tasks.md` 中的 9.2，并运行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec instructions apply --change notifications-channels-consolidation --json` 验证进度为 23/23，然后停止且不开始后续重命名变更
