# Design

## Context

运行时 skill 以目录包形式存在：用户根 `<CONFIG_DIR>/chat_skills` 与内置根 `<repo>/skills`，用户根优先，skill 名取自目录名，`SKILL.md` 的 front matter 必须包含 `name` 与 `description`。Frigate 每次 run 重新扫描，harness 侧 `SkillUseRail` 通过 `list_skill` 暴露名称与描述，通过 `skill_tool` 读取正文，因此新增文件后无需重启。

今天没有任何写路径。管理员设置页只读取发现结果并保存 `chat.skills.enabled`；智能体的文件工具被限制在 `<checkpoint_dir>/workspace`，无法访问 skill 根；工具注册表只有 12 个只读或摄像头状态工具。写工具进入注册表后会自然获得暂停审批、always-allow、MCP 暴露与只读模式过滤，这是本变更选择工具而非文件系统写入的原因。

约束：工具 handler 签名为 `(request, arguments, allowed_cameras)`，实现须在 `myVision/api/chat.py` 注册；工具 schema 与 `access` 在 `myVision/genai/tool_registry.py` 中定义；skill 是全局资源，不绑定单个摄像头；sidecar 以只读方式挂载 skill 根，写入只能由 Frigate 完成。

## Goals / Non-Goals

**Goals:**

- 让智能体在对话中创建、更新、删除用户 skill，并在下一次 run 立即生效。
- 用服务端校验、原子写和明确的冲突语义保证磁盘状态可预测。
- 复用现有写工具审批、admin 校验与审计能力。
- 让新建 skill 自动进入启用名单，删除时自动移出。
- 修复 harness 在所有实例模式下读取描述与正文的缺陷。

**Non-Goals:**

- 不做按用户隔离的私有 skill，不做版本历史或回滚 UI。
- 不允许智能体创建 `scripts/`、`references/`、`assets/` 或重命名 skill。
- 不允许修改内置根，也不允许 sidecar 直接写 skill 文件。
- 不新增技能编辑器页面；审阅与管理继续通过对话和现有设置页完成。
- 不改变现有只读 skill 列表接口的返回内容。

## Decisions

### 1. 三个写工具与返回结构

在 `get_tool_definitions` 增加：

- `create_skill(name, description, body)`，`access: "write"`
- `update_skill(name, description?, body?)`，`access: "write"`
- `delete_skill(name)`，`access: "write"`

工具实现放在新的 `myVision/genai/agent_skill_store.py`，由 `myVision/api/chat.py` 注册。返回 `{"success": true, "action": "create|update|delete", "name": ..., "enabled": bool}`；失败返回 `{"success": false, "error": ..., "field": ...}`，由现有工具结果通道回给模型。

不采用让模型调用沙箱 `write_file` 的方案：沙箱到不了 skill 根，且会绕过审批与角色校验。

### 2. 只写用户根

所有写入先经 `skill_dir(user_skills_dir(), name)` 解析，拒绝绝对路径、分隔符、点号开头与 `..`。内置根只参与重名检查，永不写入。更新与删除只作用于用户根；只存在于内置根的名称按不存在处理并给出明确错误。

只生成 `<name>/SKILL.md`。不创建附加目录，避免模型借 skill 包写入脚本或任意文件。更新不支持改名，名称是主键。

### 3. 服务端生成 front matter

工具参数只有名称、描述与正文。服务端用 YAML 序列化生成 front matter：

```
---
name: <name>
description: <description>
---

<body>
```

描述通过 YAML 安全序列化，避免冒号、引号与换行破坏结构。正文按 UTF-8 原样写入，末尾补一个换行。调用方提交的任何 front matter 文本都按普通正文处理，不作为结构解析。

### 4. 校验常量与错误形状

- 名称：`^[a-zA-Z0-9_-]+$`，长度 1 到 64。
- 描述：去除首尾空白后非空，长度不超过 500 字符。
- 正文：去除首尾空白后非空，UTF-8 字节数不超过 65536，不含 NUL。
- 生成后的 `SKILL.md` 总大小不超过 131072 字节。

失败返回 `success: false`，`field` 取 `name`、`description` 或 `body`，`error` 为可读原因。校验失败不创建目录、不写临时文件。

### 5. 冲突与幂等

