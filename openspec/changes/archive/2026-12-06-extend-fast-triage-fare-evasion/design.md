# Design

## Context

快速研判的模型输出由 `FastTriageOutput` 这个 Pydantic 模型定义，并通过 `model_json_schema()` 生成严格 JSON Schema。提示词中的行为列表来自 `FAST_TRIAGE_BEHAVIORS`，结果写入 `ReviewSegment.data.fast_triage`，前端和 webpush 再按固定字段名读取。当前实现和测试都假设只有三类行为，因此新增行为需要同时修改模型、提示词、通知映射、前端展示和测试。

数据库中的历史 `fast_triage` 结果是普通 JSON，没有迁移机制，可能只包含三类行为字段。

## Goals / Non-Goals

**Goals:**

- 在不改变触发条件、时间预算和 Review severity 的前提下，让快速研判识别尾随过闸、贴身通过宽闸机、冒用票卡和未验证通过等逃票行为。
- 让新增行为贯穿模型输出、严格 Schema、Review 展示、通知和历史数据展示。
- 保持现有三类行为的语义不变。

**Non-Goals:**

- 不新增相机配置项或按相机开关单个行为。
- 不引入新的 GenAI 请求、模型角色或录像抽帧路径。
- 不修改触发条件、冷却、重试、时间预算和 `needs_review` 的计算方式。
- 不尝试从票务系统或闸机设备读取真实支付状态。

## Decisions

### 在现有 `FastTriageOutput` 中新增必填字段

在 `myVision/genai/types.py` 的 `FastTriageOutput` 中新增必填字段 `possible_fare_evasion: FastBehaviorFinding`，并更新模型 docstring。严格 Schema 会由 Pydantic 自动包含该字段，因此模型必须返回四类行为，缺少该字段的响应会被判定为无效。

备选方案是把它做成可选字段。拒绝的原因是快速研判的输出契约应当稳定，可选字段会让模型在不确定时省略该行为，前端也无法区分“没有发生”和“模型没有评估”。历史结果兼容由前端单独处理，不靠放宽模型的输出契约。

### 行为定义覆盖非攀爬式逃票

在 `FAST_TRIAGE_BEHAVIORS` 中新增：

- `possible_fare_evasion`: 未支付或未验证票卡而通过闸机、护栏或收费区域，包括尾随他人过闸、贴身通过宽闸机或无障碍闸机、冒用他人票卡，以及未刷卡或未投币直接通过。

提示词要求模型只在画面存在闸机、收费区域或票卡验证设施时评估该行为；场景没有收费设施时必须返回未检测。提示词同时说明与 `possible_climb` 的边界：攀爬翻越仍记入 `possible_climb`，只有可见证据表明攀爬是为了逃避付费时，才同时标记 `possible_fare_evasion`。

备选方案是新增更窄的 `possible_tailgating`。拒绝的原因是它只覆盖尾随，无法覆盖宽闸机、无障碍闸机、冒用票卡和直接未验证通过；`possible_fare_evasion` 能用一个稳定类别覆盖这些变体。

### 前端把新字段设为可选以兼容历史结果

`web/src/types/review.ts` 中 `FastTriageBehaviors` 新增 `possible_fare_evasion?: FastBehaviorFinding`，并在 `FastTriageChip.tsx` 的行为列表中新增一行。新结果始终包含该字段；旧结果缺少该字段时，该行按“未检测”展示，不抛出错误，也不推断行为已经发生。

备选方案是强制所有历史结果都有四类字段。拒绝的原因是数据库没有回填机制，强制类型只会让旧数据在运行时出现未定义访问。

### 通知映射按现有模式扩展

`myVision/comms/webpush.py` 的 `behavior_names` 增加 `"possible_fare_evasion": "fare evasion"`。现有逻辑已经支持一至多个行为的标题拼接，因此不需要改变通知的触发条件、去重或冷却。

### 使用现有测试层次覆盖四类行为

- 模型测试验证四类字段必填、缺少任意一类都会失败。
- 提示词测试验证 Schema 的属性集合为四类行为加 `summary`，并验证提示词包含逃票定义。
- 客户端测试和处理器测试的合法响应、测试桩改为四类。
- 存储测试验证新结果原样合并。
- webpush 测试验证 fare evasion 单独出现和与其他行为组合时的标题。
- E2E 测试的 mock 数据加入第四类行为，并验证前端展示。
- 文档更新行为列表和说明。

## Risks / Trade-offs

- [模型把正常过闸误判为逃票] → 提示词要求必须看到未支付或未验证的可见证据；没有收费设施时必须返回未检测；测试覆盖正常场景。
- [模型在攀爬场景重复标记两类行为] → 提示词明确 `possible_climb` 与 `possible_fare_evasion` 的边界，只有可见的逃避付费目的才同时标记。
- [四类输出增加模型响应长度和解析失败概率] → 保持每类字段不变，严格 Schema 和现有重试/失败隔离机制继续生效。
- [旧的三类历史结果在新前端缺少字段] → 前端类型设为可选，展示层按未检测处理，并增加 E2E 覆盖。

## Migration Plan

1. 先更新后端模型、提示词和通知映射，再更新前端类型和展示，避免新旧字段不一致。
2. 不修改数据库结构；历史三类结果保持原样，新结果写入四类字段。
3. 回滚时移除新字段和映射即可。已存储的四类结果包含额外字段，旧前端会忽略，不影响读取。

## Open Questions

无。
