# Proposal

## Why

本项目的 GenAI 能力（聊天 agent、工具调用、快速行为分析、描述生成）目前只有单元级测试，缺少对模型行为的可重复基准。模型、提示词、工具集合或结构化输出 schema 一旦调整，行为退化（工具调用失败、JSON 不合规、提示注入绕过、隐私泄露、告警路由错误）无法被自动发现。参考 DeepCamera 的 HomeSec-Bench 思路，把 AI 行为当作可回归的工程产物。

## What Changes

- 新增一套离线可重复的 GenAI 行为基准，按套件组织用例，覆盖工具使用、结构化输出合规、安全分类、提示注入抵抗、隐私合规、告警路由、多轮推理、错误恢复、场景理解等维度。
- 基准以统一的进度事件输出运行过程（ready / suite_start / test_result / suite_end / complete），人类可读输出与机器可读结果分离，并生成可跨模型对比的报告。
- 支持只跑 LLM 套件、只跑视觉套件或全量三种模式；视觉类夹具 MUST 使用生成的合成素材，MUST NOT 使用真实家庭影像。
- 基准通过现有 `genai` provider 配置选择模型（OpenAI 兼容 base_url，含本地模型），MUST NOT 在基准产物或日志中写入 API Key。
- 结果判定以同一模型的前后相对回归为主，不设跨模型的绝对及格线。
- 失败用例 MUST 能定位到套件、用例与耗时，并可单独复跑某个套件。
- 不新增对外业务 API，不改变现有聊天与快速行为分析的运行时行为。

## Capabilities

### New Capabilities
- `genai-behavior-benchmark`: 定义 GenAI 与视觉模型行为基准的套件组织、运行与报告契约，包括用例维度、进度与结果输出、模型选择、合成夹具与相对回归判定。

### Modified Capabilities
- `regression-test-coverage`: 在分层验证基线中纳入行为基准这一层，要求其夹具确定、不依赖私有配置或在线服务，并可由文档化命令重复执行。

## Impact

- 受影响代码：新增基准运行器与套件定义，复用现有 `myVision/genai` provider 客户端；`scripts/run-regression-tests.sh` 增加一个分组。
- 受影响配置：复用 `genai` provider 的 base_url / model / api_key，不新增必填配置项。
- 依赖：报告生成可能引入轻量前端资源；不引入新的常驻服务。
- 风险：模型输出不稳定会造成误报，需要以相对回归与重试策略控制；自评分数不得作为对外承诺。
