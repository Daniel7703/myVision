# Design

## Context

Frigate 当前在 `FrigateApp.start_detectors()` 中按 `models[].devices` 为每个模型设备创建一个 `ObjectDetectProcess`，每个进程内部运行 `DetectorRunner` 或 `AsyncDetectorRunner`。模型以 scene 为单位组织，相机通过 `detect.scene` 共享该 scene 的 `detection_queue`。检测进程只在 Frigate 启动时创建，运行期间没有停止、重启或重新加载的入口。

现有生命周期相关代码有几个直接限制：

- `ObjectDetectProcess.stop()` 依赖全局 `stop_event`，单独调用会等待 30 秒后强杀，无法只停一个模型。
- `DetectorRunner` 和 `AsyncDetectorRunner` 的主循环、异步工作线程都只检查全局停止事件。
- `myVision/watchdog.py` 每 10 秒检查 detector，进程不存活就重启整个 Frigate，无法区分用户主动停止和意外退出。
- `RemoteObjectDetector.detect()` 把帧放入 scene 队列后等待 ZMQ 响应，默认超时 5 秒；没有 detector 消费时，每个 region 都会空等。
- 相机 `process_frames()` 已有“检测关闭”分支，但没有模型级暂停状态。
- `get_detector_stats()` 没有运行时状态字段，停止后仍会暴露旧的速度和进程信息。
- 现有 `RuntimeStatePersistence` 只持久化相机级布尔开关，没有模型级状态。
- FastAPI 与 `FrigateApp` 同在主进程，但 detector 集合没有暴露给 API。

约束：

- 不新增 `models` 配置字段，不改变现有配置语义。
- 不实现模型热切换；修改 `models` 仍然需要重启。
- 启停是管理员操作，必须复用现有认证和 CSRF 机制。
- 不引入新的 Python 或前端依赖。
- 停止状态需要跨 Frigate 重启保留，这是本 change 的明确行为。

## Goals / Non-Goals

### Goals

- 为每个已配置模型提供真正的运行时 Start/Stop，结束或重建该模型的全部 detector 进程。
- 同一模型的多个设备进程作为一个整体启停，避免部分运行、部分停止。
- 停止被相机引用的模型时，让这些相机自动暂停目标检测；启动成功后自动恢复。
- 在停止前向用户展示受影响相机，并建议先分配到其他模型，但不强制阻止。
- 停止状态跨 Frigate 重启保留，相关相机重启后继续暂停检测。
- 让 watchdog、stats、API 和前端都能区分运行、过渡、停止和错误状态。
- 保持现有模型导入、校验、分配、删除和回滚能力不变。

### Non-Goals

- 不实现模型文件热切换或运行中重新加载 labelmap。
- 不实现按相机粒度的模型暂停。
- 不自动迁移或重新分配相机。
- 不实现 MQTT、Home Assistant 或其他外部协议控制模型启停。
- 不改变模型导入、校验、删除和分配的 API 语义。
- 不把停止状态写入 YAML 配置或数据库。

## Decisions

### 1. 用独立的 `ModelLifecycleManager` 管理模型级状态

新增 `myVision/object_detection/lifecycle.py`，其中定义 `ModelLifecycleManager`。它在 `start_detectors()` 创建完 detector 进程后构建，按 `detector.detector_config.model.scene` 把 `self.detectors` 归组到 scene。管理器持有：

- `config`：用于计算受影响相机和模型指纹。
- `detectors_by_scene: dict[str, list[ObjectDetectProcess]]`。
- `detection_queues: dict[str, Queue]`。
- `model_paused`：由 `SyncManager` 创建的 scene 到 bool 的共享字典。
- `persistence: ModelRuntimeStatePersistence`。
- `states: dict[str, ModelRuntimeState]`。
- `lock: threading.RLock`，串行化同一进程内的生命周期转换。
- 每个 scene 的 generation 计数，用于忽略过期的异步启动监控。

状态定义：

```python
ModelRuntimeState = Literal[
    "starting", "running", "stopping", "stopped", "error"
]
```

状态转换只允许：

- `running` -> `stopping` -> `stopped`
- `stopped` -> `starting` -> `running`
- `stopped` 或 `error` -> `starting`
- `running` -> `error`（运行时故障）
- `starting` -> `error`（启动失败）
- `stopping` -> `error`（停止失败）

