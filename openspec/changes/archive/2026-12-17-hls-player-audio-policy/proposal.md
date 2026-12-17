# Proposal

## Why

Review/事件视频此前默认静音，修复时将全局 `hlsPlayerMuted` 默认值从 true 改为 false，使用户打开事件视频可以直接听到声音。但该偏好全局持久化，会影响所有 HLS 播放器；浏览器自动播放策略也可能阻止非静音自动播放，已有持久化 true 的用户仍然静音，且不同场景（预览/事件/直播回放）可能需要不同默认策略。

## What Changes

- 为 HLS 播放器定义场景化音频策略：事件/Review 回放默认尝试有声，若浏览器因自动播放策略拒绝则临时静音并显示明确提示或控件，保留用户显式静音偏好。
- 处理旧版本持久化 `hlsPlayerMuted=true` 的迁移或提示，确保升级后不会静默卡在旧默认值。
- 明确临时静音、用户持久化静音与播放失败重试的状态优先级，避免 `onVolumeChange`/播放器事件互相覆盖。
- 添加播放器策略单元测试和 Playwright 覆盖自动播放限制、用户静音与场景切换。

## Capabilities

### New Capabilities

- `hls-playback-audio`: 定义 HLS 播放器音频默认策略、自动播放降级、用户偏好持久化与场景区分行为。

## Impact

- 前端：`web/src/components/player/HlsVideoPlayer.tsx`、`DynamicVideoPlayer.tsx`、`DynamicVideoController.ts`、相关 hooks/持久化工具。
- 测试：播放器单元测试与 Playwright（Review/Explore 视频、移动端）。
- 文档/配置：如新增用户设置或迁移说明需同步 i18n。
