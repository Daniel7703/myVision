# Design

## Context

当前实现把对象描述和 Review 描述都放在按事件创建的 `threading.Thread` 中执行。对象描述为每个事件保留最多 10 张 500px、JPEG quality 100 的缩略图，early request 和 finalize 都会复制整份列表；Review 描述也会在多个入口按需创建线程。GenAI 客户端默认超时为 120 秒，对象描述没有覆盖超时和重试次数，也没有连续失败后的熔断。事件密集或上游 SSL read 卡住时，线程、图片和网络请求会同时累积。

配置侧还有两个相互关联的问题。`allowed_fields_map` 会把全局 `face_recognition.enabled` 和 `lpr.enabled` 合并进每个摄像头，导致摄像头在没有显式配置时也变成启用状态；同时 `EmbeddingMaintainer` 只要看到全局开关为真，就会在启动时构造 ArcFace、PaddleOCR 等模型。即使修掉配置继承，模型仍会在没有摄像头 opt-in 时加载。

本设计要解决的是资源边界和模型加载时机。变更动机见 `proposal.md`，行为要求见 `specs/genai-description-resource-bounds/spec.md`、`specs/camera-enrichment-activation/spec.md` 和 `specs/genai-behavior-fast-triage/spec.md`。Fast triage 已有独立的 2 worker 执行器、固定超时和重试策略；本次保留其正常行为，只替换内部执行器以消除非 daemon worker 阻塞进程退出的边界。

## Goals / Non-Goals

**Goals:**

- 用固定大小、可关闭的执行器替代对象描述和完整 Review 描述的按事件线程。
- 给待处理任务一个硬上限，并在同一对象或同一 Review 的任务之间做合并。
- 让进入待处理队列的图片在入队前就达到尺寸和 JPEG 质量上限。
- 让对象描述使用明确的短超时、有限重试和连续失败熔断。
- 在维护进程退出时干净地停止描述 worker 和 fast triage worker，不无限等待网络请求。
- 让全局 face/LPR 开关只作为总开关，摄像头必须显式 opt-in；没有摄像头 opt-in 时不加载对应模型。
- 保持运行时启用摄像头的能力，不要求为了第一次启用而重启 Frigate。

**Non-Goals:**

- 不改变 fast triage 的正常调度、帧数、超时、重试和输出契约；只补充进程退出时的清理、竞态保护，并替换其内部执行器以避免非 daemon worker 阻塞退出。
- 不新增用户可调的 worker 数、队列长度或超时配置项；这些值由模块常量在启动时固定，避免扩大配置面。
- 不在所有摄像头都关闭后动态卸载已经加载的模型；停止推理即可，释放模型内存需要重启。
- 不改变 GenAI provider 的重试实现细节，也不承诺所有 provider 都严格支持 `max_retries`。
- 不改变对象描述最多 10 张图片的既有产品行为。
- 不做数据库迁移，不改变前端页面结构。
- 不把待处理任务持久化到磁盘，进程退出时允许丢弃未开始的任务。

## Decisions

### 1. 使用自定义有界执行器，而不是直接使用 ThreadPoolExecutor

新增 `myVision/data_processing/post/task_executor.py`，实现 `BoundedDescriptionExecutor`。它使用 `threading.Condition` 和 `OrderedDict` 管理待处理任务，启动固定数量的 daemon worker。`submit(key, job)` 的行为：

- 同一个 key 已有待处理任务时，用新任务替换旧任务，保留最新结果。
- 同一个 key 正在执行时，允许保留一个待处理任务；执行结束后再运行一次。
- 待处理数量达到上限时，丢弃最旧的待处理 key，并记录丢弃原因和当前深度。
- 关闭后拒绝新任务，清空待处理任务，等待正在执行的任务，最多等待固定时间后返回。

