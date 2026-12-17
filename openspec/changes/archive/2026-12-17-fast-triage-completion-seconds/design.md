# Design

## Context

快速行为研判结果弹窗由 `web/src/components/overlay/chip/FastTriageChip.tsx` 中的 `FastTriageDialog` 渲染。结果包含有效 `generated_at` 时，弹窗通过 `formatUnixTimestampToDateTime` 生成完成时间，当前传入 `date_style: "medium"`、`time_style: "short"`；`short` 时间样式只包含时和分。日期工具已支持 `dateStyle`/`timeStyle`、`timeZone`、`hour12` 与 `locale`，其中 `medium` 时间样式包含秒，并在浏览器不支持 `dateStyle`/`timeStyle` 的回退路径中也包含秒。

## Goals / Non-Goals

**Goals:**

- 快速行为研判弹窗的完成时间显示时、分、秒，同时沿用现有界面语言、配置或浏览器时区与 12/24 小时格式。
- 保持缺少或无效 `generated_at` 时隐藏完成时间的行为不变。
- 用现有 Playwright 快速研判规格覆盖秒级展示。

**Non-Goals:**

- 不修改日期工具 `formatUnixTimestampToDateTime` 的通用格式行为。
- 不调整完整 GenAI 摘要弹窗或其他页面的完成时间格式。
- 不改变后端 `generated_at` 的生成方式或含义。

## Decisions

- 将 `FastTriageDialog` 格式化完成时间时的 `time_style` 从 `"short"` 改为 `"medium"`，保留 `date_style: "medium"`、`time_format`、`config?.ui.timezone` 与 `locale` 参数。这样直接复用既有的 `Intl.DateTimeFormat` 本地化、时区与 12/24 小时处理及回退逻辑，仅提升时间精度。
  - 备选方案：为完成时间增加自定义 `date_format`。该方案需要自行拼装本地化日期顺序和 12/24 小时标记，容易偏离当前语言与浏览器格式，且绕过现有 `dateStyle`/`timeStyle` 逻辑，不采用。
- E2E 断言从“存在非空完成时间”升级为验证完成时间包含秒，同时保留完成时间标签断言；继续覆盖成功和失败状态场景，并补充缺失或非有限 `generated_at` 时隐藏完成时间的回归断言。

## Risks / Trade-offs

- 不同语言和时区下日期时间字符串格式不同，固定字符串断言容易脆弱。改用针对标签值的本地化格式断言（至少匹配时、分、秒结构），并固定覆盖一种 12/24 小时与中文/时区场景，避免依赖特定环境时区。
- `time_style: "medium"` 可能使部分语言下时间字符串略长，桌面和移动端布局需由现有响应式弹窗容器承接；E2E 继续在桌面与移动项目运行，确认不遮挡内容。
