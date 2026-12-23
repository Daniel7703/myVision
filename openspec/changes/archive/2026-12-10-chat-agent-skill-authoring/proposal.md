# Proposal

## Why

运行时 skill 目前只能由管理员手工放置目录，聊天智能体没有任何创建、修改或删除 skill 的入口；它自己的文件工具被沙箱限制在工作区，也无法访问 skill 根。用户希望智能体能在对话中把可复用的做法固化成 skill，并在下一次对话立即使用。

## What Changes

- 在工具注册表新增三个 `access: "write"` 工具：`create_skill`、`update_skill`、`delete_skill`，由智能体在对话或 MCP 路径中调用。
- 写入范围限定为用户根 `<CONFIG_DIR>/chat_skills`，内置根 `<repo>/skills` 保持只读；不支持重命名，不创建 `scripts/`、`references/` 等附加文件。
- 服务端生成 front matter 并校验名称、描述与正文：名称匹配 `^[a-zA-Z0-9_-]+$`、长度受限，描述非空且有上限，正文有大小上限并拒绝空内容。
- 创建冲突、更新不存在、删除不存在等情形有确定语义；写入使用临时文件加原子替换，失败不破坏原内容。
- 三个工具要求 admin 角色，作为写工具参与现有暂停审批与 always-allow 策略；只读模式不暴露。
- 新建 skill 后自动加入 `chat.skills.enabled`，删除时同步移除；文件写入与启用名单更新保持全有或全无。
- 修复 harness 侧 skill 正文读取缺陷，使 react 与 `deep:readonly` 实例也能拿到真实描述并读取 `SKILL.md` 正文。
- 记录创建、修改、删除的审计日志，并补充部署文档，明确 Frigate 与 sidecar 必须共享同一个用户 skill 根。

## Capabilities

### New Capabilities

无。

### Modified Capabilities
- `chat-agent-skills`: 增加智能体创作 skill 的写工具、写入位置、校验、冲突策略、原子写、权限与审批、自动启用、审计与正文可读性要求。

## Impact

- 后端：`myVision/genai/agent_skills.py`、`myVision/genai/tool_registry.py`、`myVision/api/chat.py`、`myVision/api/chat_harness.py`、`myVision/api/mcp_server.py`、`myVision/config/chat.py`、配置写入辅助模块。
- sidecar：`docker/chat-agent/chat_harness/agents.py` 的 `SkillUseRail` 接线与对应测试。
- 前端：无需新增页面；现有 `ChatAgentSettingsView` 的技能列表在下一次请求即可看到新 skill。
- 文档：`docs/docs/configuration/genai/config.md`、`docker/chat-agent/README.md` 增补创作流程、挂载与启用名单说明。
- 测试：后端 skill 写工具、校验、回滚、审批与权限测试；sidecar 描述与正文读取测试。
