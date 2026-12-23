# Tasks

## 1. Skill 存储与校验

- [x] 1.1 新建 `myVision/genai/agent_skill_store.py`，实现名称、描述、正文的常量与校验函数，并构造服务端 front matter（验证：新增单测覆盖合法输入、非法名称、空描述、正文超限、含 NUL，断言错误字段与磁盘无变化）。
- [x] 1.2 实现用户根解析与原子写：临时文件、`fsync`、`os.replace`、失败清理、创建失败删除空目录（验证：单测模拟写入与替换失败，断言原文件保留、无临时文件、无空目录）。
- [x] 1.3 实现冲突、幂等与删除规则：创建重名检查覆盖两个根、更新仅用户根、删除幂等、内置根拒绝、目录含附加文件拒绝（验证：单测逐一断言返回错误码与目录状态）。
- [x] 1.4 实现审计日志辅助函数，记录操作者、动作、名称、结果与正文大小（验证：单测用 `assertLogs` 断言字段存在且不包含正文与描述全文）。

## 2. 写工具与权限

- [x] 2.1 在 `myVision/genai/tool_registry.py` 增加三个工具的 schema 与 `access: "write"`（验证：更新 `myVision/test/test_chat_tool_registry.py`，断言工具集与写工具集包含新名称）。
- [x] 2.2 在 `myVision/api/chat.py` 注册三个 handler，串接存储层并返回结构化结果（验证：新增工具执行测试，覆盖 create、update、delete 的成功与失败路径）。
- [x] 2.3 在 handler 内校验 admin 角色，并确认只读模式不暴露、完全权限触发审批（验证：扩展 `myVision/test/test_chat_tool_approval.py` 与权限测试，断言非 admin 拒绝、拒绝审批不写盘、always-allow 仍校验角色）。

## 3. 启用名单与回滚

- [x] 3.1 实现启用名单更新辅助函数，复用 `apply_config_set` 的写入路径并检查返回状态（验证：单测覆盖名单为空不写配置、非空追加、删除移除、配置写入失败返回可读错误）。
- [x] 3.2 创建流程接入名单更新与文件回滚（验证：单测注入配置写入失败，断言新建文件被删除且返回错误；成功时断言 `chat.skills.enabled` 包含新名称）。
- [x] 3.3 删除流程按「先名单、后文件」执行并在文件删除失败时恢复名单（验证：单测注入文件删除失败，断言名单恢复、目录保留、返回错误）。
- [x] 3.4 工具结果在检测到 Frigate 与 sidecar 技能根不一致时附带提示（验证：单测构造不同根，断言结果含提示字段；配置一致时不含）。

## 4. Harness 正文读取修复

- [x] 4.1 在 `docker/chat-agent/chat_harness/agents.py` 为每个 `SkillUseRail` 传入限定到 skill 根的专用 `SysOperation`，且不注册执行工具（验证：扩展 `docker/chat-agent/tests/test_instance_capabilities.py`，断言 react 与 deep 的 readonly/full 四种实例都能读到真实描述）。
- [x] 4.2 验证 `skill_tool` 在四种实例中都能读取 `SKILL.md` 正文（验证：新增或扩展 `docker/chat-agent/tests/test_enabled_skills.py`，断言正文内容返回，且只读实例仍无 `write_file`、`bash`、`code` 工具）。

## 5. 文档与部署说明

- [x] 5.1 更新 `docs/docs/configuration/genai/config.md`，说明智能体创作流程、写入位置、admin 与审批、自动启用与失败回滚（验证：文档构建或 Markdown 链接检查通过，内容与工具名一致）。
- [x] 5.2 更新 `docker/chat-agent/README.md`，说明 sidecar 只读挂载 `<config>/chat_skills` 且放在 `FRIGATE_HARNESS_SKILLS_DIRS` 首位（验证：手动核对命令示例与 `agents.py` 的根校验逻辑一致）。

## 6. 集成检查

- [ ] 6.1 运行后端相关测试与全量测试（验证：`python3 -u -m unittest myVision.test.test_chat_agent_skills myVision.test.test_chat_tool_registry myVision.test.test_chat_tool_approval` 与 `python3 -u -m myVision.test` 通过）。
- [x] 6.2 运行 sidecar 测试（验证：`/tmp/opencode/sidecar/bin/python -m unittest discover docker/chat-agent/tests` 通过）。
- [x] 6.3 手工链路验证：管理员在对话中创建 skill，确认设置页可见、`chat.skills.enabled` 更新、下一次 run 可加载，删除后不再出现（验证：记录对话与设置页截图或命令输出）。
- [x] 6.4 运行格式与 OpenSpec 校验（验证：`uvx ruff@0.17.6 check myVision/`、`uvx ruff@0.17.6 format --check myVision/`、`openspec validate --change chat-agent-skill-authoring --strict` 均通过）。
