# Proposal

## Why

通知渠道变更完成后运行全量 Playwright E2E 基线时出现了 83 个既有失败，另有 2 个偶发失败。在 HEAD 基线上可以稳定复现其中绝大多数失败，说明它们已存在一段时间，只是没有被全量基线暴露：一部分用例仍断言旧版界面文案、旧版区域负载或旧的 Review 会话行为，一部分配置快照结果受运行机器 GPU 自动探测结果影响，另有 GenAI 配置表单和下拉选择的真实交互缺陷。这些问题掩盖真实回归，也阻塞通知渠道变更任务 9.2 的收口。需要单独立项修复，让全量 E2E 重新成为可信的放行基线。

## What Changes

- 将 E2E 配置快照生成中的 `ffmpeg.hwaccel_args` 固定为确定性预设值，不再依赖运行生成脚本的机器是否有可用硬件加速；同步更新生成的 mock 数据。
- 修复 GenAI 配置分区加载已保存提供方条目时错误显示未保存状态的问题，并保持已保存但当前提供方无法确认的角色不被清除。
- 修复 Review GenAI 配置卡展开动画期间打开下拉选项时，选项仍处于布局移动状态而导致桌面端与移动端无法稳定点击的问题，保证长选项列表和延迟到达的活动场景目录都能正常选择。
- 更新过期的 E2E 预期以匹配当前产品契约：本地相机向导的来源类型与状态标签、GenAI 提供方本地化名称、浏览器相机发布的错误文案、区域编辑负载中的锚点字段。
- 调整 Review 相关 E2E 用例，使其通过当前会话状态机制进入目标选择和快速研判标题场景，不再依赖已移除的浏览器历史状态路径和时间窗口回退行为。
- 排查并消除 `fast-triage-config` 与 `object-caption-polish` 的偶发失败，保证全量 E2E 在无重试模式下稳定通过。
- 全量 Playwright E2E 通过后收口 `notifications-channels-consolidation` 的 9.2 任务。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `regression-test-coverage`: 增加 E2E 基线与确定性配置夹具要求，明确生成的配置快照不得依赖宿主机硬件探测结果，既有 E2E 用例需跟随当前会话状态和本地化契约并可在无重试模式下稳定通过。
- `genai-config-ui`: 增加已保存 GenAI 提供方条目加载后表单保持未修改的要求，确保可选字段由 schema 补齐默认值时不会误报未保存状态。

## Impact

- 测试夹具与生成器：`web/e2e/fixtures/mock-data/generate-mock-data.py`、`web/e2e/fixtures/mock-data/config-snapshot.json`。
- 前端配置表单与测试辅助：`web/src/components/config-form/sections/BaseSection.tsx`、`web/src/lib/config-schema/transformer.ts` 及相关 E2E 用例。
- 配置与界面文案：`web/public/locales/en/views/settings.json` 对应的当前文案与选项名称作为测试预期基准。
- E2E 用例：`web/e2e/specs/settings/{local-camera-wizard,browser-camera-publisher,zones,genai,review-genai-config,hwaccel-args,fast-triage-config,object-caption-polish}.spec.ts`、`web/e2e/specs/{fast-triage-video-title,target-selection}.spec.ts`。
- 不修改运行时配置 `config/config.yml`，不更改后端 API 或数据库结构。
