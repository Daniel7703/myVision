# Design

## Context

参见 `proposal.md` 的动机说明。当前快速研判由 `FastTriageConfig` 暴露 `cooldown`、`retry_interval` 与 `total_budget` 三个配置项：启动新 Review 时使用 `cooldown`，同一 Review 重试和 Review 切换时使用 `max(retry_interval, cooldown)`；模型调用剩余时间由 `total_budget` 与 `model_timeout` 共同限制。多个时间参数相互覆盖，导致配置语义与行为不一致。项目尚未用于生产，因此可以直接移除旧字段，不需要兼容层。

## Goals / Non-Goals

**Goals:**

- 用单一 `interval` 表达同一相机两次快速研判启动之间的最小间隔，统一跨 Review 与同一 Review 重试的调度。
- 将默认间隔收敛为 5 秒，保持 `max_attempts` 与 `model_timeout` 仍有明确边界。
- 移除 `total_budget` 及其前端/后端校验，改为固定的 4 秒取帧等待上限加可配置 `model_timeout`。
- 同步配置界面、翻译产物、开发配置、文档、规格、单元测试和 E2E。

**Non-Goals:**

- 不改变快速研判的触发条件、帧数量范围、输出语义、通知、指标或 worker 数量。
- 不改变完整 Review 摘要、模型 provider 能力或 OpenAI SDK 重试策略。
- 不提供 `cooldown`、`retry_interval`、`total_budget` 旧配置字段的兼容转换或弃用警告。

## Decisions

### D1：合并为相机级 `interval`

- `FastTriageConfig` 删除 `cooldown`、`retry_interval` 和 `total_budget`，新增 `interval`：整数，默认 5，范围 `1..3600`。
- 调度逻辑中所有基于相机上次启动时间的等待统一使用 `interval`：
  - `_maybe_start_fast_triage`：距离 `_fast_triage_last_start[camera]` 不足 `interval` 时，延迟 `max(0, interval - elapsed)` 后再评估。
  - `_on_fast_triage_timer` 与 `_finish_fast_triage`：同样使用 `interval` 计算下一次评估时间，不再使用 `max(retry_interval, cooldown)`。
- 同一相机仍只允许一个在途请求。若存在其他 Review 的在途请求，保留现有轮询等待机制，待 worker 释放后再按 `interval` 判断是否可以启动。
- 选择相机级最小启动间隔而非仅“同一 Review 重试间隔”，因为这样同时覆盖跨 Review 连续触发和同一 Review 多次重试，用户只需理解一个参数。

### D2：移除 `total_budget`，按阶段约束单次尝试

- 删除 `total_budget` 字段、`validate_total_budget` 校验以及前端的 `total_budget > model_timeout` 错误提示。
- 单次尝试仍是有界的：取帧循环最多等待固定 `FAST_TRIAGE_FRAME_WAIT`（4 秒），模型调用与 `future.result` 等待均使用 `fast_config.model_timeout`（默认 10 秒，范围 `1..60`），不再计算 deadline 或返回后额外判断 `deadline_exceeded`。
- 保留 attempt token、in-flight 释放和迟到结果丢弃机制，确保超时或旧尝试结果不会覆盖当前状态。
- 清理 `fast_triage.py` 中不再使用的预算/模型超时常量，保留实际使用的取帧等待、轮询、帧数和帧上限常量。

### D3：配置界面与翻译产物由模型驱动

- 配置表单移除 `cooldown`、`retry_interval`、`total_budget` 字段、`total_budget` 自定义校验以及 `budgetHelp`/`budgetError` 文案；新增按模型生成的 `interval` 字段并更新帮助文本。
- 快速研判的 `interval`、`max_attempts` 和 `model_timeout` 通过 `ui:widget: "number"` 渲染为数字输入框，不再使用默认的滑块控件；每个字段的描述 MUST 包含允许范围，输入框同步设置 `min`/`max` 约束。
- 英文配置翻译产物由 `generate_config_translations.py` 根据 Pydantic 字段标题和描述重新生成；中文配置翻译文件手工同步对应标签与范围描述。
- 前端自定义校验覆盖 `interval`（1 到 3600 秒）、`max_attempts`（1 到 20）和 `model_timeout`（1 到 60 秒）的整数范围校验，并提供对应国际化错误提示。

### D4：更新开发配置而不做兼容层

- `config/config.yml` 中已配置的 `cooldown`、`retry_interval`、`total_budget` 直接替换为单个 `interval` 或删除，确保本地开发配置与代码模型一致。
- 文档、PRD 和配置界面 E2E 同步使用新字段、新默认值和取值范围。

## Risks / Trade-offs

- [旧配置仍包含已删除字段导致启动校验失败或被忽略] → 同步更新 `config/config.yml`、文档示例和所有测试；在任务中显式检查配置加载与示例 YAML。
- [调度逻辑存在多个等待计算点，遗漏一处会恢复为旧语义] → 统一替换 `_maybe_start_fast_triage`、`_on_fast_triage_timer`、`_finish_fast_triage` 三处，并用单元测试覆盖跨 Review 启动间隔与同一 Review 重试间隔。
- [默认重试间隔从 60 秒降到 5 秒增加模型调用频率] → 同一相机单飞、`max_attempts` 和 `needs_review=true` 停止条件仍限制调用次数；2 个后台 worker 与现有超时机制继续约束资源占用。
- [移除总预算后单次尝试最大时长由固定阶段上限决定] → 默认最大约为 4 秒取帧加 10 秒模型超时；通过文档和 UI 帮助明确两个阶段超时，避免用户误解。
- [翻译生成产物与 E2E 选择器不同步] → 修改模型后重新运行配置翻译生成脚本，并更新设置页 E2E 断言字段标签、默认值和校验行为。

## Migration Plan

1. 更新后端配置模型、快照/配置示例和相关单元测试。
2. 更新快速研判调度与单次尝试超时逻辑及单元测试。
3. 更新前端配置表单、帮助文案与翻译生成产物。
4. 同步更新 `config/config.yml`、文档、PRD、E2E 和规格。
5. 本地运行后端分相关测试、前端 lint/typecheck/build 与配置界面 E2E；验证使用旧字段的配置不再被代码引用。
6. 回滚时回退该变更即可恢复旧字段和旧调度语义，无持久化数据迁移。