没有直接使用 `ThreadPoolExecutor`，因为它的内部工作队列没有硬上限，无法满足队列满时丢弃或合并的要求。也没有使用 `queue.Queue` 加 key 的方案，因为丢弃最旧 key 后队列中会留下需要跳过的陈旧条目，容量统计会失真。`Condition` 加有序字典可以在持锁状态下精确完成合并、丢弃和容量判断。

执行器提供 `stats()`，返回提交数、合并数、丢弃数、完成数、失败数、超时数、待处理数、执行中数和是否已关闭。计数器用于日志和测试，不作为新的 API。

替代方案是让每个处理器自己创建线程并在入口处加锁。这个方案无法限制总线程数，也无法在队列满时做全局取舍，因此不采用。

### 2. 对象描述和 Review 描述使用两个独立执行器

- 对象描述：`max_workers=2`，待处理上限 32。
- 完整 Review 描述：`max_workers=1`，待处理上限 8。

总描述 worker 数为 3，落在规格要求的 2 到 4 之间。Fast triage 的 2 个 worker 独立存在，不计入这 3 个。它不使用标准 `ThreadPoolExecutor`，见 2.1。

分开的原因有两个。对象事件可能短时间大量出现，如果和 Review 共用队列，会把完整 Review 描述长期挤在后面；对象描述的熔断也不应该影响 Review 描述。Review 只保留 1 个 worker，是因为单个 Review 可能同时持有几十张图片并执行录像抽帧，限制并发比提高吞吐更重要。

替代方案是共用一个 3 worker 池。它更简单，但无法保证对象洪峰不阻塞 Review，也无法让对象熔断只影响对象描述，因此不采用。

### 2.1 快速研判使用独立 daemon 执行器

标准 `ThreadPoolExecutor` 的 worker 是非 daemon 线程，解释器退出时 `concurrent.futures.thread._python_exit` 会 join 它们。如果 provider 不响应 socket 超时，fast triage 会阻塞进程退出。为消除这个边界，在 `myVision/data_processing/post/task_executor.py` 增加 `DaemonTaskExecutor`：

- 固定 2 个 daemon worker，FIFO 队列，`submit()` 返回 `concurrent.futures.Future`。
- 不做 key 合并或丢弃。fast triage 已有每相机单飞，待处理数量上界为摄像头数，不需要第二套取舍策略。
- `shutdown(wait=True, timeout=5)` 停止接收新任务，取消排队中的 Future，向 worker 发送结束信号，并在固定时间内 join。
- 关闭后提交返回已取消或失败的 Future；`_run_fast_triage` 捕获 `CancelledError` 和 `RuntimeError`，释放 in-flight 后返回。
- 正常路径继续用 `future.result(timeout=remaining)` 等待，既有模型超时和总预算语义不变。

没有通过子类化 `ThreadPoolExecutor` 修改 daemon 标志，因为那依赖私有方法 `_adjust_thread_count` 和 `_threads_queues`，跨 Python 版本不稳定。

### 3. 按 key 合并，并让快照只持有不可变图片引用

对象描述以 `event_id` 为 key，Review 描述以 `review_id` 为 key。以下入口都改为提交任务，而不是创建线程：

- 对象 early request。
- 对象 finalize。
- 对象描述重新生成。
- Review 完成后的描述。
- Review 描述重新生成和手动分析。

对象缩略图在内存中改为 `list[bytes]`，只保存已经编码好的 JPEG，不再保存包含帧数据、bbox 和其他字段的完整字典。入队时的快照是 `tuple`，元素是不可变的 `bytes` 引用。这样不会为每张图复制字节，也不会让队列持有 YUV 帧或解码后的 numpy 数组。

待处理任务最多保留 10 张对象图片。32 个对象任务乘以 10 张 256px 图片，按压缩后的大小估算仍在可控范围内。Review 任务本身不把图片放进队列，只保存 Review id 和少量元数据；图片在 worker 内按既有上限提取和压缩。

替代方案是继续保存完整 `data` 字典并在入队时复制。这样会保留不需要的帧信息，并且复制成本高，不采用。

### 4. 入队前完成图片压缩

新增统一常量：

