# Design

## Context

本变更针对全量 Playwright 基线暴露的既有失败与偶发失败。失败分布在三类位置：由宿主机环境决定的 E2E 配置快照、GenAI 配置表单与下拉选项的真实交互缺陷，以及滞后于当前 UI 文案、负载结构与 Review 会话状态机制的测试预期。通知渠道变更的 9.2 收口依赖全量 E2E 可信通过，因此先以独立变更修复基线，再更新通知渠道任务状态。范围与要求见 `proposal.md` 与 spec delta。

## Goals / Non-Goals

**Goals:**

- 让 E2E 配置快照在任意宿主机上重新生成都得到相同的关键字段值。
- 修正 GenAI 与 Review 配置表单的误报未保存状态，不改变保存契约。
- 让配置下拉交互在桌面端和移动端的既有 E2E 流程中稳定可测。
- 让过期或依赖旧会话行为的 E2E 用例对齐当前产品契约。
- 在不开启重试的情况下通过全量 E2E，并完成通知渠道变更 9.2 收口。

**Non-Goals:**

- 不修改后端配置模型、API、数据库结构或运行时配置 `config/config.yml`。
- 不更改 GenAI 提供方、活动场景或 Review 会话的产品语义。
- 不重构通用配置表单或 Radix Select 组件。
- 不开始或修改 `rename-frigate-package-to-myvision` 变更。

## Decisions

### 1. 在 mock 数据生成器输入端固定硬件加速值

问题来自生成器实例化真实 `FrigateConfig` 时，未显式设置的全局 `ffmpeg.hwaccel_args` 走 `auto` 并调用 `auto_detect_hwaccel()`，导致无 GPU 主机生成空字符串，而其他主机生成 `preset-vaapi`。选择在生成器输入配置中显式写入全局 `ffmpeg.hwaccel_args: "preset-vaapi"`，让配置验证把相同预设传播到摄像头和导出配置，再重新生成 `config-snapshot.json`。相比在测试读取时覆盖快照，这样生成文件本身保持确定性且仍由后端模型校验。

### 2. 让 schema 默认值覆盖字典型配置条目

`applySchemaDefaults` 原本只遍历 `properties`，不进入 `additionalProperties` 指向的字典值结构；而 RJSF 初始化表单时会为 `genai` 下每个提供方条目补齐 `transcription_protocol` 等默认值。初始 `onChange` 因此把默认值误判为用户修改。选择扩展 `applySchemaDefaults`，对 `additionalProperties` 对象结构也按现有条目递归补默认值，并让 `BaseSection` 用当前数据结构生成对照默认值。该做法保持保存时的覆盖值计算逻辑不变，仅让比较基准与 RJSF 初始状态一致。

### 3. 只有用户产生待保存修改后才自动填充活动提示词

Review 分区在活动场景目录到达时，会把空白的 `activity_context_prompt` 自动填为场景提示词。加载已保存配置时也会触发，导致合法配置立刻变为未保存状态。选择把自动填充限制在已经存在待保存修改（`pendingData`）之后，用户通过选择活动场景或编辑字段触发填充的场景保持原有行为，而单纯加载配置保持洁净。采用空提示词仍合法的语义，不修改配置模型默认值。

### 4. 下拉交互通过等待配置卡展开动画稳定，而非移除 Select 动画

失败根因是 E2E 在 GenAI 折叠卡展开的 0.2 秒高度动画期间就打开并点击 Radix 下拉，卡片高度变化把触发器与浮层移出视口，Playwright 因元素不稳定或位于视口外超时。选择在 Review GenAI E2E 辅助函数中等待展开容器内动画完成，保持产品下拉动画与布局行为不变。相比修改通用 `SelectContent` 样式，该方案范围可控且不改变用户可见样式。

### 5. 测试同步当前契约，保留真实用户路径

对过期文案、区域锚点字段、GenAI 本地化名称与本地相机向导选项，更新 E2E 预期到当前 locale 与产品输出。目标选择用例通过页面初始化脚本写入初始 Review 历史状态中的 `recording.selectTarget`，由现有 `getInitialReviewSession(location.search, location.state)` 读取；候选请求等待器注册在页面导航之前，避免丢失请求。快速研判标题用例改为打开目标 Review 本身，以验证当前选中 Review 优先的行为。活动上下文润色语言用例在点击润色前显式填写提示词，不再依赖加载时自动填充。

## Risks / Trade-offs

- [扩展 schema 默认值推导可能影响其他字典分区] → 只对带对象结构的 `additionalProperties` 值递归，现有 `buildOverrides` 仍会忽略与默认值相等的字段；运行全量前端单元测试与后端基准确认无回归。
- [等待卡片动画依赖 CSS 动画实现] → 等待函数直接等待 `getAnimations()` 完成，若动画被移除则立即通过；review-genai-config 双项目回归验证。
- [识别不到宿主机硬件加速导致生成器验证失败] → 生成器仍会调用后端预设校验；固定值为 `preset-vaapi` 时本地生成需要提供可用的预设解析环境，生成后的快照不依赖硬件。文档说明需在标准开发容器或不含 GPU 的环境运行。合法配置在其他环境需兼容无 `vainfo` 主机，如生成失败需提供容器化生成方式。
- [宿主机高负载影响全量 E2E 时长] → 基线保持无重试，按 spec 逐个验证后运行全量；若出现真实不稳定则补充同步点，不开启重试掩盖。

## Migration Plan

1. 修改 mock 数据生成器并重新生成配置快照。
2. 修改 GenAI 配置表单比较基准与活动提示词自动填充条件。
3. 更新 E2E 辅助函数与测试预期。
4. 运行类型检查、lint、前端单元测试、构建与相关 E2E，再运行全量 E2E。
5. 全量通过后勾选通知渠道变更任务 9.2，不归档、不提交。

## Open Questions

无。
