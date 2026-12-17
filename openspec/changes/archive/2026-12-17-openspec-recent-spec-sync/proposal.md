# Proposal

## Why

当前 OpenSpec 只有 `chat-agent-media-attachments` 一个 active change（13/13 已完成但未归档），主 specs 中还没有该 capability；同时近期已完成的多项行为变化（检测帧率默认 5、本地视频音频/实时字幕、Token Plan ASR、配置枚举本地化、TrackingDetails 无录像提示等）没有对应规格更新或 change 记录，导致规格与实际实现脱节，后续评审和回归缺少权威契约。

## What Changes

- 归档已完成并验证的 `chat-agent-media-attachments` change，将其 delta spec 同步到主 specs。
- 为近期已实现的用户可见行为补充或更新主 specs，或将这些行为纳入对应的新 change 并在完成后归档，避免无追踪的代码漂移。
- 建立变更完成/归档检查：active change 全部任务完成并验证后应在合并前归档；新增或改变行为的修复必须关联 change 或同步 spec。
- 运行 OpenSpec strict 校验并记录当前规格同步清单。

## Capabilities

### New Capabilities

- `openspec-change-tracking`: 定义 OpenSpec change 与主规格同步、归档和校验的项目工作流行为。

## Impact

- OpenSpec：`openspec/changes/chat-agent-media-attachments/`（归档）、`openspec/specs/` 相关 capability、近期新增 change 的归档状态。
- 文档与流程：贡献指南或 OpenSpec 使用说明。
- 不改动业务代码。
