# Proposal

## Why

目标追踪详情此前在无录像事件上无限转圈，因为组件未读取 VOD manifest 错误且只等待播放器 `onPlaying` 清除 loading。当前修复把任意 manifest 错误都当作“找不到此次录制”，无法区分无录像 404 与网络/服务错误，也缺少重试；`config` 加载失败时同样会永久显示 spinner，进行中事件标题区还可能持续显示小 spinner。需要完善错误状态与恢复流程。

## What Changes

- 区分事件无录像、manifest 404、网络错误、解析错误与配置加载失败，分别展示可读状态与重试操作。
- 将追踪详情视频加载状态与 manifest 状态解耦，避免任何请求失败导致永久转圈；对进行中事件展示明确的状态而非无限 spinner。
- 为时间线/记录/配置等 SWR 请求提供错误边界与手动重试能力，保证无障碍状态通知。
- 增加单元/组件测试和 Playwright 覆盖无录像、请求失败重试与配置失败场景。

## Capabilities

### New Capabilities

- `tracking-details-view`: 定义目标追踪详情事件视频、配置、时间线与无录像/错误状态的展示与恢复行为。

## Impact

- 前端：`web/src/components/overlay/detail/TrackingDetails.tsx`、`SearchDetailDialog.tsx`、相关 SWR 配置与 i18n。
- 测试：前端组件/单元测试、Playwright Explore/Review 场景与网络 mock。
- 文档：用户可见错误文案及无障碍说明。
