# Tasks

## 1. 忽略规则与工作区清理

- [x] 1.1 在根 `.gitignore` 增加 `/logs/`、`/docker/chat-agent/logs/` 和 `.playwright-mcp/`；验证 `git check-ignore -v logs/logs/runner.log docker/chat-agent/logs/logs/llm.log .playwright-mcp/` 均能命中规则且 `git status --short` 不再列出这些路径
- [x] 1.2 在 `.devrun/.gitignore` 增加 `run-chat-agent.sh`；验证 `git check-ignore -v .devrun/run-chat-agent.sh` 命中规则且 `git status --short .devrun` 不再显示该脚本
- [x] 1.3 删除未跟踪的运行产物 `logs/`、`docker/chat-agent/logs/`、`.playwright-mcp/` 和空文件 `300000`；验证这些路径已从工作区消失或不再被 `git status --short` 报告

## 2. 显式纳入交付文件

- [x] 2.1 显式暂存以下路径并验证 `git ls-files --error-unmatch` 对每个路径成功：`myVision/config/phone_camera.py`、`myVision/phone_camera/urls.py`、`myVision/test/test_phone_camera_config.py`、`myVision/test/test_phone_camera_urls.py`、`openspec/specs/chat-event-video/spec.md`、`openspec/changes/archive/2026-12-14-add-chat-event-video-tool/`、`openspec/changes/archive/2026-12-15-fix-phone-camera-pairing-code/`
- [x] 2.2 暂存当前功能改动的全部已跟踪修改；验证 `git status --short` 中不包含 `logs/`、`docker/chat-agent/logs/`、`.playwright-mcp/`、`300000` 或 `.devrun/run-chat-agent.sh`，且 `git diff --cached --check` 无空白错误

## 3. 交付完整性核验

- [x] 3.1 核对核心运行时导入文件均已进入版本控制且内容与工作区一致；验证 `git ls-files myVision/config/phone_camera.py myVision/phone_camera/urls.py myVision/test/test_phone_camera_config.py myVision/test/test_phone_camera_urls.py openspec/specs/chat-event-video/spec.md` 返回全部路径，且 `git diff --name-only` 对上述源码路径为空（表示无未暂存差异）

## Workflow follow-up

- 在评审通过后提交暂存内容，确认提交包含上述全部交付文件和已归档 change。
- 按需推送到远端。
- 归档本 change 并运行 `openspec validate --specs`。
