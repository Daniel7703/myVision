# Design

## Context

`TrackingDetails` 使用多个 SWR 请求：config、timeline、recordings、vodManifest。修复前 `if (!config) return <ActivityIndicator />` 无法处理 config 失败；`noRecording` 只看 manifest 错误与 clips 为空，把网络错误也归为无录像；`isVideoLoading` 仅由播放器 `onPlaying` 清除。需要显式状态机。

## Goals / Non-Goals

**Goals:**

- 每个数据源都有独立加载/成功/失败状态。
- 错误可重试，无录像与错误提示语义清晰。
- 不引入新的全局状态库或破坏现有 DetailStream 上下文。

**Non-Goals:**

- 不实现离线缓存或持久化播放队列。
- 不改变 VOD API 的成功响应结构。
- 不重写整个事件详情 UI。

## Decisions

1. 从 SWR 获取 `isLoading`、`error`、`mutate`，用小型状态派生函数区分 loading/noRecording/networkError；错误码 404 归为无录像，其他归为失败。
2. 将视频区域的加载状态由 manifest 状态与播放器状态共同决定；播放失败回调清 loading 并显示播放器错误。
3. 配置加载失败展示带重试的错误面板；时间线/录像列表错误局部展示，不阻塞视频。
4. 增加 i18n 文案与 aria-live/role=alert 状态。

## Risks / Trade-offs

- SWR 重试/重新验证可能与错误状态互相切换，需要保留上次成功数据避免闪烁。
- 事件进行中时 VOD 未生成可能被误判为无录像，需要结合 `end_time` 和错误码判断。
- 测试需要精确 mock SWR 成功、404、500 和延迟响应。

## Migration Plan

1. 重构数据状态派生与错误视图。
2. 补充文案与可访问性属性。
3. 添加 Playwright 与单元测试覆盖各状态。
