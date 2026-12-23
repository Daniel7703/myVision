## Why

Frigate 的完整 GenAI 描述链路仍是无界的：对象描述和 review 描述会为每个事件新建线程，队列中保存最多 10 张 500px、JPEG quality 100 的缩略图，并在 early request 时复制整份列表。GenAI 调用默认超时为 120 秒，失败后没有熔断，慢请求会持续占用线程和内存。此前已观测到内存快速上涨，最终触发 OOM 或服务被强制终止。

同时，`face_recognition.enabled` 和 `lpr.enabled` 会从全局配置下传到每个摄像头，即使摄像头没有显式启用。这与 `config.yml` 中“全局打开不会自动生效”的注释相反，也导致每个摄像头都加载 ArcFace/LPR 模型并做不必要的人脸、车牌推理。该问题不是本次 OOM 的主因，但会放大启动时间、GPU 编译和常驻内存开销。

本变更把完整描述链路改为有界执行，并为 GenAI 请求增加明确的超时和失败隔离；同时修正脸识别/车牌识别的启用语义，使摄像头必须显式选择启用。

## What Changes

### 有界描述执行

- 对象描述和 review 描述改为固定大小的工作线程池和显式队列，不再为每个 event/review 新建线程。默认 2 至 4 个 worker，具体数量可配置但必须有上限。
- 队列有硬上限。队列满时按事件合并同一对象的待处理任务，或丢弃最旧的待处理任务；不得无限堆积，也不得因 early request 复制大量缩略图。
- 同一 event/review 已有待处理或进行中的描述任务时，新请求合并到该任务，避免重复调用模型。
- 描述 worker 在服务停止时停止接收新任务，取消或有限等待未完成任务，并在超时后退出，避免阻塞进程关闭。

### 缩小入队数据

- 缩略图在入队前完成缩放和 JPEG 压缩，队列中只保留压缩后的字节和必要元数据，不保留原始 YUV 帧或大图。
- 降低描述用缩略图的高度和 JPEG quality，并提供保守上限；early request 只引用已有快照，不复制完整缩略图历史。
- 每个 event/review 送交模型的帧数保持有界，避免为“更多上下文”无限增加图片数量和请求体积。

### GenAI 超时与熔断

- 对象描述请求设置明确的短超时，默认 10 至 15 秒，`max_retries` 限制为 0 或 1，不再继承 120 秒默认值。
- 为对象描述增加按客户端/提供方计数的连续失败熔断：连续失败达到阈值后，在冷却期内直接跳过对象描述并记录原因；冷却结束后允许一次半开探测，成功则恢复。
- 熔断只影响对象描述，不阻塞 review 摘要和 fast triage；review 描述仍使用自己的超时和失败处理。
- 超时、重试、熔断阈值和冷却时间可通过现有 GenAI 配置或内部常量调整，并记录在文档中。

### 快速研判关闭边界

- fast triage 的模型调用仍使用 2 个 worker，但把标准 `ThreadPoolExecutor` 替换为可放弃等待的 daemon worker 池；正常调度、取帧、超时、重试、冷却和输出不变。
- 关闭时取消排队任务、释放 in-flight，并在固定等待时间后退出；provider 忽略超时也不能无限阻塞进程。

### 修正脸识别/车牌识别启用语义

- 全局 `face_recognition.enabled` 和 `lpr.enabled` 只作为总开关，不再自动写入摄像头的 `enabled`。
- 摄像头级 `enabled` 保持默认 `false`，必须显式设置 `true` 才会加载 ArcFace/LPR 并产生结果。
- 摄像头显式启用时，仍要求对应全局总开关为 `true`；否则配置校验失败并给出明确错误。
- 非 `enabled` 的调参字段（如 `min_area`、`expire_time`、`enhancement`、`format`）继续按现有规则继承。
- 更新配置说明、配置覆盖文档和生成的配置文案，明确“全局启用不等于每个摄像头启用”。

## Capabilities

### New Capabilities

- `genai-description-resource-bounds`: 完整对象/review 描述链路的有界队列、worker 池、缩略图压缩、任务合并/丢弃、超时、重试、对象描述熔断和关闭行为。
- `camera-enrichment-activation`: 全局脸识别/车牌识别总开关与摄像头显式启用的关系，禁止 `enabled` 自动下传，保留调参字段继承和配置校验。

### Modified Capabilities

- `genai-behavior-fast-triage`: 增加快速研判 worker 的关闭边界，正常调度、超时、重试、冷却和输出行为保持不变。

## Impact

- 后端：`myVision/data_processing/post/object_descriptions.py`、`myVision/data_processing/post/review_descriptions.py`、`myVision/data_processing/post/task_executor.py`、`myVision/data_processing/post/api.py`、`myVision/genai/__init__.py`、`myVision/genai/plugins/openai.py`、`myVision/genai/manager.py`、`myVision/config/config.py`、`myVision/embeddings/maintainer.py`。
- 配置：`face_recognition`/`lpr` 的全局 `enabled` 不再自动启用摄像头。依赖自动继承的部署需要在对应摄像头下显式添加 `enabled: true`。这是一项有意的行为变更，需要在发布说明和文档中标注。
- 文档：`docs/docs/configuration/config_overrides.md`、脸识别/车牌识别相关文档、GenAI 配置说明和生成的配置翻译。
- 测试：新增/更新对象与 review 描述的队列、合并、丢弃、缩略图大小、超时、熔断、关闭测试；新增 fast triage daemon 执行器测试；更新全局脸/LPR 启用传播测试和配置校验测试。
- 运行时：描述请求可能被合并或丢弃，内存和并发上限更可预测；fast triage、检测、录制和 review 主流程不受影响。
- 无数据库迁移，无前端页面结构变更。配置界面只需反映更新后的字段描述和摄像头启用提示。
