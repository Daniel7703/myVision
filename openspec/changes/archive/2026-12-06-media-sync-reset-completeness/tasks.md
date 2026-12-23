# Tasks

## 1. 后端重置范围

- [x] 1.1 在 `myVision/util/media.py` 增加 `reset_events()`：读取全部 `Event.id`，分批删除 `Event`、`Timeline`、`TrackedTargetHit`，清理 `CLIPS_DIR` 下的事件快照、清洗快照和车牌裁剪，清理 `THUMB_DIR` 下的事件缩略图，并通过 `Event._meta.database` 删除缩略图和描述向量；验证 `records_deleted` 统计三类关系表行，`files_checked`、`files_deleted` 和 `bytes_reclaimed` 按实际文件统计。
- [x] 1.2 在 `reset_events()` 中保留 `ReviewSegment`、`UserReviewStatus`、`Recordings`、`Previews`、`Export`、`ExportCase`、`FACE_DIR`、`TrackedTarget` 和 `Trigger`；验证只重置 `events` 时这些数据仍然存在。
- [x] 1.3 在 `myVision/util/media.py` 增加 `reset_face_attempts()`：删除 `FACE_DIR/train` 下的全部近期识别尝试文件，保留已注册人脸目录和训练图；验证该类型 `records_deleted=0`、`skipped=0`，且不影响兄弟目录。
- [x] 1.4 扩展 `MediaSyncResults`，增加 `events` 和 `face_attempts` 字段、所有总计属性以及 `to_dict()` 输出；验证普通结果和重置结果的字段、总计及向后兼容键完整。
- [x] 1.5 更新 `reset_all_media()`，让 `all` 覆盖两个新类型，执行顺序为 `event_snapshots`、`event_thumbnails`、`review_thumbnails`、`previews`、`exports`、`recordings`、`events`、`face_attempts`；验证单类型失败不阻止后续类型，且 `all` 的总计包含两个新类型。

## 2. API 与文档

- [x] 2.1 更新 `myVision/api/defs/request/app_body.py` 中 `MediaSyncBody.media_types` 的说明，列出 `events` 和 `face_attempts`；更新 `myVision/api/app.py` 中 `POST /media/sync` 的端点描述，说明事件记录删除浏览页历史、近期人脸识别只删除尝试图并保留已注册人脸。
- [x] 2.2 更新 `docs/docs/configuration/record.md` 的媒体同步章节：介绍八类媒体，补充 `events` 和 `face_attempts` 的删除范围、保留范围和风险提示，更新 `all` 行，并说明事件行由 `events` 删除而 `recordings` 仍然保留事件行。
- [x] 2.3 运行 `python3 generate_api_auth_spec.py` 重新生成 `docs/static/frigate-api.yaml`，再运行 `python3 generate_api_auth_spec.py --check` 验证生成文件已同步。

## 3. 前端

- [x] 3.1 在 `web/src/views/settings/MediaSyncSettingsView.tsx` 的 `MEDIA_TYPES` 中增加 `events` 和 `face_attempts`，补充确认对话框提示：选择 `events` 或 `all` 时说明浏览页事件历史、时间线、目标命中、车牌裁剪和向量数据会被删除；选择 `face_attempts` 或 `all` 时说明只删除近期识别尝试图并保留已注册人脸。
- [x] 3.2 在 `web/src/types/ws.ts` 的 `MediaSyncResults` 中增加 `events?: MediaSyncStats` 和 `face_attempts?: MediaSyncStats`，确认结果渲染自动展示新类型及总计。
- [x] 3.3 在 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 的 `maintenance.sync` 下增加 `events`、`face_attempts`、`resetConfirmEvents` 和 `resetConfirmFaceAttempts`，术语与现有界面一致。
- [x] 3.4 更新 `web/e2e/specs/settings/media-sync-reset.spec.ts`，覆盖新增媒体类型可见、选择后确认提示出现、确认提交的 `media_types` 包含新类型，以及重置结果能展示新类型统计。
- [x] 3.5 运行 `npm run i18n:extract:ci`、`npm run lint` 和 `npm run prettier:write`，确认语言文件、类型和格式检查通过。

## 4. 测试与验证

- [x] 4.1 扩展 `myVision/test/test_media_sync_reset.py`：绑定 `Timeline`、`TrackedTargetHit`，准备事件快照、清洗快照、车牌裁剪、缩略图、时间线、目标命中、核查、录像、导出和人脸目录；覆盖 `reset_events` 的完整删除与保留规则、`reset_face_attempts` 的目录隔离、结果序列化和 `all` 聚合。
- [x] 4.2 扩展 `myVision/test/http_api/test_http_media_sync.py`，覆盖携带 `events`、`face_attempts` 的合法重置请求返回 202，以及既有 422 互斥校验、非管理员拒绝和任务结果字段不回归。
- [x] 4.3 运行聚焦后端测试，例如 `python3 -u -m unittest myVision.test.test_media_sync_reset myVision.test.http_api.test_http_media_sync`，修复失败后运行完整后端测试 `python3 -u -m myVision.test`。
- [x] 4.4 运行 `ruff format --check myVision/`、`ruff check myVision/` 和必要的类型检查，确认后端改动符合项目规范。
- [x] 4.5 在 `web/` 运行 lint、构建和媒体同步 E2E，例如 `npm run lint`、`npm run build` 和 `npx playwright test --config e2e/playwright.config.ts e2e/specs/settings/media-sync-reset.spec.ts`。
- [x] 4.6 运行 `npx --offline --yes --package=@fission-ai/openspec@2.2.0 -- openspec validate media-sync-reset-completeness --strict`，确认规格、设计和任务工件通过校验。
- [x] 4.7 在隔离测试数据上验证：重置 `all` 后浏览页为空、`clips/faces/train` 为空、已注册人脸目录仍存在、录像和核查等未选择数据按规格保留；不要删除用户媒体。

## 5. 交付检查

- [x] 5.1 检查 `git diff --stat` 和变更文件列表，确认只包含本变更相关文件，没有误改 `config/`、用户媒体或无关任务文件。
- [x] 5.2 整理实现结果、测试命令和手动验证结论，提交用户审阅；未经用户明确要求不要提交、推送或归档。