- `DESCRIPTION_MAX_IMAGE_HEIGHT = 320`
- `DESCRIPTION_JPEG_QUALITY = 85`
- 对象实时帧使用 `OBJECT_DESCRIPTION_IMAGE_HEIGHT = 256`
- 对象实时帧使用 `OBJECT_DESCRIPTION_JPEG_QUALITY = 80`

`myVision/util/image.py` 的 `create_thumbnail` 增加可选 `quality` 参数，默认值保持 100，避免影响其他潜在调用方。对象描述调用时传 `height=256, quality=80`。

新增一个用于任意 JPEG 字节的压缩函数，按比例缩放到高度不超过 320，再以 quality 85 重新编码。它用于：

- 对象 finalize 时从事件缩略图得到的图片。
- 对象描述重新生成时从事件缩略图或快照得到的图片。
- 任何进入对象队列但还没有经过实时帧编码的图片。

Review 预览帧当前已经缩到约 180px，但编码质量仍是 100，改为不超过 85。录像抽帧当前高度为 480，改为 320；`calculate_frame_count` 的估算高度也同步改为 320，避免 token 估算和实际图片不一致。

替代方案是保留 500px/quality 100，只在队列层做限制。这样单张图片的内存和请求体仍然偏大，不能解决用户看到的累积问题，不采用。

### 5. 对象描述使用短超时和零重试

在 `myVision/genai/__init__.py` 增加：

- `OBJECT_DESCRIPTION_TIMEOUT = 15`
- `OBJECT_DESCRIPTION_MAX_RETRIES = 0`

`GenAIClient.generate_object_description` 调用 `_send` 时显式传入这两个值，不再继承客户端默认的 120 秒。Review 描述和 fast triage 保持各自现有参数。

OpenAI provider 会同时使用 timeout 和 `max_retries`。Gemini 使用 timeout，但内部固定为一次尝试；llama.cpp 和 Ollama 使用 timeout，`max_retries` 实际不生效。设计接受这个差异，因为目标是给对象描述一个明确上限，而不是统一所有 provider 的重试实现。

替代方案是直接修改 `GenAIClient` 的全局默认超时。这样会缩短 Review 描述的允许时间，可能让本来能完成的长请求失败，不采用。

### 6. 对象描述在处理器内熔断

熔断状态放在 `ObjectDescriptionProcessor`，由锁保护。连续 3 次模型失败后进入 open 状态，持续 120 秒。open 期间：

- 新对象任务在提交前直接跳过，并记录跳过数量。
- 已经排队但尚未开始的任务在 worker 中再次检查，发现 open 就跳过。

冷却结束后只允许一个 half-open 探测。探测成功则关闭熔断并清零连续失败数；探测失败则重新 open 120 秒。

失败的定义是模型返回空描述或抛出异常。描述生成成功但后续 embedding 更新失败，不计入熔断失败，因为模型请求本身是成功的。`_genai_embed_description` 返回布尔值，供熔断器判断。`description_client` 不存在时不算失败，直接跳过。

熔断只作用于对象描述。Review 描述使用独立执行器，不受对象熔断影响。替代方案是把熔断放在共享 GenAI 客户端中，这样会同时跳过 Review 描述，不符合隔离目标，不采用。

### 7. 生命周期和关闭

`PostProcessorApi` 增加带默认空实现的 `shutdown()`，不强制现有处理器实现。`EmbeddingMaintainer.run()` 退出时先对 `self.post_processors` 逐个调用 `shutdown()`，再停止 requestor 和其他订阅器。

