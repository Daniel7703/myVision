# Proposal

## Why

现有原生目标检测只识别人物、车辆等对象，不会判断摔倒、打架或翻越围栏等行为。GenAI Review 摘要又要等 Review 结束后才生成，默认还要经过约 40 秒的告警 cutoff，再抽帧并调用模型。实测模型调用本身约 16.5 秒，用户通常要 50 到 60 秒后才能看到描述，无法用于及时提醒。

复用现有 GenAI 提供方和 preview 帧，在事件早期增加一条有界、低帧数的行为研判通道，可以在 8 到 12 秒内给出“可能发生，需人工复核”的提示，同时保留现有完整摘要作为事后复盘。

## What Changes

- 新增相机级可选的快速行为研判通道，默认关闭，避免未启用该功能的部署增加模型调用和费用。
- 在人物出现、两人近距离或进入配置的围栏/限制区域时提前触发，不等待 Review 的 30/40 秒 cutoff。
- 每次只读取最近 4 到 6 张 preview 帧（约 180p、通常 1fps），使用精简 prompt 和严格短 JSON，复用现有 descriptions 模型。
- 目标是在触发后 8 到 12 秒内返回结果，并设置明确的超时上限；超时或失败不得阻塞现有 Review 和完整摘要。
- 输出只包含 `possible_fall`、`possible_fight`、`possible_climb` 三类行为，附置信度、简短依据和 `needs_review` 标记。所有文案必须表达“可能发生，需人工复核”，不得写成已确认事件。
- 快速结果写入 Review 元数据，展示在 Review 时间线、详情和可选通知中，只作为复核提示；不改变 Review severity，不新增告警标签，也不单独创建告警。
- 按相机、行为和对象设置冷却与去重，同一相机同一时刻最多一个在途快速研判请求，避免重复调用模型。
- 保留现有完整摘要路径：Review 结束后仍按 recordings、annotated_frames 和最多 20 帧生成完整描述，快速结果不替代完整摘要。
- 增加对应的配置项、配置界面字段和文案，并更新接口文档、用户文档与测试。

## Capabilities

### New Capabilities

- `genai-behavior-fast-triage`: 规定早期行为研判的触发条件、时延上限、输出语义、复核标记、去重、失败隔离，以及与完整 Review 摘要的关系。

### Modified Capabilities

- `genai-config-ui`: 增加快速行为研判的配置字段、默认值、校验规则和界面文案要求。

## Impact

- 后端配置：`myVision/config/camera/review.py` 新增快速研判配置。
- 后端处理：`myVision/data_processing/post/review_descriptions.py` 增加早期触发和独立结果写入；`myVision/genai/prompts.py` 增加精简行为研判 prompt 与 JSON schema。
- Review 生命周期与元数据：`myVision/review/maintainer.py`、Review API 响应和通知路径需要携带快速研判结果及状态。
- Preview 帧读取：复用 `CACHE_DIR/preview_frames` 和现有 preview 帧读取逻辑，不新增常驻服务。
- 前端：Review 时间线/详情、通知展示和 GenAI 配置界面需要新增字段、状态和 i18n 文案。
- 文档与测试：更新 GenAI Review 文档和配置文档，补充触发、超时、去重、失败隔离、不改变 severity 和端到端展示的测试。
- 不新增模型、外部服务或依赖，继续使用现有 OpenAI 兼容 GenAI 提供方。
