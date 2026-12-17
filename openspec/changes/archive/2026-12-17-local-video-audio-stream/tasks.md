# Tasks

## 1. 实现本地视频音频流配置

- [x] 1.1 在本地视频摄像头配置生成中写入带音频 go2rtc stream，并复用已有同名 stream。
- [x] 1.2 为本地视频摄像头生成 audio-only RTSP 输入，保留 record/detect loop 输入。
- [x] 1.3 源替换流程同步更新 go2rtc stream 与音频输入，删除流程清理生成 stream。
- [x] 1.4 处理同名用户 stream、安全过滤拒绝与写入失败回滚。

## 2. 测试与文档

- [x] 2.1 更新本地视频单元与 HTTP 测试，覆盖生成、复用、更新、删除和失败清理。
- [x] 2.2 增加 Live 音频与实时字幕时间基准相关的回归验证。
- [x] 2.3 更新 `docs/docs/configuration/local_video.md` 与相关 OpenAPI 描述。
- [x] 2.4 运行相关后端测试、ruff 检查以及前端/E2E 相关回归。
