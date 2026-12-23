# Design

## Context

本设计对应 `proposal.md` 中“复用现有 GenAI 提供方，在 Review 早期增加一条低帧数行为研判通道”的目标。现有完整摘要只在 Review 的 `end` 阶段启动，默认还要等待 30 到 40 秒 cutoff，再抽帧并调用模型。实测 descriptions 模型调用约 16.5 秒，完整链路通常需要 50 到 60 秒，无法用于及时提醒。

快速研判不是新的识别模型，也不是完整摘要的替代品。它复用同一个 descriptions provider，只读取 preview 帧，输出“可能发生，需要人工复核”的提示。现有完整摘要、Review severity、告警标签和通知渠道保持原语义。具体行为要求见 `specs/genai-behavior-fast-triage/spec.md`，配置界面要求见 `specs/genai-config-ui/spec.md`。

设计需要同时处理三个现有约束：

- Review 数据由 `myVision/review/maintainer.py` 在独立进程中维护，每次 `update` 都会用完整 `data` 覆盖数据库记录。快速结果如果只由另一个进程直接写库，会被下一次 update 抹掉。
- `myVision/data_processing/post/review_descriptions.py` 运行在 embeddings 进程，和 Review maintainer 不共享内存。两者之间必须通过现有 ZMQ 通道同步状态。
- 快速研判必须绕开完整摘要使用的录像抽帧和 `_frame_extraction_lock`，否则会重新引入 480p、最多 20 帧和串行 ffmpeg 的延迟。

## Goals / Non-Goals

**Goals:**

- 在 Review 的 `new` 或 `update` 阶段启动一次有界研判，不等待 Review 结束。
- 复用 descriptions 模型和 preview 帧，在 12 秒硬预算内返回成功或超时状态。
- 用独立数据结构保存三类行为、置信度、依据和 `needs_review`，不污染完整摘要的 `metadata`。
- 通过现有 Review 数据通道和通知通道展示、广播和可选通知，且不改变 severity。
- 在配置默认关闭的前提下，提供相机级开关、区域限制、冷却和通知选项。

**Non-Goals:**

- 不新增姿态识别、时序动作模型、外部推理服务或新依赖。
- 不承诺精确识别摔倒、打架或翻越围栏，只提供可能性和人工复核线索。
- 不改变 Review 的创建、结束、severity、对象标签或告警数量。
- 不让人脸、车牌、追踪目标或身份识别参与快速研判。
- 不改变完整摘要的触发时机、帧来源、帧数上限或输出字段。

## Decisions

### 1. 配置模型与处理器生命周期

在 `myVision/config/camera/review.py` 中新增嵌套的 `FastTriageConfig`，挂在 `GenAIReviewConfig.fast_triage` 下：

| 字段 | 默认值 | 约束 | 说明 |
| --- | --- | --- | --- |
| `enabled` | `false` | 布尔 | 相机级总开关 |
| `enabled_in_config` | `null` | 布尔或空 | 保留静态配置状态，支持运行时热启用 |
| `required_zones` | `[]` | 字符串或字符串列表 | 空列表表示不限制区域 |
| `cooldown` | `60` | 0 到 3600 的整数 | 同一相机两次快速研判的最小间隔 |
| `notify` | `false` | 布尔 | 仅对 alert 且需要复核的结果发送通知 |

`required_zones` 通过 validator 把单个字符串归一化为列表，并拒绝空字符串。配置字段使用 Pydantic `title`、`description` 生成配置翻译，不手写生成 JSON。

`myVision/embeddings/maintainer.py` 的 `_sync_genai_processors()` 必须把 `review.genai.fast_triage.enabled` 和 `enabled_in_config` 纳入处理器创建条件。这样即使完整摘要开关关闭，只要快速研判启用，`ReviewDescriptionProcessor` 仍然存在。处理器创建后保持不删除，和现有 GenAI 处理器策略一致。

选择嵌套对象而不是平铺字段，是为了让配置语义集中在 Review GenAI 下，避免与 `genai.enabled`、`alerts`、`detections` 混淆。选择独立开关而不是复用 `genai.enabled`，是因为用户可能只想启用早期提示，不想承担完整摘要的模型调用和成本。

### 2. Review 中的人物状态

`myVision/review/maintainer.py` 的 `PendingReviewSegment` 新增两个派生字段：

