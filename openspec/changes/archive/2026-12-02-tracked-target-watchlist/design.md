## Context

核查页的单画面回放由 `RecordingView` 驱动，内部使用 `HlsVideoPlayer` 和 `VideoControls`，已经持有 `videoRef`、`currentTime`、`isPlaying`，并叠加了 `ObjectTrackOverlay`。暂停时可以直接读取当前帧，具备框选和裁剪的页面条件。

识别侧现成的链路是 `sub_label`：人脸处理器在加权匹配后发布 `sub_label`，LPR 处理器在命中 `lpr.known_plates` 后发布 `sub_label`，`myVision/track/object_processing.py` 的 `set_sub_label` 负责写回事件、时间线和核查片段。核查片段已经收集 `sub_labels`，Web Push 也已有成熟的发送路径。

限制也很明确：没有“目标”实体，人脸库与车牌配置各自独立；车牌 `sub_label` 只对已配置的 `known_plates` 产生，任意车牌必须从原始 OCR 文本匹配；现有通知在核查片段结束时触发，不具备实时性。

## Goals / Non-Goals

**Goals:**

- 在单画面核查播放器中提供“暂停、框选、识别、加入追踪目标”的完整流程。
- 建立独立的追踪目标实体与管理页面，支持人脸和车牌两类目标。
- 人脸目标复用现有人脸库，车牌目标使用目标自身的匹配规则，不污染摄像头配置。
- 目标命中时写入命中记录、立即推送通知，并把对应核查片段提升为 `alert`。
- 用对象级去重和目标级冷却避免重复通知。

**Non-Goals:**

- 不改造核查网格的多画面框选，第一阶段只做单画面回放。
- 不新增人脸或车牌识别模型，只复用现有识别能力。
- 不改变 `known_plates` 的既有语义，也不要求用户迁移现有车牌配置。
- 不把追踪目标扩展到声音、语义搜索或其他事件类型。
- 不实现移动端原生推送通道，沿用现有 Web Push。

## Decisions

### 1. 人脸目标只引用人脸库名称

`tracked_target` 的人脸目标只保存 `face_name`，识别仍由现有人脸处理器完成。框选到未知人脸时，先调用 `POST /faces/{name}/register` 注册，再创建目标。

备选方案是给追踪目标单独存人脸特征向量，但会与现有人脸库产生两套特征、两套阈值和两套训练流程，后续容易漂移，因此不采用。

删除或重命名仍被目标引用的人脸时，人脸库接口返回冲突并提示先停用或删除关联目标，避免目标静默失效。

### 2. 车牌目标保存自身匹配规则

车牌目标保存 `plate_pattern`、`match_mode`（`exact` / `fuzzy`）和可选的 `match_distance`。匹配直接使用 LPR 的原始 OCR 文本 `rep_plate`，模糊模式复用 `lpr.match_distance` 的默认值。

备选方案是把目标车牌写入各摄像头的 `known_plates`，但那是按摄像头维护的配置，无法表达全局目标、启停状态和命中记录，也会污染用户现有配置，因此不采用。

框选车牌需要一个针对裁剪图片的 OCR 接口。现有 `/lpr/reprocess` 只接受事件 ID，不能处理任意图片，因此新增裁剪识别接口，复用现有 OCR 模型与字符置信度过滤。

### 3. 匹配钩子放在已有识别链路内

- 人脸：在 `myVision/track/object_processing.py` 的 `set_sub_label` 中匹配。这里已经能拿到事件 ID、被跟踪对象和相机状态，且只处理已经识别成功的人脸。
- 车牌：在 LPR 处理链中拿到 `rep_plate` 后匹配。该处同时拥有相机、对象 ID、时间戳和置信度，不必依赖 `known_plates` 命中。

匹配器保持无阻塞：只做字符串比较和内存冷却判断，命中后把事件放入队列，由通知和数据库写入异步处理，避免拖慢识别线程。

备选方案是单独起一个消费 `tracked_object_update` 的进程，但会多一次跨进程传输，且需要重复解析相机上下文，收益不大。

### 4. 即时通知使用新的相机级主题