同一状态重复请求是幂等的。`starting` 或 `stopping` 期间的新转换请求返回冲突，不中断当前操作。`error` 可以重新 Start，也可以 Stop 做清理。

管理器同时负责把每个 detector 的 `state` 字段更新为对应 scene 的状态，供 watchdog 和 stats 读取。`ObjectDetectProcess.state` 是主进程内的普通字符串；`StatsEmitter` 是主进程内的线程，因此不需要额外的共享值。

替代方案：

- 只给每个 `ObjectDetectProcess` 增加启停方法，不做模型级管理器：无法保证多设备原子性，也无法统一维护相机暂停、持久化和状态。
- 通过从配置中删除模型来实现停止：会触发配置保存和整个 Frigate 重启，不是运行时控制，也会丢失回滚路径。
- 用外部进程管理器管理 detector：现有 detector 是 `multiprocessing.Process`，改造成本远高于本次需求。

### 2. 每个 detector 增加局部停止事件和 ready 事件

`ObjectDetectProcess` 增加：

- `local_stop_event: mp.Event`：只停止当前模型当前进程。
- `ready_event: mp.Event`：模型加载完成、可以接受推理请求后由子进程设置。
- `state: ModelRuntimeState`：初始为 `running`，停止或错误时由管理器更新。
- 构造参数 `start: bool = True`：Frigate 正常启动时为 `True`；恢复持久化 stopped 状态时传 `False`，创建对象但不启动子进程。

`DetectorRunner` 和 `AsyncDetectorRunner` 的构造函数接收 `local_stop_event` 和 `ready_event`。同步 runner 的 `run()` 在 `LocalObjectDetector` 初始化完成、所有 `out-{camera}` 共享内存挂接完成后设置 `ready_event`。异步 runner 在 `AsyncLocalObjectDetector` 初始化和输出共享内存挂接完成后设置。

所有循环同时检查全局 `stop_event` 和局部停止事件：

- 同步 `run()` 主循环。
- 异步 `run()` 主循环。
- `_detect_worker`。
- `_result_worker`。

`ObjectDetectProcess.stop()` 改为：

1. 设置 `local_stop_event`。
2. 在有多个设备时，由管理器先对所有进程设置事件，再统一等待，避免逐个等待放大停止时间。
3. 在共享的 5 秒截止时间内 join。
4. 仍未退出的进程强制 kill 并 join。
5. 清零 `avg_inference_speed` 和 `detection_start`。

`ObjectDetectProcess._spawn()` 在启动前清空 `local_stop_event` 和 `ready_event`，然后创建新的 runner 进程。`start_or_restart()` 保留给 watchdog 的“运行中进程卡死”恢复路径，内部复用 `_spawn()`。用户 Start 由管理器调用 `start_or_restart()`，但管理器负责设置 `starting` 状态并等待 ready。

现有 `ObjectDetectProcess.__init__` 立即启动进程的行为保留为默认，避免影响启动路径；只有持久化 stopped 模型使用 `start=False`。

替代方案：

- 只依赖全局 `stop_event`：停止一个模型会停止所有模型。
- 直接 kill 进程：无法给异步后端执行 `shutdown()`，也可能在加速器上留下未释放资源。
- 用推理速度判断就绪：没有相机的模型永远没有速度，且无法区分加载中和故障。

### 3. 多设备原子启停与失败回滚

`ModelLifecycleManager.stop_model(scene)`：

1. 获取锁，检查状态。
2. 若已经是 `stopped`，直接返回成功。
3. 若处于 `starting` 或 `stopping`，抛出冲突。
4. 设置状态 `stopping`，并立即设置 `model_paused[scene] = True`。
5. 对该 scene 的所有 detector 设置局部停止事件。
6. 使用共享截止时间等待全部退出，超时进程强制 kill。
7. 清空该 scene 的检测队列。
8. 状态设为 `stopped`；写入持久化；返回受影响相机和 `persisted` 结果。

`ModelLifecycleManager.start_model(scene)`：

