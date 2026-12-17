# live-audio-transcription Specification

## Purpose

定义摄像头实时音频转写在采集、服务端发布和浏览器视频播放之间的时序与显示契约，确保字幕与实际播放进度同步，并在不同播放器和网络条件下保持可恢复与可诊断。

## Requirements

### Requirement: 实时字幕消息带标识与时序信息
实时转录更新 SHALL 携带 utterance 标识、单调递增序号以及可用于对齐播放的时间或状态信息。消息 MUST 区分增量文本、累计文本、utterance 结束和清空事件；旧客户端 MUST 仍能接收并显示兼容的纯文本内容，或服务端 MUST 提供明确的协议版本协商与回退。

#### Scenario: 同一 utterance 多次更新
- **WHEN** 服务端对同一段语音依次产生多次转写结果
- **THEN** 每条消息 MUST 携带同一 utterance 标识与递增序号
- **AND** 客户端 MUST 能按序号丢弃重复或过期消息

#### Scenario: utterance 结束与清空
- **WHEN** 语音停顿达到结束条件或摄像头停止实时转录
- **THEN** 服务端 MUST 发送 utterance 结束或清空状态
- **AND** 客户端 MUST 在对应状态后移除旧字幕且不会残留旧文本

### Requirement: 字幕显示与视频播放进度同步
Live 页面 SHALL 根据当前视频播放进度与播放缓冲延迟选择要显示的字幕内容，MUST NOT 无条件立即展示尚未到达当前播放时间的累计全文。前端 SHOULD 使用消息时间戳或音频时间戳与播放器时间建立映射，并在 MSE/WebRTC 存在缓冲或重新连接时保持同步；JSMpeg 无音频时 MUST 不显示实时音频字幕或给出明确不可用状态。

#### Scenario: 字幕到达早于视频播放
- **WHEN** 服务端转写结果早于浏览器视频当前播放位置对应的音频内容到达
- **THEN** 前端 MUST 将字幕按时间排序并在对应播放进度到达时显示
- **AND** 字幕 MUST NOT 自动显示整个后续 utterance 的全部未来内容

#### Scenario: 播放器重新缓冲或重连
- **WHEN** 播放器暂停、缓冲或重新建立 MSE/WebRTC 连接导致播放时间跳变
- **THEN** 前端 MUST 重新计算字幕队列与当前播放时间的对齐关系
- **AND** 过期字幕 MUST 被清理，避免与新进度错位

#### Scenario: 不支持音频的播放器
- **WHEN** Live 摄像头使用无音频的 JSMpeg 播放器
- **THEN** 页面 MUST NOT 显示无法对应的实时音频字幕
- **AND** 应提供明确的状态说明或隐藏字幕入口

### Requirement: 转录窗口、端点与失败降级
实时转写的音频窗口、静默阈值和 utterance endpoint 判定 SHALL 具有明确且可测试的语义，避免长时间累积导致字幕持续增长。云端转写发生超时、限流或格式错误时，系统 MUST 记录可诊断错误且不阻塞音频管线，并 MUST 丢弃或重置失效的 utterance 状态。

#### Scenario: 长时间连续语音
- **WHEN** 连续语音超过当前端点长度阈值但仍未出现停顿
- **THEN** 服务端 MUST 通过稳定分句或最大时长规则结束旧 utterance 并开始新 utterance
- **AND** 前端 MUST 只显示当前播放进度附近的片段

#### Scenario: 云端转写失败
- **WHEN** 云端转写请求超时或返回错误
- **THEN** 系统 MUST 记录不含敏感凭据的错误日志
- **AND** 音频管线 MUST 保持运行并在后续窗口继续尝试转写
