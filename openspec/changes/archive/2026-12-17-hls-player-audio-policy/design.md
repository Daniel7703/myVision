# Design

## Context

`HlsVideoPlayer.tsx` 使用 `useUserPersistence("hlsPlayerMuted", true)`，修复时改为默认 false 以让 Review 视频有声。该 hook 使用 IndexedDB 按用户命名空间存储，新默认值只在没有旧值时生效；组件内已有 `temporaryMuted` 与 `playWithTemporaryMuteFallback` 处理部分播放失败场景，但状态交互仍较简单。

## Goals / Non-Goals

**Goals:**

- 事件回放默认可听见，自动播放限制下有安全回退。
- 用户显式静音偏好可保存且不被临时状态覆盖。
- 不同视频场景之间的偏好相互隔离。

**Non-Goals:**

- 不修改浏览器自动播放策略或绕过用户手势要求。
- 不重构所有视频播放器为统一播放器。
- 不改变直播 WebRTC/MSE 音频开关行为，除非复用同一偏好模型。

## Decisions

1. 将单一 `hlsPlayerMuted` key 扩展为带场景前缀的偏好 key，例如 `event`、`preview`，并提供旧 key 迁移策略。
2. 播放开始统一通过 helper 尝试有声播放，捕获 `NotAllowedError` 后设置临时静音并重试，状态上显示提示。
3. `muted` 由用户显式偏好与临时静音组合派生，只有用户控件操作写入持久化偏好；播放器事件只在必要时同步临时状态。
4. 补充音频策略单测与浏览器自动播放禁用的 Playwright 验证。

## Risks / Trade-offs

- 修改偏好 key 后旧用户设置可能失效，需要明确迁移或默认策略。
- 自动播放策略因浏览器而异，需要覆盖 Chromium 及移动端至少基本验证。
- 场景区分增加 key 数量，需要统一常量避免拼写分散。

## Migration Plan

1. 新增场景化偏好读取/迁移 helper。
2. 放入播放器播放 fallback 与 UI 提示。
3. 更新测试与文档，确认 Review/Explore/预览无回归。
