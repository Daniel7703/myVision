# Design

## Context

请先阅读 `proposal.md` 的 Why。当前本地视频摄像头使用两段式 concat 播放列表和 `-stream_loop -1`，ffmpeg 在回绕时停止输出帧，watchdog 随后终止 ffmpeg，检测、录像和 Review 一起中断。Review 侧还有独立的状态问题：媒体重置删除全部 Review 记录后，maintainer 仍保留内存中的活动段，并且只在对象数量变化时重新写库，旧段可能在重置后长期缺失。

配置加载入口 `FrigateConfig.load()` 在解析前调用 `migrate_frigate_config()`，因此已有摄像头的 `input_args` 和播放列表可以在任何 capture 启动前完成迁移。Review maintainer 运行在独立进程，通过 ZMQ pub/sub 接收检测和 fast triage，通过 `InterProcessRequestor` 向 dispatcher 发送数据库写入请求。

## Goals / Non-Goals

**Goals:**

- 新建和已有的本地视频摄像头都不再使用 `-stream_loop -1`。
- 生成有限但足够长的播放列表，降低 EOF 重启频率，并让现有 watchdog 可以接管列表结束后的恢复。
- 启动迁移幂等，只处理由本地视频向导管理的 input。
- 媒体重置删除 Review 记录后，maintainer 清除内存活动段和待处理状态，旧记录不会在重置后被写回。
- 重置完成后新建的 Review 段不受影响。

**Non-Goals:**

- 不改变 Review 严重级别规则、事件生成规则或 UI 布局。
- 不改变数据库 schema，不改变公开 API 契约。
- 不处理非本地视频摄像头的自定义 ffmpeg 输入。
- 不解决 `CameraMaintainer` 对已退出 capture 进程的兜底重启问题；本次依赖现有 `CameraWatchdog` 对 ffmpeg EOF 的恢复。
- 不为任意自定义播放列表做通用重写。

## Decisions

### 1. 使用有限长播放列表并移除 `-stream_loop -1`

输入参数改为 `-f concat -safe 0 -re`。播放列表由「源视频 + 5 秒 gap」重复多组组成，列表 EOF 后 `capture_frames` 退出，现有 `CameraWatchdog` 在 `ffmpeg.retry_interval` 后调用 `reset_capture_thread()` 重启 ffmpeg。

新建摄像头按探测到的源时长计算重复次数：

- `cycle = source_duration + 5` 秒；
- `target = 7 天`；
- `repetitions = clamp(ceil(target / cycle), 1, 100000)`；
- 源时长缺失或不可用时使用固定 5000 次。

迁移场景没有探测元数据，使用固定 5000 次，并只重写标准的两条目播放列表；其他结构保持原样。这样既避免 `-stream_loop` 的回绕卡死，又避免生成无限增长或过大的文件。

备选方案：

- 保留 `-stream_loop -1` 但重复播放列表条目：外层回绕仍会走到同样的 seek 路径，不能根治。
- 使用 FIFO 或后台进程持续写入 concat 输入：需要额外生命周期管理，故障面更大。
- 嵌套 concat 播放列表：ffmpeg concat demuxer 不支持嵌套引用。

### 2. 抽出共享的本地视频循环工具

新增 `myVision/util/local_video_loop.py`，集中存放：

- `LOCAL_VIDEO_LOOP_INPUT_ARGS = "-f concat -safe 0 -re"`；
- `LOCAL_VIDEO_GAP_SECONDS = 5`；
- 目标时长、重复次数上限、迁移固定次数；
- 重复次数计算、播放列表写入、标准播放列表识别与扩展、受管路径判断。

`myVision/api/local_video.py` 和 `myVision/util/config.py` 共用该模块，避免创建路径和迁移路径的常量漂移。`myVision/api/local_video.py` 继续导出同名常量，保持现有测试和调用方的导入路径可用。

### 3. 在 `migrate_frigate_config()` 中完成启动迁移

迁移逻辑放在 `migrate_frigate_config()` 的版本迁移之后、函数返回之前，并新增 `needs_local_video_migration` 判断，确保配置版本已经是最新时也不会被提前 return 跳过。

识别条件：

- 摄像头存在 `ffmpeg.inputs[*].path == /config/.local_video_loop/<camera>/loop.ffconcat`；
- 对应 `input_args` 包含 `-stream_loop`。

处理方式：

- 仅移除 `-stream_loop` 及其值，保留其他参数；
- 如果播放列表存在且恰好包含两条 `file` 记录，则以固定 5000 次重复重写，使用同目录临时文件加原子替换；
- 如果播放列表缺失、不可读或不是标准两条目结构，记录警告，保留原文件，但仍移除 `-stream_loop`；
- 迁移完成后通过现有 `_write_config()` 原子写入 `config.yml`。

不调用 `apply_config_set()`，因为它绑定 FastAPI Request 和运行时配置交换，启动迁移阶段没有这些上下文。迁移条件在参数移除后自然不再满足，重复启动不会再次扩展播放列表。

### 4. 用专用 pub/sub 通道协调 Review 重置

在 `myVision/comms/review_updater.py` 增加：

- `ReviewResetPublisher`，topic base 为 `review_reset/`；
- `ReviewResetSubscriber`，由 maintainer 在 `run()` 循环顶部以非阻塞方式轮询。

