# Proposal

## Why

本地视频摄像头创建流程目前只写入摄像头配置，不创建带音频的 go2rtc stream，且 Live 回退到不支持音频的 JSMpeg 播放器。用户创建本地视频摄像头后默认听不到声音，也无法使用实时音频转录，只能手工修改 `go2rtc.streams` 并拆分音频输入。实际排查 police1/police2 时已经验证，带音频 go2rtc 流与 audio-only restream 可以让 Live、Review 与实时字幕使用同一时间基准。

## What Changes

- 本地视频摄像头创建时自动生成或复用同名 go2rtc stream，保留源视频音频，并安全处理已有同名 stream 与不安全源过滤。
- 本地视频摄像头的配置同时生成 audio-only FFmpeg 输入，使用同名 go2rtc RTSP restream，确保音频检测与 Live 画面同步，避免多个进程各自循环导致字幕和声音漂移。
- 本地视频源替换时更新 go2rtc stream 与音频输入；删除摄像头时清理生成的 go2rtc stream 和 loop 文件。
- 更新本地视频文档与 OpenAPI 说明，明确 Live 音频、转写和 JSMpeg 回退行为。
- 增加配置、restream、清理和文档一致性测试。

## Capabilities

### Modified Capabilities

- `local-video-camera-source`: 扩展本地视频摄像头创建、更新、删除与 Live 行为，默认生成带音频的 go2rtc stream 与 audio-only restream。

## Impact

- 后端：`myVision/api/local_video.py`、`myVision/config/config.py`、配置写入和删除清理路径。
- 前端：本地视频向导仍可复用现有 Live 播放器，无需破坏 JSMpeg 回退；音频输出按钮在 Restream 模式可用。
- 文档与测试：`docs/docs/configuration/local_video.md`、`myVision/test/test_local_video.py`、`myVision/test/http_api/test_http_local_video.py` 以及相关 E2E 配置 fixture。
