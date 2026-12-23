# Proposal

## Why

查询/Explore 中“谈话”（speech）音频事件的目标追踪详情有时能播放录像、有时只显示“找不到此次录制”。根因不是前端播放器故障，而是录像保留策略没有覆盖 audio/speech 事件：默认只保留 continuous/motion 或与 person/car 等 Review 重叠的片段。police2 没有任何 ReviewSegment，导致其音频事件实际没有保留 recordings，VOD 请求 404；police1 因 person 等 Review 保留录像而可播放。当前行为对用户不透明，也缺少可配置的音频事件保留选项。

## What Changes

- 为音频/语音事件定义显式录像保留策略，允许按摄像头或全局启用保留与音频事件重叠的录像片段，独立于视觉 Review 配置。
- 在录像保留、清理和查询路径中保持策略一致，确保启用的音频事件有可用录像，未启用时返回明确的无录像状态。
- 在 API 与前端对“无录像/未配置保留”给出可区分提示，避免把缺少保留误判为加载失败。
- 增加保留策略的存储影响说明、配置校验、文档与回归测试。

## Capabilities

### New Capabilities

- `audio-event-retention`: 定义音频/语音事件录像保留、清理、查询与无录像反馈的行为。

## Impact

- 后端：`myVision/record/maintainer.py`、录像清理/查询逻辑、`myVision/config/camera/record.py` 或 audio 配置模型、事件 VOD API。
- 前端：事件详情无录像提示与配置界面文案。
- 文档与测试：配置文档、录像保留单元测试、HTTP VOD 测试与前端 E2E。