1. 获取锁，检查状态。
2. 若已经是 `running`，直接返回成功。
3. 若处于 `starting` 或 `stopping`，抛出冲突。
4. 设置状态 `starting`，设置 `model_paused[scene] = True`，清空队列，递增 generation。
5. 清除该 scene 的持久化停止条目，表示管理员已撤销停止意图。
6. 对每个 detector 调用 `start_or_restart()`。
7. 释放锁，启动一个 daemon 监控线程等待所有 `ready_event`，同时检查进程存活和 120 秒超时。
8. 全部 ready 且进程存活时，获取锁，确认 generation 未变化且状态仍为 `starting`，设置 `running` 和 `model_paused[scene] = False`。
9. 任一进程退出或超时，停止本次已启动的全部进程，设置 `error`，保持 `model_paused[scene] = True`。

启动失败不会抛出到 API 请求线程，因为 Start 是异步的。API 返回 `starting`，前端轮询 stats 直到 `running` 或 `error`。如果模型没有相机，ready 仍然能正常完成，只是不会有推理速度。

替代方案：

- 按设备独立启停：会出现一个模型部分设备运行、部分停止的中间状态，难以解释。
- 启动失败不回滚：已启动的进程会继续占用硬件，且状态不准确。
- 同步等待启动完成：模型加载可能几十秒，会阻塞 API worker 和前端请求。

### 4. 相机通过共享暂停字典跳过推理

`FrigateApp.__init__` 使用现有的 `SyncManager` 创建：

```python
self.model_paused = self.metrics_manager.dict(
    {model.scene: False for model in config.models}
)
```

在恢复持久化 stopped 状态时，把对应 scene 初始化为 `True`。这个字典在任何相机进程启动前创建。

传递链：

- `FrigateApp.start_camera_processor()` -> `CameraMaintainer(..., model_paused)`。
- `CameraMaintainer.__start_camera_processor()` -> `CameraTracker(..., model_paused)`。
- `CameraTracker.run()` -> `process_frames(..., model_paused)`。

`process_frames()` 每帧读取：

```python
model_paused_value = bool(model_paused.get(model_config.scene, False))
```

检测分支改为：

```python
if not camera_config.detect.enabled or model_paused_value:
    camera_metrics.detection_fps.value = 0.0
    object_tracker.match_and_update(frame_name, frame_time, [])
else:
    # 现有检测逻辑
```

暂停分支仍然先执行 `motion_detector.detect(frame)`，因此运动检测、录像和相机本身继续运行。`match_and_update(..., [])` 会让已有跟踪目标按现有逻辑逐步消失，不会产生新的检测事件。暂停期间显式把 `camera_metrics.detection_fps` 置 0，避免 UI 保留旧值。

相机进程在模型恢复后下一帧重新读取字典，自动回到检测分支，不需要重启相机进程。

替代方案：

- 停止整个相机进程：会同时停止录像、运动检测和预览，影响范围过大。
- 修改相机配置并触发重启：需要重启 Frigate，不是运行时控制。
- 缩短 `RemoteObjectDetector` 超时：仍然会空等，且会影响正常运行时的容错。

### 5. 检测队列在停止和启动时清空

新增内部辅助函数 drain detection queue：循环 `get_nowait()` 直到 `queue.Empty`，不关闭队列。队列由相机进程持有，关闭会导致相机进程写入失败。

顺序：

- Stop：先设置 `model_paused=True`，阻止新的检测请求；停止所有 detector；清空队列；状态设为 stopped。
- Start：先设置 `model_paused=True`；清空队列；启动 detector；等待 ready；成功后才设置 `model_paused=False`。

停止过程中已经进入 `RemoteObjectDetector.detect()` 的相机请求最多再等待默认 5 秒超时，然后返回空结果。清空队列保证模型下次启动时不会消费旧帧或旧结果。

替代方案：

- 关闭并重建队列：相机进程持有旧队列引用，重建需要重启相机进程。
- 只依赖 detector 启动后自行丢弃旧帧：会增加启动延迟，且旧结果可能被相机读到。

### 6. watchdog 只检查 running 模型

`FrigateWatchdog._check_detectors()` 增加状态过滤：

- `running`：保留现有进程存活检查和卡死检查。
- `starting`、`stopping`、`stopped`、`error`：跳过自动重启。

这样用户主动停止模型、启动失败进入 error、或正常停止过渡期间，都不会触发 `restart_frigate()`。`running` 模型的意外退出仍保持现有行为，由 watchdog 重启 Frigate，避免失去故障保护。

watchdog 自己调用 `start_or_restart()` 恢复卡死进程时，不改变模型状态；进程恢复后继续按 running 检查。若恢复失败，下一次 watchdog 检查仍按 running 处理，保持现有故障语义。