- `ObjectDescriptionProcessor.shutdown()` 关闭对象执行器。
- `ReviewDescriptionProcessor.shutdown()` 只用于最终退出：在 `_fast_triage_lock` 内设置 `_fast_triage_shutdown = True`，取消 `_fast_triage_scheduled` 中的所有定时器并清空，然后释放锁；随后调用 fast triage 执行器的 `shutdown(wait=True, timeout=5)`，最后关闭完整 Review 执行器。释放锁后再关闭执行器，避免 Future 取消回调重入 `_fast_triage_lock`。
- `_schedule_fast_triage_locked`、`_start_fast_triage_attempt_locked` 和 `_on_fast_triage_timer` 都检查 `_fast_triage_shutdown`；`_run_fast_triage` 在提交模型请求前检查该标志，并捕获执行器已关闭的 `RuntimeError` 或已取消 Future 的 `CancelledError`，释放 in-flight 状态后返回。正常运行时该标志为 false，fast triage 的 worker 数量、调度、重试和冷却逻辑不变。
- 其他后处理器使用默认空实现。

`BoundedDescriptionExecutor.shutdown()` 的行为是：停止接收新任务，清空待处理任务并计入丢弃，唤醒所有 worker，等待正在执行的任务最多约 5 秒。worker 是 daemon 线程，即使网络请求超过等待时间也不会阻止进程退出。

`DaemonTaskExecutor` 使用同样的 daemon worker 原则，但保留 FIFO 和 Future 语义。关闭时先取消尚未开始的 Future，再限时 join；正在执行的 fast triage 调用即使不响应超时，也不会阻止进程退出。

替代方案是让 worker 非 daemon 并无限 join。上游卡住时进程无法退出，不采用。

### 8. 资源状态通过结构化日志暴露

执行器的 `stats()` 返回快照。以下事件写日志：

- 队列达到容量的 75% 时，输出 warning，包含 pending、active、容量和丢弃计数。
- 发生合并或丢弃时，输出 info 或 warning，包含 key 类型和原因，不包含图片内容、prompt 或凭据。
- 熔断 open、half-open 和恢复时，输出 warning 或 info。
- 队列非空时，最多每 60 秒输出一次 debug 汇总。

超时计数按对象任务执行耗时是否达到 `OBJECT_DESCRIPTION_TIMEOUT` 估算。这样不需要改变 provider 返回值，也能在日志中区分超时和普通失败。

不新增 metrics API 或前端面板。当前需求是让运维能从日志判断队列压力和熔断状态，完整指标暴露可以在后续变更中做。

### 9. 全局 face/LPR 开关只作为总开关

`myVision/config/config.py` 的 `allowed_fields_map` 中删除 `face_recognition` 和 `lpr` 的 `enabled`，保留 `min_area`、`expire_time`、`enhancement`、`format`。结果是：

- 全局 `enabled: true` 不再把摄像头的 `enabled` 改成 true。
- 摄像头没有写 `enabled` 时保持默认 false。
- 摄像头显式写 `enabled: true` 且全局为 false 时，`verify_lpr_and_face` 继续报错，错误信息继续指明摄像头和全局开关。
- 调优字段继续从全局继承。

替代方案是保留继承但增加警告。这样摄像头仍然会加载模型和做推理，不能解决资源问题，不采用。

### 10. 模型和处理器按摄像头 opt-in 延迟创建

仅删除配置继承还不够。`EmbeddingMaintainer` 当前只要全局开关为真就构造 `LicensePlateModelRunner`、`FaceRealTimeProcessor`、`LicensePlateRealTimeProcessor` 和 `LicensePlatePostProcessor`，这些构造函数会立即加载模型。

设计中把这段逻辑收敛到 `_sync_face_lpr_processors()`：

- 启动时和摄像头配置更新后调用。
- 仅当至少一个摄像头的 `face_recognition.enabled` 为 true 时创建 `FaceRealTimeProcessor`。
- 仅当至少一个摄像头的 `lpr.enabled` 为 true 时创建 `LicensePlateModelRunner`，并创建 LPR 实时和后处理器。
- `self.lpr_model_runner` 保存为属性，首次需要时创建。
- 通过 `isinstance` 检查避免重复添加。
- 摄像头配置更新涉及 `face_recognition`、`lpr` 或 `add` 时重新同步，保留运行时启用能力。
- 所有摄像头都关闭后不销毁已有处理器和模型，但处理器内部会检查摄像头级 `enabled`，不会继续推理。要释放模型内存需要重启。

