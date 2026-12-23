# Proposal

## Why

现有媒体同步只删除数据库未引用的孤立文件，并受 50% 安全阈值限制；用户无法主动清空某一类媒体来释放空间或重置测试数据。需要一种明确的重置模式，在删除前展示风险，并按所选媒体类型同时清理文件和数据库引用，避免留下失效记录。

## What Changes

- 在设置 -> 维护 -> 媒体同步的选项区新增“重置模式”开关。开启后“试运行”“强制执行”“详细模式”自动关闭并禁用；关闭重置模式后三者保持关闭，由用户重新开启。
- 重置模式下点击“开始同步”先弹出风险确认对话框，列出所选媒体类型，说明将永久删除文件和对应数据库记录/引用、不可撤销；取消时不得发送请求。
- `POST /api/media/sync` 新增 `reset` 字段。`reset=true` 时跳过孤立文件检查和安全阈值，按 `media_types` 执行彻底重置；与 `dry_run`、`force`、`verbose` 同时为 true 时返回 422。
- 定义各媒体类型的重置范围：
  - `event_snapshots`：删除全部事件快照文件，并把相关事件的 `has_snapshot` 置为 false；保留事件本身。
  - `event_thumbnails`：删除全部事件缩略图文件，并清空事件的 `thumbnail` 字段；保留事件本身。
  - `review_thumbnails`：删除全部核查缩略图文件，并删除全部核查记录及用户核查状态；进行中的核查也一并删除。
  - `previews`：删除全部预览文件及 `Previews` 记录。
  - `exports`：删除全部导出视频和缩略图文件及 `Export` 记录；保留导出案例。
  - `recordings`：删除全部录像文件及 `Recordings` 记录，包括正在写入的录像段；同时将所有事件的 `has_clip` 置为 false。
  - `all`：执行以上全部类型。
- 进行中的导出跳过删除，结果中返回跳过数量；录像和核查记录（包括进行中的项）全部删除。
- 重置任务结果增加重置模式标识、删除文件数、删除记录数、跳过数和释放空间；普通同步的结果与语义保持不变。
- 更新 API 文档和 OpenAPI、补充中英文界面文案、重置删除单测和确认流程 E2E。
- 非目标：不删除事件本身，不删除导出案例，不删除车牌裁剪，不改变普通媒体同步的孤立文件语义，不提供定时或自动重置。

## Capabilities

### New Capabilities

- `media-sync`: 媒体同步的重置模式、风险确认、按类型删除及文件与数据库一致性。

### Modified Capabilities

无。

## Impact

- API：`POST /api/media/sync` 请求体新增 `reset`，任务状态与结果新增重置相关字段；端点继续仅限 admin。
- Backend：`myVision/jobs/media_sync.py`、`myVision/util/media.py`、`myVision/api/defs/request/app_body.py`、`myVision/api/app.py`；新增按类型重置逻辑、录像/核查全量删除和 `has_clip` 清理规则。
- Frontend：`web/src/views/settings/MediaSyncSettingsView.tsx` 增加重置开关、互斥状态、确认对话框和重置结果展示；`web/src/types/ws.ts` 扩展任务结果类型。
- Database：仅删除或清空既有记录/字段，不新增表或列；`ReviewSegment` 及其 `UserReviewStatus` 会随 `review_thumbnails` 重置删除。
- Docs/Tests：更新 `docs/docs/configuration/record.md`，新增后端重置测试、API 校验测试和设置页 E2E；重新生成 `docs/static/frigate-api.yaml`。