- `person_count`：当前活跃的 `person` 跟踪数量。
- `person_zones`：这些人物当前所在区域的去重、排序列表。

在 `update_frame()` 处理缩略图之前，从传入的 active objects 计算这两个字段。每个对象使用 `label == "person"` 过滤，区域取 `current_zones`。`get_data()` 把这两个字段加入 `data`，但保留现有 `detections` 和 `objects` 的结构不变，避免破坏前端和其他消费者。

`handle_classification_state_change()` 会以 `objects=[]` 和 `frame=None` 发布更新。此时 `update_frame()` 不会执行，上一帧的人物状态保持不变，避免分类状态更新把人物数量误清零。

选择在 Review 数据中保存派生状态，而不是让 post-processor 再读跟踪器或数据库。原因是 post-processor 在 embeddings 进程，无法访问 Review maintainer 的 active objects；把状态随 Review update 广播出去，能让触发判断保持无状态、低耦合。

### 3. 触发条件与等待窗口

快速研判在 `ReviewDescriptionProcessor.process_data()` 中、现有 `genai.enabled` 和 `new`/`update` early return 之前评估。触发条件为：

```text
person_count >= 1
and (
    required_zones 为空
    or person_zones 与 required_zones 相交
    or person_count >= 2
)
```

区域判断使用 `person_zones` 而不是 Review 的全部 `zones`，避免车辆等其他对象进入限制区域时误触发。两人条件只表示至少两个人物跟踪同时存在，是低成本近似，不引入距离、姿态或互动模型。

触发后启动后台协调线程，先等待 preview 帧：

- 最多等待 4 秒，每 250 毫秒扫描一次 `CACHE_DIR/preview_frames`。
- 只接受 `preview_<camera>-<timestamp>.webp` 且时间戳不早于 Review `start_time` 的帧。
- 帧数达到 4 张即可开始请求，最多取最近 6 张。
- 4 秒后仍不足 4 张，记录 `skipped`，原因 `insufficient_frames`，不回退 recordings。

将等待窗口设为 4 秒，是因为 preview 通常按 1 fps 写入，Review `new` 时可能只有 1 张帧。4 秒能覆盖至少 4 帧的常见情况，同时为模型留下约 8 秒预算。

### 4. 帧读取与模型请求

在 `review_descriptions.py` 中新增独立的 preview 帧读取 helper，不复用完整摘要的 `calculate_frame_count()`，也不调用 `get_recording_frames()`。helper 只做目录扫描、时间过滤、排序和最近 N 张选择，然后复用现有 `get_preview_frames_as_bytes()` 的 WebP 到 JPEG 转换逻辑。

快速研判使用独立 prompt 和独立响应模型，不扩展 `ReviewMetadata`：

```text
FastBehaviorFinding:
  detected: bool
  confidence: float, 0..1
  evidence: string, 1..160

FastTriageOutput:
  possible_fall: FastBehaviorFinding
  possible_fight: FastBehaviorFinding
  possible_climb: FastBehaviorFinding
  summary: string, 1..200
```

约束：

- `detected=true` 时 `confidence` 必须不低于 0.5，`evidence` 必须非空。
- `detected=false` 时 `confidence` 必须不高于 0.5。
- 三类行为都必须出现。
- 输出模型禁止额外字段，解析失败整体记为 `failed`，不展示部分结果。
- `needs_review` 由后端计算为任一 `detected` 为真，不信任模型自行返回的值。

Prompt 明确要求：只根据可见证据判断；不确定时设为未检出；不得写“已确认”或身份判断；每类行为给出简短证据；summary 必须表达“可能发生，需要人工复核”。帧按时间顺序附上时间戳说明，使用 preview 原始画面，不使用 annotated frames。

在 `myVision/genai/__init__.py` 新增 `generate_fast_behavior_triage()`。它构建 prompt、调用 `_send()`、用独立 Pydantic 模型解析 JSON。与完整摘要不同，快速通道不做 `model_construct` 软保留，任何 schema 或语义错误都返回失败。

`_send()` 增加可选 `timeout: float | None = None` 参数，默认 `None` 保持现有调用行为。快速通道传入当前剩余预算，并受外层总 deadline 约束。各 provider 在支持 per-request 网络超时时应用该值；不支持时仍由外层 future 和 generation token 保证用户可见的 12 秒上限，迟到结果丢弃。

