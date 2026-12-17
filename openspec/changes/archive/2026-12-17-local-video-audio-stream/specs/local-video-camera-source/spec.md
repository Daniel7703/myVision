# Spec Delta

## ADDED Requirements

### Requirement: 本地视频摄像头默认生成带音频 go2rtc 流

本地视频摄像头创建流程 SHALL 为新建的本地视频摄像头写入同名 go2rtc stream，并将源视频与音频提供给 Live 和音频处理链路。生成的源 MUST 保留音频轨道，MUST 使用受控的本地 loop 播放列表，且 MUST 遵守 go2rtc 源安全过滤规则。若配置中已存在同名且可用的 go2rtc stream，流程 MUST 复用它而不得覆盖用户自定义源。

#### Scenario: 新建本地视频摄像头

- **WHEN** 管理员通过本地视频向导创建一个单文件或目录本地视频摄像头
- **THEN** 生成的摄像头配置 MUST 包含指向该摄像头同名 go2rtc stream 的 audio-only 输入
- **AND** 摄像头对应的 go2rtc stream MUST 包含视频与音频源并可从本机 RTSP 访问

#### Scenario: 已存在同名 go2rtc stream

- **WHEN** 管理员创建本地视频摄像头且配置中已有同名可用 go2rtc stream
- **THEN** 系统 MUST 复用已有 stream
- **AND** MUST NOT 覆盖用户已有的 go2rtc stream 配置

#### Scenario: 源不符合安全约束

- **WHEN** 生成的本地视频源或 loop 路径不满足 go2rtc 源安全过滤规则
- **THEN** 创建流程 MUST 拒绝写入并返回可读错误
- **AND** MUST NOT 留下未清理的 loop 文件或半成品配置

### Requirement: 本地视频实时音频与时间基准一致

本地视频摄像头的音频处理输入 SHALL 使用与 Live 相同的实时 go2rtc restream，而不是独立读取本地循环文件。摄像头配置 MUST 保留 record 与 detect 的 loop 输入，并增加仅承担 audio 角色的 RTSP 输入。Live 页面在有 go2rtc stream 时 MUST 使用支持音频的播放器并允许用户开启音频输出。

#### Scenario: Live 预览开启声音

- **WHEN** 用户打开本地视频摄像头 Live 页面并开启音频
- **THEN** 播放器 MUST 从同名 go2rtc stream 播放带音频的视频
- **AND** 页面 MUST 显示音频开关或静音切换控件

#### Scenario: 实时字幕与视频进度一致

- **WHEN** 本地视频摄像头开启实时音频转录
- **THEN** 音频检测与字幕 MUST 消费与 Live 画面相同的 go2rtc 实时时间基准
- **AND** 字幕内容 MUST NOT 因多个进程独立循环而大幅领先或偏离视频进度

### Requirement: 本地视频源更新与删除清理音频流

更新本地视频摄像头源时，系统 SHALL 同步更新生成的 go2rtc stream 和 audio-only 输入；删除摄像头时 MUST 清理其生成的 go2rtc stream 与循环产物，不得删除用户自行配置且非本流程管理的 stream。清理失败 MUST 记录可诊断日志且不得破坏摄像头配置写入。

#### Scenario: 替换本地视频源

- **WHEN** 管理员将本地视频摄像头替换为另一个同类型源
- **THEN** 生成的 go2rtc stream 与音频输入 MUST 指向新源
- **AND** 原有 loop 产物 MUST 被清理或回滚

#### Scenario: 删除本地视频摄像头

- **WHEN** 管理员删除由本地视频流程创建的摄像头
- **THEN** 系统 MUST 删除该摄像头对应的生成 stream 与 loop 目录
- **AND** 用户自行创建的同名 stream MUST 保持不变或给出明确冲突处理结果
