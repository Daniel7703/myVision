# Design

## Context

现有重置模式由 `myVision/util/media.py` 的 `reset_all_media(media_types)` 调度，支持六个类型：`event_snapshots`、`event_thumbnails`、`review_thumbnails`、`previews`、`exports`、`recordings`。重置结果通过 `MediaSyncResults` 序列化，经媒体同步任务广播到设置页。

当前实现有两个删除缺口：

- 浏览页读取 `Event` 表。`reset_recordings()` 删除录像文件和 `Recordings` 行，并把 `Event.has_clip` 置为 false，但按既有设计保留 `Event` 行。因此录像已经不可播放，浏览页仍会列出事件。
- 人脸管理页的“近期识别记录”读取 `clips/faces/train`。识别器把尝试图写入该目录，并用 `save_attempts` 限制数量。重置逻辑没有扫描这个目录。

用户已确认采用以下语义：

- 新增可单独选择的 `events` 类型，删除事件记录并清空浏览页。
- 新增可单独选择的 `face_attempts` 类型，只删除近期识别尝试图，保留已注册人脸。
- 两个类型都纳入 `all`。

## Goals / Non-Goals

### Goals

- 让重置 `all` 后浏览页不再显示旧事件。
- 让重置 `face_attempts` 或 `all` 后近期识别记录为空。
- 保持现有六类媒体的删除语义不变。
- 保持普通孤立文件同步、安全阈值和管理员权限不变。
- 结果模型、前端展示、API 说明、文档和测试同步扩展。

### Non-Goals

- 不把事件删除并入 `recordings`。
- 不在只选 `events` 时删除核查记录、录像、预览、导出或已注册人脸。
- 不在只选 `face_attempts` 时删除已注册人脸、人脸训练图或人脸身份定义。
- 不新增数据库表或列。
- 不提供撤销、自动重置或定时重置。
- 不清理 `Trigger` 的 `triggering_event_id` 引用。触发器是独立配置状态，既有单事件删除路径同样不清理该字段。
- 不修改 `ReviewSegment.data.detections` 中的事件 ID。核查历史是独立媒体，保留时允许其中引用已删除的事件。

## Decisions

### 1. 新增独立的 `events` 类型，不并入 `recordings`

`recordings` 的既有契约是删除录像文件和 `Recordings` 行，同时保留 `Event` 行。浏览页依赖 `Event` 行，因此即使用户只重置录像，事件仍会显示。把事件删除并入 `recordings` 会改变既有契约，并让“只想清空录像、保留事件索引”的用户无法做到。

采用独立类型：

- `recordings` 继续只处理录像。
- `events` 明确表示删除浏览页事件及其派生数据。
- 用户可选择两者，或通过 `all` 同时执行。

### 2. `events` 的删除范围

`reset_events()` 在 `myVision/util/media.py` 中实现，删除以下数据：

| 数据 | 处理 |
| --- | --- |
| `Event` | 删除全部行 |
| `Timeline` | 删除 `source_id` 属于被删事件的行 |
| `TrackedTargetHit` | 删除 `event_id` 属于被删事件的行 |
| 事件快照 | 删除 `CLIPS_DIR` 顶层的 `.jpg`、`-clean.webp`、`-clean.png` |
| 车牌裁剪 | 删除 `CLIPS_DIR` 顶层的 `-plate.webp` |
| 事件缩略图 | 删除 `THUMB_DIR` 下递归的 `.webp` |
| 向量数据 | 通过 `Event._meta.database` 的 `delete_embeddings_thumbnail` 和 `delete_embeddings_description` 删除 |
| `ReviewSegment`、`UserReviewStatus` | 保留 |
| `Recordings`、`Previews`、`Export`、`ExportCase` | 保留 |
| `FACE_DIR`、`TrackedTarget`、`Trigger` | 保留 |

执行顺序：

1. 读取全部 `Event.id`。
2. 扫描并记录候选文件，写入 `files_checked`。
3. 按 `RESET_DB_CHUNK_SIZE`（1000）分批，在 `_model_atomic(Event)` 中先删除 `Timeline`、`TrackedTargetHit`、`Event`，累计 `records_deleted`。
4. 每批调用向量删除方法。方法不存在或扩展未加载时跳过；调用失败只记录日志，不阻止事件行和文件删除。
5. 数据库删除成功后，用 `_delete_reset_files` 删除候选文件，累计 `files_deleted` 和 `bytes_reclaimed`。
6. 单个文件删除失败通过现有 `_record_file_error` 记录，继续删除其他文件。

数据库先行的理由与现有重置一致：即使文件删除失败，残留文件只会成为孤立文件，普通媒体同步可以再次清理，不会出现数据库仍引用已删除文件的状态。

快照和缩略图文件按磁盘全集删除，不只按数据库引用删除。这与 `reset_event_snapshots` 和 `reset_event_thumbnails` 的既有行为一致，也能清理已经失去数据库引用的同类文件。

### 3. `face_attempts` 的删除范围

`reset_face_attempts()` 只处理 `FACE_DIR/train`：

- 列出该目录下的全部文件，包括未来可能出现的子目录中的文件。
- 用 `_delete_reset_files` 删除，结果填写 `files_checked`、`files_deleted`、`bytes_reclaimed`。
- `records_deleted` 和 `skipped` 保持 0。
- 不删除 `FACE_DIR` 下的其他目录，不读取或修改 `TrackedTarget`。
- 保留 `train` 目录本身，后续识别可以继续写入；目录不存在时直接返回空结果。

### 4. 扩展结果模型和 API 契约

`MediaSyncResults` 增加两个可选 `SyncResult` 字段：

- `events`
- `face_attempts`

