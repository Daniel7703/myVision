# Proposal

## Why

当前工作区包含大量未提交改动，其中多个被运行时直接导入的源码、测试和规格文件仍处于未跟踪状态；同时日志目录、Playwright MCP 快照和遗留空文件也混在未跟踪列表中。若只提交已跟踪文件的修改，部署后会因缺少模块直接导入失败；若误提交日志，还可能泄露模型对话和会话内容。

## What Changes

- 显式纳入版本控制以下交付文件：`myVision/config/phone_camera.py`、`myVision/phone_camera/urls.py`、`myVision/test/test_phone_camera_config.py`、`myVision/test/test_phone_camera_urls.py`、`openspec/specs/chat-event-video/spec.md`，以及两个已归档 change 目录。
- 清理工作区中的运行产物：`logs/`、`docker/chat-agent/logs/`、`.playwright-mcp/` 和空文件 `300000`。
- 为 `logs/`、`docker/chat-agent/logs/`、`.playwright-mcp/` 增加忽略规则，避免后续再次进入未跟踪列表。
- 将含本机解释器路径的 `.devrun/run-chat-agent.sh` 加入 `.devrun/.gitignore`，不纳入版本控制。
- 提交前核对所有核心文件均被 Git 跟踪，`git status --short` 不再出现意外运行产物。

## Capabilities

### New Capabilities

无。本变更只处理仓库交付完整性与工作区卫生，不改变系统行为规格。

### Modified Capabilities

无。

## Impact

影响仓库文件跟踪状态、`.gitignore`、`.devrun/.gitignore` 和两个已归档 OpenSpec change 的入库状态。不修改运行时逻辑、API、配置模型或前端行为。