`app.ensure_dirs()` 在全局 face 启用时创建 `FACE_DIR` 的行为保留。目录创建不是模型加载，而且人脸注册接口需要这个目录。

替代方案是要求用户重启才能启用 face/LPR。这样会回退现有的热启用能力，不采用。另一个方案是在处理器内部首次推理时懒加载模型，这会改动模型加载流程和错误处理，复杂度更高，不采用。

### 11. 配置描述、文档和迁移说明同步修改

需要更新全局和摄像头级 Pydantic 字段描述：

- 全局 `lpr.enabled` 和 `face_recognition.enabled` 说明为总开关。
- 摄像头级 `enabled` 说明为显式 opt-in，默认关闭。

运行 `generate_config_translations.py` 更新英文配置翻译，并同步 zh-CN 的配置翻译。

文档需要改写 `docs/docs/configuration/config_overrides.md` 中 face/LPR 的继承说明，去掉“全局打开后摄像头自动启用、再按摄像头关闭”的旧描述，改成“全局总开关加摄像头显式启用”。`face_recognition.md` 和 `license_plate_recognition.md` 增加相同的启用示例和升级说明。

替代方案是只改代码不改文档。这样现有文档会继续指导用户使用已经失效的自动启用行为，不采用。

## Risks / Trade-offs

- [高负载下对象描述被合并或丢弃] → 合并保留最新结果，队列满时丢最旧任务；通过日志暴露丢弃数量；对象队列上限 32，Review 队列独立，避免互相拖累。
- [图片压缩降低描述质量] → 对象实时帧使用 256px/quality 80，其他描述图片不超过 320px/quality 85；保留最多 10 张图片；这是内存边界和识别细节之间的明确取舍。
- [熔断期间对象描述缺失] → 只影响对象描述，Review 描述继续工作；120 秒后 half-open 探测自动恢复；日志记录 open 和恢复事件。
- [首次启用摄像头时同步加载模型造成延迟] → 在配置更新处理中记录开始和完成日志；延迟只发生在第一次启用，不阻塞已存在摄像头的推理。
- [所有摄像头关闭后模型仍占用内存] → 这是避免动态卸载复杂度和竞态的设计取舍；文档说明需要重启才能释放模型内存。
- [完整 Review 只有 1 个 worker，繁忙时排队] → Review 描述不是实时路径；队列上限 8，超出时丢最旧任务；优先保证内存上限。
- [不同 provider 对 `max_retries` 支持不一致] → 对象描述仍获得 15 秒超时上限；文档和设计明确不承诺所有 provider 严格零重试。
- [配置行为变更影响依赖全局自动启用的用户] → 在迁移说明和配置文档中明确要求为每个摄像头添加 `enabled: true`；校验错误信息继续指明缺失的全局开关。
- [关闭时 fast triage 调用被放弃] → 正在执行的 provider 调用可能没有结果；下一次进程启动后新 Review 重新调度。daemon worker 保证不阻塞退出，符合关闭语义。
- [日志过多] → 只在队列高压、合并、丢弃、熔断状态变化时输出 info/warning；常规汇总限制为最多每 60 秒一次 debug。

## Migration Plan

1. 部署新代码并重启 Frigate。没有数据库迁移。
2. 对于依赖全局 `face_recognition.enabled` 或 `lpr.enabled` 自动启用的用户，在每个需要该功能的摄像头下添加 `enabled: true`。全局开关仍需保持开启。
3. 更新配置文档和翻译，说明新的显式 opt-in 行为，并给出升级前后的 YAML 对比。
4. 验证启动时没有摄像头 opt-in 的情况下不会加载 ArcFace 或 PaddleOCR 模型；验证首次在配置中启用摄像头后，处理器和模型可以动态创建。
5. 回滚策略是恢复旧代码并重启。配置中没有新增必填字段，回滚不需要迁移数据；但旧代码会重新把全局开关下推到摄像头。