替代方案：

- 让 watchdog 继续检查所有进程：停止模型会立即重启整个 Frigate，功能不可用。
- 完全移除 watchdog：会失去现有的检测进程故障保护。
- 按状态执行不同的重启策略：复杂度和风险高于本次需求。

### 7. stats 暴露状态，前端聚合模型状态

`get_detector_stats()` 为每个 detector 增加 `state` 字段。非 `running` 状态时：

- `pid` 为 `None`。
- `inference_speed` 为 `0.0`。
- `detection_start` 为 `0.0`。

`ObjectDetectProcess.stop()` 同时清零底层统计值，防止重新 Start 后、第一次推理前显示旧速度。

前端 `DetectorStats` 类型增加 `state?: ModelRuntimeState`。`getModelDetectorStats()` 对同一个模型的多个 detector 聚合：

- 任一 `error` -> `error`。
- 否则任一 `starting` -> `starting`。
- 否则任一 `stopping` -> `stopping`。
- 否则全部 `stopped` -> `stopped`。
- 否则全部 `running` -> `running`。
- 其他情况（缺少 stats 或状态混合）-> `unknown`。

`reporting` 改为 `state === "running"`。模型行只有在 running 时显示推理速度，其他状态显示不可用。

替代方案：

- 新增独立的模型状态 API：会与每秒刷新的 stats 重复，前端需要维护两套轮询。
- 只在前端根据 PID 推断：PID 可能残留，且无法区分 starting 和 running。
- 保留旧速度并加灰：容易让用户误以为模型仍在推理。

### 8. 停止状态持久化到独立运行时文件

新增 `ModelRuntimeStatePersistence`，与生命周期管理器放在同一模块或相邻模块。文件路径：

```text
<config 目录>/.model_runtime_state.json
```

格式：

```json
{
  "models": {
    "default": {
      "state": "stopped",
      "fingerprint": "sha256...",
      "updated_at": "2026-12-01T12:00:00+00:00"
    }
  }
}
```

只保存 `stopped`，不保存 `error`。使用 `FileLock` 和临时文件 + `os.replace` 原子写入，读取失败或 JSON 损坏时按空状态处理并记录错误，不阻止 Frigate 启动。文件位于 config 目录，已被现有 `config/*` gitignore 覆盖。

指纹计算：

```python
payload = model.model_dump(mode="json", exclude={"scene"})
fingerprint = hashlib.sha256(
    json.dumps(payload, sort_keys=True).encode("utf-8")
).hexdigest()
```

指纹覆盖模型路径、设备、输入尺寸、布局、像素格式、数据类型、labelmap、attributes 和 `model_type`，不覆盖 scene。它不读取模型文件内容，避免启动时对大文件做哈希。

启动恢复：

1. `FrigateApp.start_detectors()` 先读取持久化文件。
2. 对每个配置模型计算指纹。
3. 只有 scene 存在且指纹匹配的 `stopped` 条目才生效。
4. 对生效的模型创建 `ObjectDetectProcess(start=False)`，设置 `model_paused[scene]=True`，状态为 `stopped`。
5. 其他模型按现有逻辑启动。
6. 清理不存在 scene、格式错误或指纹不匹配的条目。

停止成功时写入当前指纹。Start 请求开始时清除对应条目，表示管理员已撤销停止意图；如果启动失败进入 `error`，不写回 stopped，因此重启后会尝试正常启动。持久化写入失败不回滚已经完成的停止，API 返回 `persisted: false`，前端提示“模型已停止，但状态未能保存，重启后会恢复运行”。

配置保存或 profile 切换不需要额外的清空钩子：模型路径、设备或输入参数变化会导致指纹不匹配，旧条目自动失效。如果 profile 切换后 scene 和指纹都相同，保留停止状态是符合管理员意图的。

替代方案：

- 复用 `.runtime_state.json` 的相机结构：会耦合 dispatcher 的相机状态逻辑，模型状态语义不同。
- 写入数据库：需要迁移，且这是每实例运行时状态，不适合进数据库。
- 不做持久化：用户已明确选择跨重启保留。
- 只按 scene 持久化、不带指纹：删除后复用同名 scene 会错误继承停止状态。

### 9. 生命周期 API

在 `myVision/api/detection_models.py` 增加：