### 5. 超时、并发与去重

`ReviewDescriptionProcessor` 内部维护以下状态，并用一把锁保护：

- `fast_triage_inflight: dict[camera, review_id]`
- `fast_triage_seen: set[review_id]`
- `fast_triage_last_start: dict[camera, monotonic_time]`
- `fast_triage_tokens: dict[review_id, token]`
- 一个最多 2 个 worker 的 `ThreadPoolExecutor`，用于跨相机的模型调用

决策和流程：

1. `process_data()` 命中触发条件后，先检查 `fast_triage_seen`、同一相机 in-flight 和 cooldown。任一不满足则直接忽略本次触发，不创建第二个请求。
2. 记录 `fast_triage_seen`、`fast_triage_last_start` 和 in-flight，生成 review token，启动协调线程。
3. 协调线程等待 preview 帧。帧不足时写入 `skipped`，清理 in-flight。
4. 帧足够时把模型调用提交到 executor，并用 `future.result(timeout=remaining)` 等待。
5. 成功则校验结果并写入 `success`。`TimeoutError` 或总 deadline 到达则写入 `timeout`，使 token 失效；迟到的 future 结果因 token 不匹配被丢弃。
6. 模型异常、空响应、非法 JSON 写入 `failed`，原因分别为 `model_error` 或 `invalid_response`。
7. 没有 descriptions 模型时写入 `unavailable`，不提交模型任务。
8. in-flight 在协调线程结束或模型 worker 完成后释放。超时后如果底层 provider 仍无法取消，in-flight 保持到 worker 真正结束，确保同一相机不会并发发起第二个请求。

总预算常量为 12 秒，帧等待最多 4 秒，模型超时取 `min(8.0, deadline - now)`。如果剩余时间不足以完成一次有意义的调用，直接写 `timeout`。冷却从协调线程启动时计算，默认 60 秒；失败或超时也占用冷却窗口，避免连续失败时反复调用模型。

选择“协调线程 + 小线程池 + token”而不是直接在 `process_data()` 中调用模型，是为了不阻塞 Review 维护循环；选择 token 而不是只依赖 future 超时，是为了保证迟到响应不能覆盖已写入的超时状态。

### 6. 结果数据与跨进程合并

快速结果写入 `ReviewSegment.data.fast_triage`，结构固定为：

```json
{
  "status": "success",
  "source": "preview",
  "generated_at": 1796367000.0,
  "elapsed_ms": 7200,
  "frames": 5,
  "needs_review": true,
  "behaviors": {
    "possible_fall": {
      "detected": false,
      "confidence": 0.1,
      "evidence": "No fall visible."
    },
    "possible_fight": {
      "detected": true,
      "confidence": 0.72,
      "evidence": "Two people make repeated fast contact."
    },
    "possible_climb": {
      "detected": false,
      "confidence": 0.05,
      "evidence": "No fence interaction visible."
    }
  },
  "summary": "Possible fight, needs human review.",
  "reason": null
}
```

非成功状态不包含部分 `behaviors`。`status` 只允许 `success`、`timeout`、`failed`、`unavailable`、`skipped`。`reason` 用于 `unavailable`、`skipped`、`failed` 和 `timeout` 的可读原因。`metadata` 保持完整摘要专用，不写入任何快速研判字段。

写入路径：

1. `ReviewDescriptionProcessor` 调用 `requestor.send_data(UPDATE_REVIEW_FAST_TRIAGE, {...})`。
2. `myVision/comms/dispatcher.py` 新增 `handle_update_review_fast_triage`。它读取当前 `ReviewSegment`，只在最新 `data` 上合并 `fast_triage`，然后保存并发布 `reviews` 消息，类型为 `fast_triage`。这样不会覆盖同一时间其他字段的更新。
3. 同时 `ReviewDescriptionProcessor` 通过 `ReviewDataPublisher("fast_triage")` 发布 `{review_id, fast_triage}`。
4. `myVision/review/maintainer.py` 新增 `ReviewDataSubscriber("fast_triage")`，在主循环中消费。若对应的 active segment 仍在内存中，写入 `segment.fast_triage` 并立即调用一次 `_publish_segment_update()`，让后续普通 update 携带该字段。
5. 如果 Review 已经结束，maintainer 不再持有 segment，dispatcher 的数据库合并结果就是最终结果；maintainer 的迟到 update 不会重新打开 Review。