新增 dispatcher 主题 `watchlist_hit`，载荷包含目标 ID、名称、类型、相机、事件 ID、对象 ID、识别值、置信度和时间戳。`myVision/comms/ws.py` 的分类器必须把它登记为 `("camera",)`，否则会被 fail-closed 丢弃。

`myVision/comms/webpush.py` 新增 `send_watchlist_hit`，参照 `send_trigger` 的做法：检查全局通知配置、按用户相机权限过滤、使用目标级冷却、立即入队发送。通知标题包含目标名称和相机名，正文包含识别类型与置信度，点击跳转到对应核查片段或事件。

不复用 `triggers` 主题，避免把追踪目标耦合到语义搜索的触发器配置和动作模型。

### 5. 命中同时提升核查片段严重级别

命中处理在写命中记录后，定位对应的 `ReviewSegment`，把严重级别提升为 `alert` 并补充命中目标信息，然后按既有 `reviews` 主题广播更新。若片段已经结束，则直接更新数据库记录。

这样核查列表、筛选和现有通知都能看到这次命中，不需要再造一套告警展示。

### 6. 数据模型

新增两张表：

- `tracked_target`：`id`、`name`、`kind`（`face` / `plate`）、`enabled`、`cameras`（JSON，空表示全部）、`face_name`、`plate_pattern`、`match_mode`、`match_distance`、`cooldown`、`notify`、`thumbnail_path`、`notes`、`created_at`、`updated_at`。
- `tracked_target_hit`：`id`、`target_id`、`camera`、`event_id`、`object_id`、`kind`、`value`、`score`、`snapshot_path`、`timestamp`。

索引：`tracked_target_hit(target_id, timestamp)`、`tracked_target_hit(camera, timestamp)`、`tracked_target(enabled)`。

去重与冷却放在匹配器内存中：键为 `(target_id, object_id)` 的记录保证同一对象只命中一次，键为 `(target_id, camera)` 的记录保存最近命中时间。进程重启后冷却状态丢失，可能多提醒一次，可以接受，不引入额外的持久化状态表。

### 7. API 与前端

- `GET/POST/PUT/DELETE /api/tracked_targets`：目标管理，管理员可写，普通用户只读。
- `GET /api/tracked_targets/hits`：按目标、相机、时间查询命中记录。
- `POST /api/lpr/recognize_plate`：上传裁剪图，返回车牌文本与置信度。
- 前端在 `VideoControls` 增加 `selectTarget` 能力开关和按钮，`RecordingView` 复用 Konva 覆盖层完成框选，弹出识别与确认对话框。
- 新增 `/tracked-targets` 管理页面，放在主导航中，与设备、人脸库同级，包含目标列表、编辑表单和最近命中。

## Risks / Trade-offs

- [车牌模糊匹配产生误报] → 默认使用精确匹配，模糊匹配需要用户显式开启并设定距离；命中记录保留原始 OCR 文本便于回溯。
- [目标持续在画面中导致通知轰炸] → 同一 `object_id` 只命中一次，目标加相机冷却默认 60 秒，并允许逐目标调整。
- [人脸库删除导致目标静默失效] → 删除或重命名时检查引用并返回冲突，提示先处理关联目标。
- [识别线程被匹配逻辑拖慢] → 匹配只做内存比较，数据库写入和推送异步执行。
- [摄像头未启用对应识别能力] → 目标详情页显示该摄像头的人脸或车牌识别状态，避免用户误以为目标已生效。
- [通知包含敏感画面] → 沿用现有相机权限过滤，只有具备该相机访问权限的用户才收到推送。

## Migration Plan

1. 新增数据库迁移创建两张表及索引，不回填历史数据。
2. 部署后目标列表为空，现有识别、通知和核查流程不受影响。
3. 回滚时删除两张表、移除 `watchlist_hit` 主题处理和前端入口即可，既有 `sub_label` 与 `known_plates` 行为不变。

## Open Questions

- 通知点击后跳转到核查片段、事件详情还是实时画面，需要在实现前最终确认。
- 管理页面的路由与导航名称（`/tracked-targets` 与「追踪目标」）是否沿用。
- 核查网格的多画面框选放到第二阶段后，是否需要跨摄像头目标合并视图。
