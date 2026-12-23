# Tasks

## 1. API 契约与任务管道

- [x] 1.1 在 `MediaSyncBody` 中增加 `reset: bool = False`，用 Pydantic 模型验证器拒绝 `reset=true` 与 `dry_run`、`force`、`verbose` 任一为 true 的组合；验证新增 API 测试覆盖冲突返回 422、合法请求返回 202 且任务状态包含 `reset=true`、非管理员请求被拒绝。
- [x] 1.2 在 `MediaSyncJob` 中增加 `reset` 字段，更新 `start_media_sync_job` 和 `MediaSyncRunner` 传递并记录该字段；验证 `job.to_dict()` 和 WebSocket 广播载荷包含 `reset`，普通任务的默认值仍为 false。
- [x] 1.3 更新 `POST /media/sync` 的端点描述和响应说明，明确重置模式跳过孤立文件检查与安全阈值、需要显式三个 false 选项；运行 `python3 generate_api_auth_spec.py` 重新生成 OpenAPI，再用 `python3 generate_api_auth_spec.py --check` 验证已同步。

## 2. 重置结果模型与公共工具

- [x] 2.1 扩展 `SyncResult`，增加 `files_deleted`、`records_deleted`、`skipped`，并让 `to_dict()` 同时保留原有孤立文件字段；验证普通同步结果的新字段为 0，重置结果字段可正确序列化。
- [x] 2.2 扩展 `MediaSyncResults`，增加顶层 `reset`、三个总计属性及对应 `to_dict()` 字段；验证普通与重置两种结果的每类型字段、总计字段和向后兼容键均存在。
- [x] 2.3 在 `myVision/util/media.py` 增加重置公共辅助函数：候选文件收集、缺失文件容错删除、按 1000 行分批删除、字节统计，以及录像活动保护判断；验证单元测试覆盖缺失文件、删除失败继续处理和 30 秒活动窗口边界。

## 3. 按类型重置后端

- [x] 3.1 实现事件快照重置：扫描并删除全部快照文件，将相关事件 `has_snapshot` 置为 false，保留事件；验证测试覆盖文件删除、字段更新、事件保留和计数。
- [x] 3.2 实现事件缩略图重置：删除 `THUMB_DIR` 下全部事件缩略图文件，清空非空 `Event.thumbnail`，保留事件；验证文件与内嵌缩略图两种来源都会被清理，事件仍可查询。
- [x] 3.3 实现核查缩略图重置：删除已完成核查的缩略图文件、`ReviewSegment` 行和 `UserReviewStatus` 行，保留未结束核查；验证测试覆盖未结束记录跳过、用户状态级联删除和 `skipped` 计数。
- [x] 3.4 实现预览和导出重置：删除全部预览文件与 `Previews` 行；删除已结束导出的视频、缩略图与 `Export` 行，保留 `ExportCase`，跳过 `in_progress=true` 的导出；验证测试覆盖进行中导出保护、案例保留和文件/记录计数。
- [x] 3.5 实现录像重置：删除已完成录像文件与 `Recordings` 行，跳过活动保护窗口内的文件和记录，保留录像目录并清理空目录；验证测试覆盖活跃文件保留、旧文件删除、数据库记录删除和目录可继续写入。
- [x] 3.6 实现 `reset_all_media(media_types)` 与 `sync_all_media(..., reset=True)` 分支，确保 `all` 覆盖六种类型、单类型失败不阻止其他类型；验证测试覆盖 `all` 聚合结果、部分失败继续处理和普通同步分支不受影响。
- [x] 3.7 更新 `docs/docs/configuration/record.md` 的媒体同步章节，记录重置模式、完整请求示例、各类型删除范围、核查历史删除、活动媒体跳过和结果字段；在隔离测试数据上按文档示例发起一次请求，验证示例字段与实现一致。

## 4. 前端重置模式与风险确认

- [x] 4.1 在试运行、强制执行、详细模式所在选项区增加 `resetMode` 状态和开关；开启时关闭并禁用试运行、强制执行、详细模式，关闭后三者保持关闭并恢复可操作，任务运行期间重置开关不可操作；补齐重置开关和风险提示的中英文文案，验证 lint 和 `npm run i18n:extract:ci` 通过。
- [x] 4.2 增加重置风险确认对话框，列出所选媒体类型，说明文件和数据库记录/引用将被永久删除且不可撤销；选择 `review_thumbnails` 或 `all` 时明确提示核查记录及用户核查状态会被删除；取消不发送请求，确认提交 `reset=true` 与三个 false 选项及原媒体类型；补齐对话框文案，验证 E2E 覆盖开关互斥、取消和确认 payload。
- [x] 4.3 扩展 `MediaSyncResults`、`Job` 和 `MediaSyncStats` 类型，按任务级 `reset` 分支展示“已删除文件”“已删除记录”“已跳过”“释放空间”，普通结果保持原孤立文件标签；补齐重置结果文案，验证 E2E 覆盖重置结果与普通结果的差异化展示。
- [x] 4.4 复核中英文重置文案的术语、标点和换行，运行 `npm run i18n:extract:ci` 验证语言文件与源码完全同步。

## 5. 集成与回归验证

- [x] 5.1 运行重置后端聚焦测试和现有媒体同步相关测试，确认六种类型、活动保护、API 校验和普通同步回归全部通过。
- [x] 5.2 在项目根目录运行后端完整测试套件，验证新增重置逻辑未破坏其他模块。
- [x] 5.3 在 `web/` 运行 lint、构建和完整 E2E，验证重置确认流程及现有设置页无回归。
- [x] 5.4 运行 `python3 generate_api_auth_spec.py --check`、`npx --no-install openspec validate "media-sync-reset-mode" --type change` 和 `git diff --stat` 范围检查，确认 OpenAPI、规格和变更范围一致。

## 6. 重置范围扩展：录像与核查全量删除

- [x] 6.1 修改 `reset_review_thumbnails`，删除全部核查缩略图、`ReviewSegment` 和 `UserReviewStatus`，不再保留未结束核查；更新测试覆盖进行中核查也被删除且 `skipped=0`。
- [x] 6.2 修改 `reset_recordings`，删除全部录像文件与 `Recordings` 行，不再使用 30 秒活动保护；在同一数据库事务中将全部 `Event.has_clip` 置为 false；更新测试覆盖进行中录像删除、`has_clip` 清理和空目录清理。
- [x] 6.3 更新 `docs/docs/configuration/record.md` 和前端中英文重置提示/确认对话框，说明进行中的录像和核查也会立即删除；保留进行中导出跳过说明；运行 Prettier、lint、i18n extract 和媒体同步 E2E。
- [x] 6.4 更新受影响的端点说明和 OpenAPI，运行聚焦后端测试、完整后端测试、E2E、`generate_api_auth_spec.py --check`、OpenSpec validate 和 `git diff --stat` 范围检查。
- [x] 6.5 重启本地开发后端以加载新代码，确认新任务结果包含 `reset` 字段，并在隔离测试数据上验证录像/核查全量删除和 `has_clip` 清理；不要在未确认的情况下删除用户媒体。

## Workflow follow-up

- 实现完成后先提交用户审阅，不要自动归档、提交或推送。
- 归档前确认用户已接受 `review_thumbnails` 会删除全部核查记录及用户核查状态，以及录像重置会删除进行中录像并清空 `Event.has_clip`。
