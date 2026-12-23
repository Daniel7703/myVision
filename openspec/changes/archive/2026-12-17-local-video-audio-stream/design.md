# Design

## Context

本地视频摄像头当前由 `myVision/api/local_video.py` 生成单个 FFmpeg loop 输入，roles 包含 `record`、`detect`、`audio`，但不写 `go2rtc` 配置。Live 无同名 stream 时由前端回退到 JSMpeg，JSMpeg 不支持音频且隐藏音频按钮。多个 FFmpeg 进程分别读取同一 loop 文件并从各自启动时刻开始循环，也会让音频事件、字幕和浏览器画面时间基准不一致。

## Goals / Non-Goals

**Goals:**

- 新建本地视频摄像头默认具备可播放音频和实时字幕能力。
- 复用现有 go2rtc 源安全过滤与配置写入机制。
- 更新与删除本地视频源时保持 go2rtc 与摄像头配置一致。
- 保持现有本地视频目录转码、循环间隙与 JSMpeg 回退兼容。

**Non-Goals:**

- 不修改已有用户手工配置的本地视频摄像头。
- 不新增音频转码服务或替换现有 go2rtc/FFmpeg 组件。
- 不实现跨主机媒体流或新的认证机制。

## Decisions

1. 生成 go2rtc stream 时使用受控 loop 文件源并启用 video/audio copy；生成失败时不写入半成品摄像头配置。
2. 仅当不存在同名 stream 时自动写入；同名已存在时复用，避免覆盖用户手工配置。
3. 将 audio role 放入单独的 RTSP 输入，`record` 与 `detect` 仍读取 loop 输入，使 Live 与音频检测共享同一实时 restream。
4. 删除摄像头时仅清理带管理标记或由创建流程生成的 stream，用户自定义 stream 不删除。

## Risks / Trade-offs

- 若 go2rtc 源按需启动，需要 audio consumer 持续连接以保持 stream 运行；启动时序需验证避免音频输入反复重连。
- 本地视频流程开始写 go2rtc 后，现有断言“不写 go2rtc”的测试需要更新，历史上手工添加 stream 的配置需要迁移说明。
- 生成 exec 或 ffmpeg 源时需要遵守生产环境的安全过滤，避免放宽任意命令执行权限。

## Migration Plan

1. 实现配置生成与清理逻辑，保留已有同名 stream 的兼容分支。
2. 更新文档和本地开发配置说明。
3. 增加创建、更新、删除及冲突场景测试，再运行本地视频与 go2rtc 相关回归。