- `create_skill`：名称存在于用户根或内置根时返回冲突错误，避免意外遮蔽内置 skill。
- `update_skill`：用户根不存在该 skill 时返回不存在错误；只更新提供的字段，至少提供一个可更新字段。
- `delete_skill`：用户根不存在时返回成功（幂等）；只存在于内置根时拒绝；目录中存在 `SKILL.md` 之外的文件时拒绝并提示手工清理。
- 不支持重命名；需要改名时由用户先创建新 skill 再删除旧 skill。

### 6. 原子写

创建时先确保父目录存在，在同一目录写入 `.SKILL.md.tmp-<uuid>`，`flush` 与 `fsync` 后用 `os.replace` 替换目标。更新复用同一临时文件策略。任何失败在 `finally` 清理临时文件；创建失败时若目录由本次调用新建且为空则删除该目录。替换后文件权限设为 `0o644`。

所有路径在写入前用 `_inside(user_root, target)` 复核，防止符号链接把写入带出用户根。

### 7. 权限、审批与只读过滤

三个工具标记为 `write`，因此：

- 只读模式下 `is_tool_exposed` 会隐藏它们，MCP `tools/list` 也不会返回。
- 完全权限下首次调用触发审批暂停；用户拒绝时工具不执行。
- always-allow 命中时自动执行。

handler 内再次读取 `remote-role` 并要求 admin，与 `_execute_set_camera_state` 一致。skill 是全局资源，`allowed_cameras` 不参与判断；run 令牌本身仍由 MCP 层校验。

### 8. 启用名单与全有或全无

`chat.skills.enabled` 为空表示全部启用，此时创建与删除不需要写配置。非空时：

- 创建：先把文件原子写入，再调用现有 `apply_config_set` 的写入原语追加名称（`requires_restart=0`）。若配置写入失败，删除刚写入的文件并返回错误。
- 更新：只改文件，不改名单。
- 删除：先确认目录可删，再更新名单移除名称；配置失败则中止，文件保留。名单更新成功后再删文件；文件删除失败时把名称写回名单并返回错误。

复用 `apply_config_set` 而不是新写一套 YAML 逻辑，以保留 `FileLock`、`update_yaml_file_bulk`、`FrigateConfig.parse` 校验、失败回滚与运行时配置热替换。调用时构造 `AppConfigSetBody`，检查返回状态；错误转换为工具错误。

### 9. harness 正文读取修复

`SkillUseRail` 需要 `sys_operation` 才能读取 front matter 与 `skill_tool` 正文。当前只在 deep 或 full 路径设置，react 与 `deep:readonly` 会退化为目录占位描述并可能读取失败。

修复方式是为每个 `SkillUseRail` 显式传入一个专用的 `SysOperation`，其可访问根限定为配置的 skill 目录，且不注册 `SysOperationRail`。这样只读实例获得读取能力但不会获得 `bash`、`code`、`write_file` 或 `edit_file`。修复后用 sidecar 测试覆盖四种实例的描述与正文读取。

### 10. 审计与部署

审计日志写在 `agent_skill_store.py` 的模块级 logger，字段为操作者、动作、名称、结果与正文大小。成功 info，失败 warning，不记录正文、描述全文或凭据。

部署侧不改挂载方式：Frigate 写 `<CONFIG_DIR>/chat_skills`，sidecar 以只读挂载同一目录，并把它放在 `FRIGATE_HARNESS_SKILLS_DIRS` 首位。文档说明未共享根时 skill 只对 Frigate 可见，工具结果会给出提示。

## Migration Plan

无数据库迁移。已有 skill 文件与 `chat.skills.enabled` 保持不变。上线后先由管理员在对话中创建测试 skill，确认发现结果、启用名单与下一次 run 可见，再清理测试 skill。

## Risks / Trade-offs

- [Risk] 模型生成恶意或低质量 skill 正文影响后续对话 -> admin 角色与写工具审批是主要门禁，正文大小受限，审计记录操作者。
- [Risk] 创建时文件已写但配置更新失败 -> 明确回滚文件；删除时反向恢复名单，避免半完成状态。
- [Risk] 用户根与 sidecar 挂载不一致导致 skill 列得出但用不了 -> 文档要求共享根，工具结果在检测到根不一致时给出提示。
- [Risk] harness 修复扩大了文件读取面 -> 专用 `SysOperation` 只允许 skill 根，且不注册任何执行工具。
- [Risk] 并发创建同名 skill -> 目录创建与临时文件写入使用独占语义，冲突时返回可读错误。