所有总计属性（`total_files_checked`、`total_files_deleted`、`total_records_deleted`、`total_skipped`、`total_bytes_reclaimed` 等）的硬编码类型列表都加入这两个字段。`to_dict()` 在 `recordings` 之后输出 `events` 和 `face_attempts`，再输出 `totals`。

`MediaSyncBody.media_types` 的说明和 `POST /media/sync` 的端点描述增加到八类。`reset` 与 `dry_run`、`force`、`verbose` 的互斥校验保持不变。请求校验继续接受未知类型并交由现有调度忽略，不扩大本次范围。

前端 `MediaSyncResults` 类型增加：

```ts
events?: MediaSyncStats;
face_attempts?: MediaSyncStats;
```

结果渲染已经按对象键动态展示，新增字段不需要新的渲染分支。

### 5. `all` 的执行顺序

`reset_all_media()` 中 `all` 的顺序为：

1. `event_snapshots`
2. `event_thumbnails`
3. `review_thumbnails`
4. `previews`
5. `exports`
6. `recordings`
7. `events`
8. `face_attempts`

`events` 放在事件类媒体的最后，原因如下：

- `event_snapshots` 和 `event_thumbnails` 已经负责大部分事件文件的删除和字段清理，先执行可以让结果按原类型归属。
- `events` 随后删除事件行、时间线、目标命中、向量数据和车牌裁剪。车牌裁剪不属于前两个类型，因此 `events` 在 `all` 中仍会报告实际删除的文件数。
- 如果 `all` 中前序类型已经删除了快照或缩略图，`reset_events` 仍会重新扫描并删除剩余文件，保持幂等。

`face_attempts` 与其他类型没有数据依赖，放在最后。

### 6. 前端选项与确认提示

`MEDIA_TYPES` 增加：

- `events`：中文“追踪目标记录”，英文 “Tracked Object Records”。
- `face_attempts`：中文“近期人脸识别记录”，英文 “Recent Face Recognitions”。

确认对话框增加两个条件提示：

- 选择 `events` 或 `all`：说明会删除浏览页事件历史、时间线、目标命中、车牌裁剪、向量数据及关联的快照和缩略图；录像、核查、导出和人脸库不受影响，除非同时选择对应类型。
- 选择 `face_attempts` 或 `all`：说明只删除近期识别尝试图，已注册人脸和训练图会保留。

现有 `resetConfirmReview` 和 `resetConfirmActive` 逻辑保持不变。结果的“已删除文件”“已删除记录”“已跳过”“释放空间”沿用现有重置展示。

### 7. 测试与文档

后端单元测试使用现有 `myVision/test/test_media_sync_reset.py` 的内存 SQLite 和临时目录模式：

- 绑定 `Timeline`、`TrackedTargetHit` 模型。
- 创建事件、快照、清洗快照、车牌裁剪、缩略图、时间线、目标命中、核查、录像、导出和人脸目录。
- 验证 `reset_events` 删除事件及其派生数据，保留核查、录像、导出和已注册人脸。
- 验证 `reset_face_attempts` 只删除 `train` 下的文件，保留兄弟人脸目录。
- 验证 `reset_all_media` 包含两个新类型，结果序列化包含新字段和总计。

API 测试覆盖合法重置请求携带 `events`、`face_attempts` 时返回 202，以及既有 422 和权限行为不回归。前端 E2E 覆盖新选项、确认提示和提交 payload。

文档更新 `docs/docs/configuration/record.md` 的媒体同步章节，说明八类媒体、删除范围、保留范围和 `all` 的覆盖关系。`docs/static/frigate-api.yaml` 通过 `python3 generate_api_auth_spec.py` 重新生成。

## Risks / Trade-offs

| 风险 | 影响 | 缓解 |
| --- | --- | --- |
| 删除事件行后，核查记录中的 `detections` 仍引用旧事件 ID | 低 | 核查历史是独立媒体；保留核查时允许引用失效。选择 `review_thumbnails` 或 `all` 会删除核查记录。 |
| 事件向量删除依赖可选扩展，失败时可能残留向量 | 低 | 方法不存在时跳过；调用失败记录日志并继续删除事件行和文件。残留向量不影响浏览页。 |
| 重置运行期间仍有新事件产生 | 低 | 重置只保证执行时已存在的事件被删除；重置后新产生的事件属于正常生命周期，不在任务范围。 |
| 用户只选 `events` 却期望录像文件也被删除 | 中 | 确认提示明确说明录像不受影响；需要删除录像时选择 `recordings` 或 `all`。 |
| 大事件表删除耗时 | 中 | 按 1000 行分批，每批独立提交；任务单飞避免并发重置。 |
| 删除事件后前端缓存仍短暂显示旧数据 | 低 | 任务完成后前端按现有 WebSocket 结果刷新；用户重新加载页面即可看到空浏览页。 |
| 新前端连接旧后端时两个新类型被忽略 | 低 | 部署顺序为先后端后前端；旧后端不会执行未知类型，不会误删。 |

## Migration Plan

- 无数据库迁移，无新增表或列。
- API 为增量变更：旧客户端不传 `events` 或 `face_attempts` 时行为不变。
- 部署顺序：先部署后端，再部署前端。
- 回滚：回滚前端可停止使用新增选项；后端保留新增类型不影响现有六类重置。已执行的重置不可恢复，需要依赖备份或快照。
- 媒体同步任务不持久化，重启后自然清除，不需要迁移。

## Open Questions

无。以下行为已确定：

- `events` 是可单独选择的新类型，不并入 `recordings`。
- `events` 删除事件行、时间线、目标命中、快照、缩略图、车牌裁剪和向量数据，但保留核查、录像、预览、导出和人脸数据。
- `face_attempts` 只删除 `clips/faces/train`，保留已注册人脸目录、训练图和身份定义。
- `all` 包含新增两个类型。