- `POST /models/{scene}/start`
- `POST /models/{scene}/stop`

两个端点都使用 `require_role(["admin"])`。`scene` 必须存在于 `request.app.frigate_config.models`，否则返回 404。转换中返回 409。相同状态重复请求幂等返回 200。

响应：

- Stop：`{success, scene, state: "stopped", affected_cameras, persisted}`。
- Start：`{success, scene, state: "starting", affected_cameras}`。

`affected_cameras` 由当前 `frigate_config.cameras` 计算，使用 `model_for_camera(camera).scene == scene`，按名称排序。停止确认框使用前端已有的 `row.cameras`，API 返回值用于一致性校验和外部客户端。

错误处理：

- 未知 scene：404，通用错误消息。
- 状态冲突：409，通用错误消息。
- 生命周期内部异常：500，记录 `logger.exception`，不把异常文本返回给客户端。
- 持久化失败：停止仍返回成功，`persisted` 为 false。

`ModelLifecycleManager` 从 `FrigateApp` 传入 `create_fastapi_app()`，作为 `app.model_lifecycle` 暴露。两者同在主进程，不需要额外的 IPC。

新增端点后运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，并用 `--check` 验证。

替代方案：

- 复用 `/config/set`：会触发配置写入和重启提示，不是运行时控制。
- 用 WebSocket 命令：没有稳定的 API 契约，权限和错误处理也不一致。
- 用 GET 执行启停：违反 HTTP 语义，且容易被预取或缓存触发。

### 10. 启动与关闭流程集成

`FrigateApp.__init__`：

- 创建 `model_paused` 共享字典。
- 保持 `detection_queues` 现有创建方式。

`FrigateApp.start_detectors()`：

- 读取持久化状态并计算 stopped scenes。
- 为每个模型设备创建 `ObjectDetectProcess(..., start=scene not in stopped_scenes)`。
- 初始化 `model_paused`。
- 创建 `ModelLifecycleManager`，传入 detector、队列、暂停字典、配置和持久化对象。
- 对被持久化停止的模型设置 `state="stopped"`，其余模型 `state="running"`。

`FrigateApp.start_camera_processor()`：

- 把 `model_paused` 传给 `CameraMaintainer`。

`FrigateApp.start_stats_emitter()` 和 `start_watchdog()`：

- 使用现有 detector 集合；watchdog 通过 detector 的 `state` 过滤。

`FrigateApp.stop()`：

- 对每个 detector 调用 `stop()`，局部停止事件会在全局 `stop_event` 之外确保进程退出。

启动顺序保持现有顺序：`start_detectors()` -> `init_dispatcher()` -> `start_camera_processor()` -> `start_stats_emitter()` -> `start_watchdog()`。因为相机在 detector 和暂停字典之后启动，持久化 stopped 模型不会在启动初期被相机请求。

`create_fastapi_app()` 增加 `model_lifecycle` 参数，在 app 属性设置区赋值 `app.model_lifecycle = model_lifecycle`。

替代方案：

- 在 API 第一次调用时延迟创建管理器：无法在启动时恢复 stopped 状态，也无法初始化相机暂停。
- 让 API 直接操作 `FrigateApp.detectors`：FastAPI 目前没有引用，且会把状态逻辑散落到路由里。

### 11. 前端交互与文案

`ModelCatalogTable`：

- 只有 `row.configured && isAdmin` 显示 Start/Stop。
- `running` 显示 Stop。
- `stopped` 或 `error` 显示 Start。
- `starting` 或 `stopping` 显示禁用的过渡按钮和加载图标。
- `unknown` 时禁用启停，等待 stats 到达。
- 状态 badge 支持 `running`、`starting`、`stopping`、`stopped`、`error`、`unknown`，未配置资产继续显示 `notConfigured`。
- 非 running 状态的速度列显示“不可用”或“未运行”，不显示旧速度。

新增 `StopModelDialog.tsx`，参考 `DeleteModelDialog.tsx` 的 Dialog 结构。内容包括：

- 标题包含 scene。
- 受影响相机列表，使用 badge 或紧凑列表。
- 说明停止后这些相机暂停目标检测，录像和运动检测继续。
- 建议先把相机分配到其他模型，但不阻止继续。
- 如果 `scene === DEFAULT_SCENE`，说明所有未单独指定 scene 的相机都会受影响。
- 取消和破坏性确认按钮。

