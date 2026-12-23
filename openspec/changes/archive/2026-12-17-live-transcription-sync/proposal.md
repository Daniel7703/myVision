# Proposal

## Why

Live 实时字幕此前出现字幕内容超过视频进度的问题。虽然已通过将本地视频摄像头音频输入切换到 go2rtc restream 对齐时间基准，但当前实时字幕协议仍只推送无时间戳的累计纯文本，前端直接把最新全文覆盖到画面底部，无法处理 ASR 处理延迟、播放器缓冲、utterance 重置以及不同播放器模式。需要建立可验证的同步协议与显示规则。

## What Changes

- 定义实时字幕消息的结构化协议，包含 utterance 标识、序号、文本更新类型和可用的时间基准信息，同时兼容旧客户端字符串消息。
- 明确累计全文与增量更新的语义、静默/端点重置条件以及空串清理规则，避免长句阈值导致字幕长时间累积和过度超前。
- 前端按视频播放进度和播放器缓冲延迟显示对应的字幕片段，处理乱序、重复、延迟到达和服务重启，覆盖 MSE、WebRTC 与 JSMpeg 无音频场景。
- 增加可配置或可观测的转录窗口、静默检测、端点判定与错误降级，补充单元、集成与 E2E 验证。

## Capabilities

### New Capabilities

- `live-audio-transcription`: 定义实时音频转录消息时序、同步显示、重置与播放器兼容行为。

## Impact

- 后端：`myVision/data_processing/real_time/audio_transcription.py`、`myVision/events/audio.py`、`myVision/comms/dispatcher.py` 或 WS 发布路径。
- 前端：`web/src/views/live/LiveCameraView.tsx`、`web/src/api/ws.ts`、`web/src/components/player/` 播放器时间/延迟接口。
- 测试与文档：转录单元测试、WS 协议测试、Playwright 字幕同步测试及配置文档。