选择“dispatcher 合并 + maintainer 订阅”的双通道，而不是只让 post-processor 写数据库，是因为 Review 数据是整块 upsert 的。只写数据库会在下一次 update 被覆盖；只让 maintainer 接收又无法处理 Review 结束后才返回的结果。双通道分别覆盖 active 和已结束两种情况，且合并时保留其他字段。

### 7. 通知

快速通知复用 `myVision/comms/webpush.py`，不新增通知服务。`send_alert()` 增加 `state == "fast_triage"` 分支：

- 只有 `camera_config.review.genai.fast_triage.notify` 为真。
- 只有 `payload["after"]["severity"] == "alert"`。
- 只有 `fast_triage.status == "success"` 且 `needs_review` 为真。
- 标题和正文使用“Possible ... detected”和“Review the footage”一类表达，不写“confirmed”。
- 链接固定为 `/review?id=<review_id>`。
- 复用现有相机通知开关、全局和相机冷却、watchlist 跳过逻辑。
- 用进程内 `fast_triage_notified: set[review_id]` 保证同一 Review 最多通知一次。结果本身每个 Review 最多一个最终状态，重复广播不会再次通知。

`ended` 判定增加 `fast_triage`，让通知的 direct URL 和 TTL 行为与完整摘要结束通知一致。快速通知不会进入 `metadata` 分支，不会读取 `potential_threat_level`，也不会创建新的 Review 或告警。

### 8. 前端展示

`web/src/types/review.ts` 增加：

```ts
type FastTriageStatus =
  | "success"
  | "timeout"
  | "failed"
  | "unavailable"
  | "skipped";

interface FastBehaviorFinding {
  detected: boolean;
  confidence: number;
  evidence: string;
}

interface FastTriageResult {
  status: FastTriageStatus;
  source: "preview";
  generated_at: number;
  elapsed_ms: number;
  frames: number;
  needs_review: boolean;
  behaviors?: {
    possible_fall: FastBehaviorFinding;
    possible_fight: FastBehaviorFinding;
    possible_climb: FastBehaviorFinding;
  };
  summary?: string;
  reason?: string | null;
}
```

`ReviewData` 增加可选 `fast_triage?: FastTriageResult`。`ReviewSegmentResponse.data` 已是通用 JSON，API schema 不需要改。

新增独立组件 `FastTriageChip` 和详情对话框，不复用 `GenAISummaryChip`。在 `ReviewCard.tsx` 和 `timeline/DetailStream.tsx` 中，当 `review.data.fast_triage` 存在时渲染。展示内容：

- 成功且有可疑行为：显示状态和三类行为的标签、置信度、依据，并明确写“可能发生，需要人工复核”。
- 成功且无行为：显示“未发现可疑行为”，不写成“确认安全”。
- 超时、失败、不可用、跳过：显示对应状态和简短原因，不显示空白或伪装成成功。
- 快速结果不进入 `PreviewThumbnailPlayer` 的 `potential_threat_level` 判断，不改变现有 Needs review 或 Security concern chip 的语义。

所有新增文案放入 `views/review` 或相邻现有命名空间，使用 `useTranslation`，不硬编码。时间线只负责入口，完整状态和依据放在详情对话框中，避免卡片过载。

### 9. 配置界面

`web/src/components/config-form/section-configs/review.ts`：

- `fieldOrder` 在 `genai` 和 `genai.enabled` 之后加入 `genai.fast_triage` 及其子字段。
- `uiSchema.genai.fast_triage.required_zones` 设为隐藏，由相机级自定义组件管理。
- 新增 `genai.fast_triage.enabled` 的 `fieldMessages`：当开关打开但 `fullConfig.genai` 中没有 `descriptions` 角色时，显示警告，但不阻止保存。
- `fieldDocs` 指向新的快速研判文档锚点。
- `hiddenFields` 加入 `genai.fast_triage.enabled_in_config`。

扩展现有 `CameraReviewClassification.tsx`，在相机级增加“快速研判区域”分组：

