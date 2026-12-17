# Design

## Context

当前 `openspec list --json` 显示 `chat-agent-media-attachments` 13/13 完成但仍在 active changes；主 specs 48 个 capability 不包含 `chat-agent-media-attachments`。此外多个近期修改由会话中的临时需求驱动，没有对应 change artifacts，导致规格无法完整描述当前系统。用户要求将所有优化建议立项，也需要明确项目级规格同步流程。

## Goals / Non-Goals

**Goals:**

- 归档已验证的完成变更并同步主规格。
- 为近期行为建立可追溯规格记录。
- 建立可自动执行的 OpenSpec 状态检查。

**Non-Goals:**

- 不在本 change 中实现其他优化建议的代码。
- 不重写所有历史规格，只覆盖当前已知近期行为。
- 不强制每次小文案修改都创建完整 change，但必须通过既有 change 或规格更新追溯。

## Decisions

1. 先归档 `chat-agent-media-attachments` 并验证主 specs 新增对应 capability。
2. 对近期已实现但未归档的行为，按用户已创建的 change 或补充 spec 记录；不把未完成 change 误归档。
3. 增加文档化的检查命令与可选脚本，检查 active changes 的任务状态与 strict validation。
4. 归档流程不得提交或丢弃工作区用户改动，只在用户明确要求时执行。

## Risks / Trade-offs

- 归档动作会移动 change 目录并更新主 specs，可能与未提交工作区改动交互，需要先确认 git 状态与用户意图。
- 近期行为数量多，补规格会增加文档维护成本，但能显著提升可追溯性。
- 流程检查过严可能阻碍紧急修复，需允许事后补录。

## Migration Plan

1. 确认所有已完成 change 的验证记录与归档条件。
2. 归档 `chat-agent-media-attachments` 并同步主 specs。
3. 建立近期行为规格清单与检查命令，后续 change 按流程归档。
