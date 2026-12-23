# Proposal

## Why

当前内置快速研判提示词约 3483 字符、562 词，包含重复的示例、排除项和 12 条通用规则。每次研判都要把整段提示词发送给模型，增加了输入开销和首字延迟；同时提示词没有明确把输出字段与 Review UI 的展示位置绑定，模型容易生成重复的标题与摘要、过长的标题，或在前端并不直接展示的 `behaviors` 上花费过多输出。

快速研判面向实时告警，需要在有限的时间预算内尽快给出“是否值得人工复核”的结论。现有提示词更像完整的通用审查规范，而不是面向当前 UI 的紧凑决策指令，因此需要在不改变输出 schema、触发条件和运行链路的前提下，重新组织内置提示词，让它围绕 UI 可见字段和核心判断输出更短、更直接的结果。

此外，当前 `risk_level` 使用“正常 / 需要复核 / 安全关注”的通用标签，无法表达“可疑行为/现象”和“严重行为/现象”的区分，也没有要求提示词列举的严重行为固定为最高等级，容易让模型把打斗、摔倒、逃票等严重发现降级。需要把风险等级定义与 UI 展示、提示词示例统一起来。现有成功结果保存逻辑还会丢弃模型返回的 `score` 和 `risk_level`，导致真实结果只能回退为“需要复核”，无法展示新的 Level2；本次需要一并修复该持久化缺口。

## What Changes

- 重写内置快速研判提示词，将模板从约 3.5 KB 压缩到 2000 字符以内，删除重复示例和可由输出 schema 表达的规则，只保留识别范围、排除项、字段语义和 JSON 约束。
- 按 Review UI 的实际展示顺序定义字段：`title` 用作核查卡片和告警视频标题，`summary` 用作研判弹窗描述，`score` 表示整体紧急程度，`risk_level` 对应“无风险 / 可疑行为或现象 / 严重行为或现象”三个等级；提示词列举的严重行为或现象一旦识别，`risk_level` 必须为 2。
- 明确 `risk_level` 三档语义：0 无风险，仅用于 `behaviors` 为空；1 可疑行为或现象，用于未列入严重清单、但有可见证据且需要复核的较低严重度危险行为或现象；2 严重行为或现象，覆盖提示词列举的翻越、逃票、打斗、摔倒、人群骚乱、着火/烟雾/爆炸、追赶/投掷/破坏或进入限制区域等。
- 明确 `title` 必须自包含、可直接展示，不重复 `summary`；`summary` 只补充标题未覆盖的关键信息，避免标题与描述同义重复。
- 保留 `behaviors` 作为“是否需要人工复核”的内部判定信号和证据摘要，要求合并同类项、按重要性排序，通常 1-3 条，确有多个独立危险行为时最多 8 条；每条只保留简短可见证据。
- 保留六个模板变量及其含义：`$camera`、`$review_start`、`$zones`、`$people_tracked`、`$frame_times`、`$preferred_language`。
- 更新提示词编辑器中的自定义提示词替换说明，让用户知道 UI 只展示标题、描述、评分和风险等级，并要求自定义提示词继续保留危险行为识别、正常活动排除、直接标题和可见证据等约束。
- 更新后端提示词测试、前端配置 E2E 和相关文档，验证模板长度、变量完整性、字段语义和 UI 展示一致性。
- 同步更新快速研判弹窗的风险等级文案为“无风险 / 可疑行为或现象 / 严重行为或现象”，使用快速研判专属 i18n 键，不改变完整摘要弹窗的“正常 / 需要复核 / 安全隐患”文案。
- 修复快速研判成功结果持久化：在既有 `fast_triage` JSON 中写入模型返回并校验通过的 `score` 和 `risk_level`，使真实结果能够展示 Level1/Level2，不新增数据库列或 API 字段。
- **不改变**：`FastTriageOutput` 的字段集合与数值校验（`risk_level` 仍为 0-2，空 `behaviors` 必须为 0）、快速研判触发条件、4-6 帧采样、超时与预算、思考关闭、无重试、通知行为、数据库列、API 结构、只读内置提示词接口，以及自定义提示词“非空即完全替换内置提示词”的语义。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `genai-behavior-fast-triage`: 修改内置快速研判提示词的内容、结构和长度约束，明确输出字段与 Review UI 展示位置的对应关系，更新 `risk_level` 三档语义与快速研判弹窗的风险等级文案，收紧标题、摘要和 `behaviors` 的提示词级生成规则，并修复成功结果中 `score`/`risk_level` 的持久化。
- `genai-config-ui`: 修改提示词编辑器中的自定义提示词替换说明，使其反映 UI 实际展示字段和精简后的内置提示词约束。

## Impact

- 后端：`myVision/genai/prompts.py` 中的 `FAST_TRIAGE_PROMPT_TEMPLATE`，以及 `myVision/data_processing/post/review_descriptions.py` 中成功结果对 `score`/`risk_level` 的透传和存储；不修改 `FastTriageOutput`、GenAI 客户端或 API 路由。
- 前端：`FastTriagePromptWidget` 的替换说明、`FastTriageChip` 的风险等级文案及相关 i18n/e2e；内置提示词仍从只读接口读取，不在前端复制模板。
- 测试：`myVision/test/test_genai_prompts.py`、内置提示词接口测试、`myVision/test/test_fast_triage_models.py`、`myVision/test/test_fast_triage_processor.py`、`myVision/test/test_fast_triage_storage.py`、`web/e2e/specs/settings/fast-triage-config.spec.ts`、`web/e2e/specs/fast-triage.spec.ts` 及相关文案断言。
- 文档：快速研判配置说明中关于内置提示词、风险等级、输出字段和 UI 展示的描述。
- 兼容性：输出 schema、数据库列和 API 不变；成功结果在既有 `fast_triage` JSON 中补充 `score`/`risk_level` 字段，旧结果缺少这些字段时继续使用现有回退逻辑；已存储的 `risk_level` 数值保持不变，仅展示文案按新语义渲染；使用自定义提示词的摄像头继续使用自定义内容，只有恢复为内置提示词后才会获得本次优化。
- 风险：提示词属于模型行为输入，缩短后需要通过现有测试和代表性场景验证，确保不遗漏危险行为、不把正常活动误报为需要复核；同时需要验证 Level1 与 Level2 的边界，确保提示词列举的行为不会降级为 1。性能收益来自输入和输出精简，不承诺固定的端到端时延数值。
