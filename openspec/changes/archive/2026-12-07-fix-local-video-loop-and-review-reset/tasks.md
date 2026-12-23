# Tasks

## 1. 共享循环工具与新建摄像头

- [x] 1.1 新建 `myVision/util/local_video_loop.py`，实现 `-f concat -safe 0 -re` 输入参数、5 秒 gap、7 天目标时长、100000 组上限、迁移固定 5000 组、重复次数计算、标准播放列表识别与扩展、受管路径判断；运行 `python3 -c "from myVision.util.local_video_loop import calculate_loop_repetitions; assert calculate_loop_repetitions(22.2) > 1; assert calculate_loop_repetitions(None) == 5000"` 验证模块可导入且关键分支可用。
- [x] 1.2 为 `myVision/util/local_video_loop.py` 增加单元测试，覆盖正常时长、缺失时长回退、上限截断、标准两条目扩展、非标准列表拒绝和受管路径匹配；运行 `python3 -u -m unittest myVision.test.test_local_video_loop` 并确认通过。
- [x] 1.3 修改 `myVision/api/local_video.py` 使用共享模块，`build_camera_config()` 使用新输入参数，`_write_loop_playlist()` 写入计算后的重复条目，`prepare_local_video_loop()` 传入探测到的源时长，同时保留原有常量导出；更新 `myVision/test/test_local_video.py` 和 `myVision/test/http_api/test_http_local_video.py` 中断言旧参数和两条目播放列表的用例；运行 `python3 -u -m unittest myVision.test.test_local_video myVision.test.http_api.test_http_local_video` 并确认通过。
- [x] 1.4 更新 `docs/docs/configuration/local_video.md`，说明新建摄像头使用有限长播放列表、约 7 天覆盖目标以及列表结束后由 watchdog 重启 ffmpeg；人工核对文档不再指导使用 `-stream_loop -1`。

## 2. 已有本地视频摄像头启动迁移

- [x] 2.1 在 `myVision/util/config.py` 增加 `needs_local_video_migration` 判断和迁移逻辑，将其纳入 `migrate_frigate_config()` 的早退条件，在版本迁移之后识别受管路径且包含 `-stream_loop` 的输入，移除该参数及其值，扩展标准两条目播放列表，并通过 `_write_config()` 原子写入配置；运行 `python3 -u -m unittest myVision.test.test_config_migration` 验证现有迁移用例不回归。
- [x] 2.2 在 `myVision/test/test_config_migration.py` 增加迁移用例，覆盖旧参数被移除、标准列表扩展为 5000 组、第二次运行不重复扩展、非本地视频输入保持不变、播放列表缺失或结构异常时仅移除参数并记录警告；运行 `python3 -u -m unittest myVision.test.test_config_migration` 并确认新增用例通过。
- [x] 2.3 在 `docs/docs/configuration/local_video.md` 增加已有摄像头启动迁移说明、幂等行为和回滚方式；人工核对文档中的迁移路径、`backup_config.yaml` 回滚说明与实际实现一致。

## 3. Review 重置发布与数据库删除

- [x] 3.1 在 `myVision/comms/review_updater.py` 增加 `ReviewResetPublisher` 和 `ReviewResetSubscriber`，topic base 使用 `review_reset/`；在 `myVision/const.py` 增加 `DELETE_REVIEW_SEGMENTS`；在 `myVision/comms/dispatcher.py` 增加幂等处理器，按 ID 删除 `ReviewSegment` 和 `UserReviewStatus`；运行 `python3 -c "from myVision.comms.review_updater import ReviewResetPublisher, ReviewResetSubscriber"` 验证导入和主题命名可用。
- [x] 3.2 增加 comms 与 dispatcher 单元测试，覆盖发布载荷、订阅端接收、空 ID 列表、重复删除和用户 Review 状态删除；运行 `python3 -u -m unittest myVision.test.test_review_reset` 并确认通过。
- [x] 3.3 修改 `myVision/util/media.py` 的 `reset_review_thumbnails()`，在 Review 记录和用户状态删除提交后发布旧 Review ID，发布失败只记录警告并继续删除缩略图文件；更新 `myVision/test/test_media_sync_reset.py` 覆盖发布载荷、发布失败不阻断和活动 Review 记录删除；运行 `python3 -u -m unittest myVision.test.test_media_sync_reset` 并确认通过。

## 4. Review maintainer 状态清理

- [x] 4.1 修改 `myVision/review/maintainer.py`，订阅并非阻塞轮询 `ReviewResetSubscriber`，收到重置消息后清空 `active_review_segments`、`indefinite_events`、`recent_classification_state_changes` 和相关 `pending_detections`，对存在活动段的摄像头发送 `review_status` 为 `NONE`，并将消息中的旧 ID 与内存活动段 ID 合并后发送 `DELETE_REVIEW_SEGMENTS` 请求；在 `run()` 清理阶段关闭新订阅器；运行现有 Review 测试验证启动和事件流程不回归。
- [x] 4.2 在 `myVision/test/test_review_reset.py` 或现有 Review 测试中增加 maintainer 用例，覆盖存在活动段、无活动段、重置与写回竞态、旧 ID 被再次删除、重置后新 ID 保留、内存状态清空和 `review_status` 通知；更新 `myVision/test/test_review_flow.py`、`myVision/test/test_review_classification_state.py`、`myVision/test/test_review_person_state.py` 中受新订阅器影响的 mock；运行 `python3 -u -m unittest myVision.test.test_review_flow myVision.test.test_review_classification_state myVision.test.test_review_person_state myVision.test.test_review_reset` 并确认通过。

## 5. 集成与回归验证

- [x] 5.1 运行受影响测试模块：`python3 -u -m unittest myVision.test.test_local_video_loop myVision.test.test_local_video myVision.test.http_api.test_http_local_video myVision.test.test_config_migration myVision.test.test_review_reset myVision.test.test_media_sync_reset myVision.test.test_review_flow myVision.test.test_review_classification_state myVision.test.test_review_person_state`，确认全部通过。
- [x] 5.2 运行完整后端测试 `python3 -u -m myVision.test`，确认没有新增回归。
- [x] 5.3 运行 `ruff format --check myVision/` 和 `ruff check myVision/`，修复本次改动引入的格式或静态检查问题并确认通过。
- [x] 5.4 使用临时配置文件和临时播放列表执行一次端到端迁移检查，连续调用 `migrate_frigate_config()` 两次，断言配置中不再包含 `-stream_loop`、标准播放列表已扩展且第二次调用不再改变文件；将检查结果记录到实现说明中。
- [x] 5.5 检查 `docs/docs/configuration/local_video.md` 中剩余 `stream_loop` 提及仅用于迁移或历史说明，不再包含指导用户使用 `-stream_loop -1` 的配置示例。

## Workflow follow-up

- 实现和验证完成后，按项目评审要求归档变更。
- 归档前运行 `npx --no-install openspec validate fix-local-video-loop-and-review-reset --type change` 并确认变更有效。