- 只有 `genai.fast_triage.enabled` 为真时显示。
- 复用 `cameraConfig.zones` 生成多选项，复用现有 zone label 和未保存状态样式。
- 增加一个“限制到区域”开关。关闭时清空 `genai.fast_triage.required_zones`，帮助文案说明空列表表示任何区域都可触发。
- 所有新增标题、说明、空状态和帮助文案使用 `views/settings` 命名空间。

配置字段的 `title`、`description` 通过 Pydantic 模型提供。新增或修改后必须运行 `python3 generate_config_translations.py` 生成英文配置翻译，不能手改生成的 JSON。`cooldown` 的 0 到 3600 和整数校验由 Pydantic 与表单共同保证；`required_zones` 的非空字符串校验由 validator 和自定义组件保证。

### 10. 完整摘要与快速通道的关系

快速通道不修改 `_describe_finished_review()`、`start_analysis()`、`run_analysis()` 或完整摘要的帧选择逻辑。`process_data()` 的顺序调整为：

1. 非 Review 数据直接返回。
2. 在 any early return 之前，调用 `_maybe_start_fast_triage()`。
3. 继续现有 `description_client`、`genai.enabled`、`new`/`update`、severity 过滤和 `_describe_finished_review()` 逻辑。

即使 `description_client` 为空，快速通道仍可写入 `unavailable`；即使 `genai.enabled` 为假，快速通道仍可独立运行。Review 结束时完整摘要仍按原路径执行，快速结果只作为 `data` 中的独立字段存在。

## Risks / Trade-offs

- **180p、1 fps 的 preview 帧可能漏掉快速动作**：快速通道只做早期提示，不承诺精确识别；文案明确“可能发生，需要人工复核”；默认关闭，用户自行开启。
- **模型可能把蹲下、弯腰或两人靠近误判为摔倒或打架**：prompt 要求保守判断和可见证据；输出 `needs_review` 而不是告警；不改变 severity；配置默认关闭。
- **两人条件不包含距离，两个远处的人也会触发**：这是有意选择的低成本近似；在文档和配置帮助中说明，后续可增加距离或区域条件而不改变当前数据结构。
- **模型响应可能超过 12 秒**：硬 deadline 写 `timeout`，迟到结果丢弃；帧等待和模型预算可独立调参，不改变接口或存储结构。
- **provider 不支持取消底层请求**：外层 future 和 token 保证用户可见结果不迟到；in-flight 保持到 worker 结束，避免同一相机并发请求；short timeout 只作为优化。
- **Review 数据整块覆盖导致快速结果丢失**：dispatcher 在最新数据上合并，maintainer 订阅并重发；active 和已结束 Review 都有覆盖路径；测试必须覆盖连续 update 和完整摘要并发写入。
- **快速结果在 Review 结束后到达**：允许合并到数据库，但不重新打开 Review、不改变结束时间、不重复通知。
- **通知疲劳**：`notify` 默认关闭，只对 alert 和 `needs_review` 发送，每个 Review 最多一次，并复用现有冷却。
- **配置启用但没有 descriptions 模型**：记录 `unavailable`，配置界面显示警告但允许保存；不静默调用模型。
- **额外模型调用和费用**：默认关闭，同一相机冷却 60 秒，最多一个 in-flight；快速通道只有 4 到 6 张低分辨率帧和短输出。

## Migration Plan

- 这是增量功能，不需要数据库迁移。`ReviewSegment.data` 是 JSON，旧记录没有 `fast_triage` 时前端和 API 保持兼容。
- 新配置默认关闭。升级后现有 Review、完整摘要、通知和 severity 行为不变。
- 部署时按相机开启 `review.genai.fast_triage.enabled`，并确认存在 `descriptions` 角色的 provider。建议先在单个相机观察状态分布、超时率、通知量和模型成本。
- 回滚时关闭相机开关即可停止新请求；已经写入的 `fast_triage` 数据仍可被读取，前端可继续展示或忽略。删除功能代码不会影响完整摘要。
- 若模型时延长期超过预算，优先调整帧等待和模型超时常量，或降低 preview 帧数；这些调整不改变配置 schema 和 Review 数据格式。

## Open Questions

无。快速研判的触发、帧源、超时、存储、通知和界面边界已在 specs 和本设计中确定；模型常量可在实现后根据实测调整，但不改变架构或任务拆分。
