# Proposal

## Why

本地视频摄像头依靠 `-stream_loop -1` 回绕两段式 concat 播放列表，ffmpeg 在回绕时会停止输出帧，watchdog 终止 ffmpeg 后检测、录像和 Review 全部中断。与此同时，媒体重置会删除所有 Review 记录（包括进行中的记录），但 Review maintainer 仍保留内存中的活动段，并且只在对象数量变化时重新写库，导致重置后可能长时间没有新的 Review 告警。需要同时消除循环卡死风险，并让媒体重置与 Review maintainer 的状态保持一致。

## What Changes

- 移除本地视频摄像头的 `-stream_loop -1` 输入参数，改为生成可长时间播放的有限 concat 播放列表：源视频与 5 秒 gap 重复多次，列表结束由现有 watchdog 重启 ffmpeg。
- 新建本地视频摄像头时，根据探测到的源视频时长和 gap 时长计算重复次数，目标覆盖约 7 天，并设置合理的文件大小/条目数上限。
- 启动时迁移已有本地视频摄像头：仅处理 input path 位于 `/config/.local_video_loop/<camera>/loop.ffconcat` 且 input_args 仍包含 `-stream_loop -1` 的摄像头，更新 input_args 并重写播放列表；迁移幂等，并写入 `config.yml`。其他自定义输入保持不变。
- 媒体重置删除 `review_thumbnails` 对应记录后，通知 Review maintainer；maintainer 清理活动段、pending detections、indefinite events 和分类状态，发送 `review_status` 为 NONE，并请求 dispatcher 删除重置期间可能被重新写回的旧 Review 记录。
- 保持现有删除语义：媒体重置仍删除所有 Review 缩略图、Review 记录和用户 Review 状态，包括进行中的记录，不保留活动段。
- 更新本地视频配置文档、迁移测试、播放列表生成测试和 Review 重置协调测试。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `local-video-camera-source`: 移除 `-stream_loop -1`，改为长播放列表生成与已有摄像头启动迁移。
- `media-sync`: Review 记录重置时同步清理 Review maintainer 的活动段和待处理状态，并处理重置与写库的竞态。

## Impact

- 代码：`myVision/api/local_video.py`、`myVision/util/config.py`、`myVision/util/media.py`、`myVision/review/maintainer.py`、`myVision/comms/` 下的 Review 通信与 dispatcher、相关测试。
- 配置：已有本地视频摄像头的 `input_args` 和播放列表会在启动迁移时更新，写入 `config.yml`。
- 系统：不改变数据库 schema，不改变公开 API 契约；媒体重置仍保持删除全部 Review 记录的行为。
- 文档：`docs/docs/configuration/local_video.md` 需要同步新的播放列表和迁移行为。