`DetectionModelsView`：

- 新增 `stopTarget` 和 `lifecycleBusy` 状态。
- Stop 先打开确认框，确认后调用 `stopDetectionModel(scene)`。
- Start 直接调用 `startDetectionModel(scene)`。
- 成功后 `mutateStats()`，并显示 toast。
- 过渡状态下把 stats 的 SWR `refreshInterval` 设为 2000ms；没有过渡状态时恢复默认。
- API 返回 409 或 500 时显示通用错误 toast，并刷新 stats。
- 启动失败由轮询发现 `error`，行内 badge 和提示保持可见。

API client 增加：

```ts
startDetectionModel(scene: string)
stopDetectionModel(scene: string)
```

i18n 在 `web/public/locales/en/views/settings.json` 和 `zh-CN/views/settings.json` 的 `detectionModels` 下增加 `start`、`stop`、状态、弹窗、toast 和错误文案。不得硬编码用户可见字符串。

替代方案：

- 用 `window.confirm`：无法展示受影响相机和建议，信息不足。
- 在停止后自动把相机分配到 `default`：可能把相机推给另一个不适合的模型，超出用户意图。
- 单独做模型运行时页面：入口分散，用户需要在两个页面之间切换。

### 12. 失败处理与可观测性

- 状态转换记录 `logger.info`，包含 scene 和状态；启动失败记录 `logger.exception`。
- Stop 失败时保留 `error` 和相机暂停，避免相机在部分 detector 仍运行时继续入队。
- Start 失败时回滚已启动进程，保持相机暂停，管理员可以重试。
- 持久化失败只影响重启恢复，不阻止当前停止；API `persisted` 字段让前端提示风险。
- 不在日志或 API 中输出模型文件内容、凭据或内部异常文本。
- stats state 是前端和外部监控的唯一运行时状态来源，避免从 PID 猜测。

## Risks / Trade-offs

- 停止一个被大量相机使用的模型会让这些相机同时暂停检测，可能漏掉事件。确认框必须清楚列出相机，并建议先分配其他模型。
- 停止 default 模型影响所有未单独指定 scene 的相机，这是最容易被误操作的情况，需要额外的默认模型提示。
- 停止瞬间已经进入推理的请求最多等待 5 秒；这期间相机检测循环会短暂阻塞，但不会堆积新请求。
- 某些加速器后端在进程退出后释放资源可能有延迟；如果 Start 紧接着 Stop，可能短暂遇到设备忙，状态会进入 error，管理员可以重试。
- 启动等待上限为 120 秒；超大模型或慢速设备可能需要更久，超时后进入 error，不会无限占用 starting 状态。
- 持久化指纹只覆盖配置字段，不覆盖同一路径下模型文件内容的变化。替换文件内容后停止状态仍会保留，这是为了避免启动时对大文件做哈希。
- watchdog 跳过 error 状态意味着运行时启动失败不会自动恢复，管理员需要手动重试；这是为了避免硬件故障导致 Frigate 重启循环。
- 主进程内的状态字符串由管理器锁保护转换，watchdog 和 stats 只读；Python 字符串赋值是原子的，读取不会看到半个状态。

## Migration Plan

- 部署后不需要修改 YAML；现有模型按原逻辑启动，状态为 `running`。
- 第一次 Stop 时创建 `.model_runtime_state.json`；已有 `.runtime_state.json` 不受影响。
- 如果升级前存在同名文件，读取失败时按空状态处理，并记录错误；不会阻止启动。
- 回滚代码时，`.model_runtime_state.json` 是普通 JSON 文件，旧版本不会读取，也不会影响启动。需要恢复所有模型时可直接删除该文件。
- 新增 API 后重新生成 `docs/static/frigate-api.yaml`，并更新 `docs/docs/configuration/object_detectors.md`。
- 前端发布后，旧缓存中的 stats 没有 `state` 字段时显示 unknown，不会误判为 running。

## Open Questions

- 无阻塞问题。停止状态在模型配置指纹变化后自动失效，已在本设计中确定。
- 是否需要在未来增加 MQTT 或 Home Assistant 的模型启停命令，不在本次范围。
- 是否需要为外部客户端提供独立的 `GET /models/{scene}/status`，当前由 stats 的 detector state 提供，暂不新增端点。