`reset_review_thumbnails()` 在 Review 记录和用户状态删除提交后，发布 `{"review_ids": [...]}`。发布失败只记录警告，不把媒体重置报告为失败；缩略图文件删除在发布之后继续执行。

maintainer 收到消息后：

- 清除所有 `active_review_segments`；
- 清除 `indefinite_events` 和 `recent_classification_state_changes`；
- 对存在活动段的摄像头发送 `<camera>/review_status` 为 `NONE`；
- 将消息中的旧 ID 与内存中活动段 ID 合并，发送新的 `DELETE_REVIEW_SEGMENTS` 请求给 dispatcher。

dispatcher 新增幂等删除处理器，删除对应 `ReviewSegment` 和 `UserReviewStatus` 行。不使用 `forcibly_end_segment()`，因为它会写回 `end_time`，可能在重置后重新创建旧记录。现有 `CLEAR_ONGOING_REVIEW_SEGMENTS` 继续只用于启动时结束遗留的开放记录。

竞态处理：

- 重置先删除全部记录，再发布消息。重置前已存在的 ID 都会进入消息。
- 重置删除后、消息处理前被 maintainer 写回的旧 ID，会由 `DELETE_REVIEW_SEGMENTS` 再删除一次。
- maintainer 处理消息时先清空活动段，之后的检测会创建新 ID；新 ID 不在删除列表中，因此重置后的新 Review 会保留。

备选方案：

- 复用 `CLEAR_ONGOING_REVIEW_SEGMENTS`：它只把开放记录设为结束，不删除，也不通知 maintainer。
- 让媒体重置直接调用 `/reviews/delete`：该路径依赖 FastAPI/Web 上下文，且不能清理维护器内存状态。
- 让 maintainer 周期性 upsert 活动段：会增加持续数据库写入，且不能保证重置后旧段立即消失。

### 5. 测试与文档

- 更新播放列表生成测试，断言新输入参数、重复次数和多组条目。
- 增加配置迁移测试：旧参数被移除、标准列表被扩展、第二次迁移不重复、非本地视频输入不变、缺失或异常播放列表只移除参数。
- 增加 Review 重置测试：发布旧 ID、maintainer 清理状态并发送 NONE/删除请求、dispatcher 删除旧行、重置后新 ID 保留。
- 更新 `docs/docs/configuration/local_video.md`，说明有限长播放列表、7 天目标、迁移行为和 EOF 后 watchdog 重启。

## Risks / Trade-offs

- **播放列表变大**：新建摄像头最多 100000 组，最坏约 20 万行、十几 MB。 → 用上限约束，迁移固定 5000 组，且只扩展标准两条目列表。
- **EOF 重启间隙**：有限列表最终会结束，watchdog 重启 ffmpeg 期间会有短暂无帧。 → 目标覆盖 7 天，迁移覆盖至少数十小时；重启间隔远大于原来的 40 秒级故障。
- **capture 进程整体退出**：现有 `CameraWatchdog` 只能重启 ffmpeg，不能重启已退出的 capture 进程。 → 本次不扩大 `CameraMaintainer` 职责，保留为后续独立问题；长列表已显著降低触发概率。
- **迁移写配置失败**：配置可能只读。 → `migrate_frigate_config()` 已有写权限检查并记录错误；播放列表即使已扩展，旧参数保留时仍可运行，下次启动可重试。
- **重置通知丢失**：pub/sub 是尽力而为。 → 重置先完成数据库删除；如果 maintainer 未运行，下次启动不会恢复旧活动段；如果正在运行，subscriber 已连接。发布失败会记录警告。
- **重置后旧检测回流**：maintainer 清空后仍可能处理重置前排队的检测并创建新段。 → 新段使用新 ID，符合「重置后新建段保留」的语义；不额外丢弃检测队列。

## Migration Plan

1. 部署代码并重启 Frigate。
2. 启动时 `migrate_frigate_config()` 检测旧本地视频摄像头，重写播放列表并更新 `config.yml`，然后 `FrigateConfig.load()` 解析新配置。
3. 新 capture 使用 `-f concat -safe 0 -re` 和长播放列表启动；旧摄像头的配置迁移在 capture 启动前完成。
4. 回滚时恢复 `backup_config.yaml` 中的 `input_args` 即可；已扩展的播放列表在旧参数下仍可播放，只是外层仍使用 `-stream_loop -1`。
5. Review 重置协调为运行时行为，无数据库迁移。部署后新的媒体重置任务会发布重置消息；旧版本 maintainer 不会订阅该消息，但升级重启后不会保留旧活动段。

## Implementation Verification

- 2026-12-07：使用临时配置文件与临时标准播放列表连续调用 `migrate_frigate_config()` 两次。首次运行移除了 `-stream_loop` 及其值，将输入参数改为 `-f concat -safe 0 -re`，把播放列表扩展为 5000 组源视频和 gap，并写入 `backup_config.yaml`。第二次运行后配置文件和播放列表内容与首次运行完全一致。
- 2026-12-07：在 bwrap 沙箱中提供容器路径 `/config`、`/media/frigate`、`/labelmap.txt`、`vainfo` 和 `sqlite-vec`，运行 `.venv/bin/python -u -m myVision.test`。20 个分组共 3556 个测试全部通过。直接在主机的相同测试中，缺少 `vainfo`、`sqlite-vec` 和可写容器路径会导致 4 个测试失败；这些用例在未修改的基线提交上同样失败，与本次变更无关。

## Open Questions

无。
