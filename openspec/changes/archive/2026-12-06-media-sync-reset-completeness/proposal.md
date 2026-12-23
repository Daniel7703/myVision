# Proposal

## Why

重置模式当前的删除范围只覆盖事件快照、事件缩略图、核查缩略图、预览、导出和录像六类媒体。用户选择“所有媒体”执行重置后，仍会遇到两类残留：

- “浏览”页仍显示事件条目和可播放的视频。浏览页读取 `Event` 表，录像重置只删除录像文件并清空 `Event.has_clip`，事件行本身仍然存在。
- “人脸管理”的“近期识别记录”仍显示识别尝试图。这些文件位于 `clips/faces/train`，当前重置逻辑没有对应的媒体类型。

这会让用户误以为重置没有完成，也会留下占用空间的记录和文件。需要把这两类数据纳入重置范围，同时避免误删已注册人脸、录像、核查和导出等未选择的媒体。

## What Changes

- 新增 `events` 媒体类型，用于删除浏览页的事件记录：
  - 删除全部 `Event` 行。
  - 删除以这些事件为来源的 `Timeline` 行和 `TrackedTargetHit` 行。
  - 删除事件快照、清洗快照、车牌裁剪和事件缩略图文件。
  - 删除事件缩略图与描述向量数据。
  - 保留 `ReviewSegment`、`UserReviewStatus`、`Recordings`、`Previews`、`Export`、`ExportCase`、已注册人脸和人脸训练图；这些媒体仅在选中对应类型或 `all` 时删除。
- 新增 `face_attempts` 媒体类型，用于删除“近期识别记录”：
  - 删除 `clips/faces/train` 下的全部近期识别尝试文件。
  - 保留 `clips/faces` 下的已注册人脸目录、人脸训练图和 `TrackedTarget` 人脸定义。
- 让 `all` 覆盖新增的 `events` 和 `face_attempts`，并保持现有六类媒体的语义不变。
- 重置结果增加 `events` 和 `face_attempts` 两个按类型统计项，并计入总计。
- 前端媒体类型列表增加“追踪目标记录”和“近期人脸识别记录”，确认对话框增加对应风险提示；结果展示沿用现有重置字段。
- 更新 API 请求说明、端点文档、媒体同步文档、OpenAPI、后端单元测试和设置页 E2E。
- 非目标：
  - 不把 `events` 合并进 `recordings`，录制重置仍保留事件行。
  - 不在只选 `events` 时删除核查、录像、预览、导出或已注册人脸。
  - 不在只选 `face_attempts` 时删除已注册人脸、人脸训练图或人脸身份定义。
  - 不新增数据库表或列，不提供自动重置、定时重置或撤销能力。
  - 不改变普通孤立文件同步的语义和安全阈值。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `media-sync`: 扩展重置媒体类型，覆盖浏览页事件记录和人脸近期识别记录，并明确新增类型的删除范围、保留范围和结果统计。

## Impact

- API：`POST /api/media/sync` 的 `media_types` 增加 `events` 和 `face_attempts`；重置结果增加对应字段；端点继续仅限管理员调用，请求校验规则不变。
- Backend：`myVision/util/media.py` 增加事件与近期人脸识别重置函数，扩展 `MediaSyncResults`、总计和 `reset_all_media`；`myVision/api/defs/request/app_body.py` 与 `myVision/api/app.py` 更新类型说明和端点描述。
- Database：仅删除既有记录，不新增表或列。`events` 删除 `Event`、`Timeline`、`TrackedTargetHit` 及向量数据；`face_attempts` 不涉及数据库记录。
- Frontend：`web/src/views/settings/MediaSyncSettingsView.tsx` 增加两个媒体类型和确认提示；`web/src/types/ws.ts` 扩展结果类型；中英文语言文件增加文案。
- Docs/Tests：更新 `docs/docs/configuration/record.md`，重新生成 `docs/static/frigate-api.yaml`，补充后端重置测试、API 测试和设置页 E2E。
- 兼容性：新增字段和媒体类型为增量变更；旧客户端不传新类型时行为不变。
