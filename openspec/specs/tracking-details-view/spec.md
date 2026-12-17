# tracking-details-view Specification

## Purpose

定义目标追踪详情中视频与元数据加载的状态机行为，使用户在无录像、请求失败、配置未加载或事件进行中时获得准确、可恢复的反馈，而不是无限加载。

## Requirements

### Requirement: 区分无录像与加载失败状态
事件详情 SHALL 根据 VOD manifest 与播放请求结果区分“时间范围内没有录像”、“录像尚未生成/进行中事件”与“请求或播放失败”。无录像 MUST 显示明确空状态，请求失败 MUST 显示可重试错误状态，不得把网络失败伪装成无录像或永久转圈。

#### Scenario: 时间范围无可用录像
- **WHEN** 事件对应的 VOD manifest 返回无片段或 404 无录像
- **THEN** 视频区域 MUST 显示无录像提示
- **AND** MUST NOT 挂载无效播放器或显示无限加载动画

#### Scenario: manifest 网络或服务失败
- **WHEN** 获取 VOD manifest 因网络错误、5xx 或解析失败而失败
- **THEN** 视频区域 MUST 显示错误状态与重试操作
- **AND** 用户重试 MUST 重新发起请求并恢复正常加载状态

#### Scenario: 进行中事件
- **WHEN** 事件的结束时间尚不存在或录像仍在生成
- **THEN** 页面 MUST 显示明确的进行中/等待说明而非无限 spinner
- **AND** 在可用数据到达后 MUST 自动或经重试展示视频

### Requirement: 配置与时间线请求错误可恢复
追踪详情依赖的配置、时间线和录像列表请求 SHALL 在加载失败时展示可恢复状态，MUST NOT 让整个组件永久停留在 spinner。重试 MUST 触发对应请求重新加载，且部分数据可用时页面 SHOULD 继续展示可用内容。

#### Scenario: 配置请求失败
- **WHEN** 获取 Frigate 配置失败或超时
- **THEN** 页面 MUST 显示配置加载失败提示与重试入口
- **AND** MUST NOT 永久显示全屏 spinner

#### Scenario: 时间线请求失败但视频可用
- **WHEN** 时间线接口失败但 VOD manifest 与录像可用
- **THEN** 视频播放区域 SHOULD 仍可播放
- **AND** 时间线区域 MUST 显示局部错误与重试

### Requirement: 视频加载状态与无障碍反馈
播放器加载指示器 SHALL 仅在播放器实际等待媒体且未处于空/错误状态时显示。加载、无录像、错误和重试控件 MUST 提供可被辅助技术识别的状态文本与操作标签。

#### Scenario: 播放器加载结束
- **WHEN** 视频成功开始播放或发生不可恢复错误
- **THEN** 加载指示器 MUST 被清除
- **AND** 相应状态变化 MUST 可被辅助技术感知

#### Scenario: 重试操作
- **WHEN** 用户激活重试按钮
- **THEN** 页面 MUST 显示进行中的重试反馈
- **AND** 请求结束后 MUST 更新为成功或失败状态
