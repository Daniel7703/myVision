# chat-agent-skills Specification

## Purpose

定义运行时 skill 的目录布局与格式、发现根与优先级、渐进披露、按名字启用、权限边界与热重载，使聊天助手可以按需加载项目内与用户自建的技能包。

## Requirements

### Requirement: skill 目录布局与格式
skill SHALL 是目录包 `<name>/SKILL.md`。front matter MUST 含 `name` 与 `description`，skill 名 MUST 取自目录名。目录中 MAY 包含 `scripts/`、`references/`、`assets/` 子目录。

#### Scenario: 合法 skill 被发现
- **WHEN** skill 根下存在含 `name` 与 `description` 的 `<name>/SKILL.md`
- **THEN** 系统 MUST 发现该 skill 并使用目录名作为 skill 名

#### Scenario: 缺少 description 时给出可读错误
- **WHEN** 某个 `SKILL.md` 的 front matter 缺少 `description`
- **THEN** 系统 MUST 拒绝加载该 skill 并给出可读错误，MUST NOT 中断其他 skill 的加载

### Requirement: 内置与用户两套发现根
系统 SHALL 支持内置 skill 根（随镜像）与用户 skill 根（配置目录下的专用子目录）。同名冲突时 MUST 有确定的优先级，并 MUST 在日志中记录解析结果。

#### Scenario: 用户 skill 覆盖内置同名
- **WHEN** 用户根与内置根存在同名 skill
- **THEN** 系统 MUST 按确定的优先级选择其中一个并记录解析结果

#### Scenario: 只有内置 skill 时正常使用
- **WHEN** 用户根不存在或为空
- **THEN** 系统 MUST 正常使用内置 skill

### Requirement: skill 渐进披露
系统 SHALL 只把 skill 的名称与描述常驻上下文。`SKILL.md` 正文 MUST 在智能体显式加载时才进入上下文。

#### Scenario: 未加载时只占元数据
- **WHEN** 某 skill 已被发现但未被加载
- **THEN** 上下文中 MUST 只包含该 skill 的名称与描述

#### Scenario: 加载后正文进入上下文
- **WHEN** 智能体显式加载某个 skill
- **THEN** 该 skill 的 `SKILL.md` 正文 MUST 进入上下文

### Requirement: 按名字启用 skill
系统 SHALL 支持按名字启用 skill 集合。未启用的 skill MUST NOT 出现在上下文或工具列表中。

#### Scenario: 只启用部分 skill
- **WHEN** 配置只启用部分 skill 名字
- **THEN** 上下文与工具列表 MUST 只包含被启用的 skill

#### Scenario: 未启用任何 skill
- **WHEN** 配置未启用任何 skill
- **THEN** 系统 MUST NOT 向智能体暴露任何 skill

### Requirement: 只读模式不提供执行能力
只读模式下 skill MUST NOT 获得命令或代码执行能力，只提供读文件能力。完全权限模式下系统 MAY 提供执行能力。

#### Scenario: 只读模式拒绝执行
- **WHEN** run 权限模式为只读且智能体尝试执行命令或代码
- **THEN** 系统 MUST 拒绝该操作

#### Scenario: 完全权限模式允许执行
- **WHEN** run 权限模式为完全权限且 skill 请求执行脚本
- **THEN** 系统 MUST 允许该执行

### Requirement: skill 路径穿越防护
skill 加载 MUST 拒绝绝对路径与 `..` 越界访问，MUST NOT 读取 skill 根以外的文件。

#### Scenario: 越界路径被拒绝
- **WHEN** 智能体尝试加载包含 `..` 或绝对路径的 skill 资源
- **THEN** 系统 MUST 拒绝该请求

#### Scenario: 根内相对路径可读
- **WHEN** 智能体加载 skill 根内的相对路径资源
- **THEN** 系统 MUST 允许该读取

### Requirement: skill 热重载
skill 根新增、删除或修改 front matter 后，系统 SHALL 在后续 run 中生效，MUST NOT 要求重启服务。

#### Scenario: 新增 skill 后下一个 run 可用
- **WHEN** 用户在 skill 根新增一个合法 skill
- **THEN** 之后创建的 run MUST 能发现并加载该 skill

#### Scenario: 删除 skill 后不再出现
- **WHEN** 用户从 skill 根删除一个 skill
- **THEN** 之后创建的 run MUST NOT 再暴露该 skill

### Requirement: 只向 harness 挂专用 skill 目录
挂给 harness 的 skill 目录 MUST 是专用目录，MUST NOT 暴露包含密钥或数据库的配置根。

#### Scenario: 挂载只包含专用 skill 目录
- **WHEN** 部署时为 harness 配置卷挂载
- **THEN** 挂载内容 MUST 只包含专用 skill 目录

#### Scenario: 拒绝把配置根当作 skill 根
- **WHEN** 配置试图把包含密钥或数据库的配置根声明为 skill 根
- **THEN** 系统 MUST 拒绝该配置

### Requirement: 管理界面可读取 skill 发现结果

系统 SHALL 提供仅管理员可访问的只读接口，返回当前 skill 发现根中的有效 skill 和加载失败的 skill。每个有效 skill MUST 包含名称、描述和来源（内置或用户）；每个失败项 MUST 包含可读问题原因。接口 MUST NOT 返回 `SKILL.md` 正文、脚本内容、配置根内容、密钥或数据库信息。

接口 MUST 使用现有 skill 发现根和优先级，MUST 反映请求时的当前目录状态。新增、删除或修改 skill 后，下一次请求 MUST 能看到变化，MUST NOT 要求重启 myVision。单个 skill 无效 MUST NOT 让整个列表失败；其他有效 skill MUST 继续返回。非管理员请求 MUST 返回 403。

#### Scenario: 返回有效和失败项

- **WHEN** 管理员请求 skill 发现结果
- **THEN** 系统 MUST 返回所有有效 skill 的名称、描述和来源
- **AND** MUST 返回加载失败项及可读原因
- **AND** MUST NOT 因一个失败项而省略其他有效 skill

#### Scenario: 反映最新目录状态

- **WHEN** 管理员新增、删除或修改 skill 后再次请求
- **THEN** 返回结果 MUST 反映最新发现状态
- **AND** MUST NOT 要求重启 myVision 或 sidecar

#### Scenario: 不暴露 skill 内容

- **WHEN** 管理员请求 skill 发现结果
- **THEN** 响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容或配置根内容
- **AND** MUST NOT 包含密钥、数据库或其他敏感文件内容

#### Scenario: 非管理员请求

- **WHEN** 非管理员用户请求 skill 发现结果
- **THEN** 系统 MUST 返回 403
- **AND** MUST NOT 返回 skill 名称、描述或问题详情

### Requirement: 智能体创作 skill 的写工具

系统 SHALL 在工具注册表提供 `create_skill`、`update_skill`、`delete_skill` 三个工具，`access` MUST 为 `write`。`create_skill` 接受名称、描述与正文；`update_skill` 接受名称与可选的描述、正文；`delete_skill` 接受名称。三个工具 MUST 返回结构化结果，包含名称、动作与是否已启用。

#### Scenario: 创建工具可用

- **WHEN** 完全权限的管理员在对话中要求创建 skill
- **THEN** 工具列表包含 `create_skill`，调用后返回新 skill 的名称与启用状态

#### Scenario: 只读模式不暴露

- **WHEN** run 使用只读权限
- **THEN** 三个写工具都不出现在工具列表中，直接调用也被拒绝

#### Scenario: 更新与删除

- **WHEN** 管理员依次调用 `update_skill` 与 `delete_skill`
- **THEN** 正文被替换后删除成功，两次调用都返回对应动作的结果

### Requirement: 写入位置与内置根只读

skill 写入 MUST 只发生在用户根 `<CONFIG_DIR>/chat_skills` 内。内置根 `<repo>/skills` MUST 保持只读，任何创建、修改或删除内置 skill 的请求 MUST 被拒绝。写入 MUST 只创建或替换 `<name>/SKILL.md`，MUST NOT 创建 `scripts/`、`references/`、`assets/` 等附加文件，MUST NOT 支持重命名。

#### Scenario: 写入用户根

- **WHEN** 创建名为 `camera-check` 的 skill
- **THEN** 文件落在 `<CONFIG_DIR>/chat_skills/camera-check/SKILL.md`

#### Scenario: 拒绝修改内置 skill

- **WHEN** 请求更新或删除一个只存在于内置根的 skill
- **THEN** 请求失败并返回可读错误，内置文件保持不变

#### Scenario: 拒绝附加文件与重命名

- **WHEN** 请求携带脚本内容或试图把 skill 改名
- **THEN** 请求被拒绝，磁盘不产生新目录或附加文件

### Requirement: 名称与内容校验

服务端 MUST 生成 front matter，调用方 MUST NOT 直接提交 front matter 文本。名称 MUST 匹配 `^[a-zA-Z0-9_-]+$` 且长度不超过 64；描述 MUST 为非空字符串且不超过 500 字符；正文 MUST 为非空 UTF-8 文本、不超过 64 KiB 且不含 NUL。校验失败 MUST 返回可读错误并指出字段，MUST NOT 写入任何文件。

#### Scenario: 合法内容写入

- **WHEN** 名称、描述与正文都满足约束
- **THEN** 生成的 `SKILL.md` 含合法 front matter 与正文，能被现有发现逻辑加载

#### Scenario: 非法名称

- **WHEN** 名称包含斜杠、点号开头或 `..`
- **THEN** 请求被拒绝，错误指出名称不合法，磁盘无变化

#### Scenario: 正文过大

- **WHEN** 正文超过 64 KiB
- **THEN** 请求被拒绝，错误指出大小上限，磁盘无变化

#### Scenario: 描述缺失

- **WHEN** 描述为空或不是字符串
- **THEN** 请求被拒绝，错误指出描述字段

### Requirement: 冲突与不存在语义

`create_skill` MUST 在名称已存在于任一发现根时失败，避免意外遮蔽内置 skill。`update_skill` MUST 只更新用户根中已存在的 skill，不存在时返回 404。`delete_skill` MUST 幂等：用户根中不存在时返回成功；目标只存在于内置根时 MUST 拒绝。删除时若目录中还有 `SKILL.md` 之外的文件，MUST 拒绝并提示手工处理。

#### Scenario: 创建重名

- **WHEN** 用户根或内置根已存在同名 skill
- **THEN** 创建失败并返回冲突错误，原 skill 保持不变

#### Scenario: 更新不存在

- **WHEN** 请求更新一个用户根中不存在的名称
- **THEN** 返回 404，磁盘无变化

#### Scenario: 幂等删除

- **WHEN** 请求删除一个已经不存在于用户根的名称
- **THEN** 返回成功，不产生错误

#### Scenario: 目录含附加文件

- **WHEN** 目标 skill 目录中存在 `SKILL.md` 之外的文件
- **THEN** 删除被拒绝并提示手工清理，目录保持完整

### Requirement: 原子写与失败回滚

写入 MUST 先写同目录临时文件再原子替换，失败时 MUST 保留原 `SKILL.md` 不变且 MUST NOT 留下临时文件。创建失败 MUST NOT 留下空目录。更新与删除失败 MUST NOT 导致内容只写了一半或目录只删了一半。

#### Scenario: 更新原子替换

- **WHEN** 更新一个已有 skill
- **THEN** 旧正文在新正文完整写入后才被替换，过程中不会出现空文件

#### Scenario: 写入失败保留原内容

- **WHEN** 磁盘写入或替换失败
- **THEN** 原 `SKILL.md` 仍可读，临时文件被清理，调用方收到错误

#### Scenario: 创建失败不留目录

- **WHEN** 创建过程中校验或写入失败
- **THEN** 用户根下不留下空 skill 目录

### Requirement: 权限与审批

创建、修改与删除 skill MUST 要求 admin 角色。三个工具 MUST 作为写工具参与现有暂停审批，用户拒绝时 MUST 不执行任何写入。always-allow 策略命中时 MAY 自动执行。工具 MUST NOT 依赖摄像头范围，但 MUST 校验调用者身份与角色。

#### Scenario: 非管理员被拒绝

- **WHEN** 非 admin 用户调用任一 skill 写工具
- **THEN** 调用被拒绝，磁盘无变化

#### Scenario: 审批拒绝

- **WHEN** 管理员在审批卡中选择拒绝
- **THEN** 工具不执行，返回拒绝结果，磁盘无变化

#### Scenario: 始终允许

- **WHEN** 管理员已对 `create_skill` 设置始终允许
- **THEN** 后续创建不再暂停审批，仍执行角色校验

### Requirement: 自动加入与移出启用名单

创建成功后，若 `chat.skills.enabled` 非空，系统 MUST 把新名称加入该列表；删除成功后 MUST 从列表移除。列表为空表示全部启用，无需写入。名单更新 MUST 走现有配置写入的校验与热应用路径，MUST NOT 要求重启。文件写入与名单更新 MUST 保持全有或全无：名单更新失败时创建 MUST 回滚已写文件，删除 MUST 中止且保留文件。

#### Scenario: 新建自动启用

- **WHEN** 启用名单非空且创建成功
- **THEN** 名单包含新名称，下一次 run 的 `enabled_skills` 包含它

#### Scenario: 删除自动移出

- **WHEN** 删除成功
- **THEN** 名单不再包含该名称，下一次 run 不再加载它

#### Scenario: 名单更新失败

- **WHEN** 配置写入失败
- **THEN** 创建回滚文件，删除中止并保留文件，调用方收到可读错误

### Requirement: 写入后下一 run 生效

成功写入后，Frigate 的 skill 发现与下一次 run MUST 看到新内容，MUST NOT 要求重启 Frigate 或 sidecar。发现结果 MUST 反映请求时的目录状态。若 sidecar 未挂载同一用户根，系统 MUST 在设置页或工具结果中给出可读提示，说明该 skill 对 harness 不可见。

#### Scenario: 无需重启

- **WHEN** 创建成功后立即发起下一次对话
- **THEN** 新 skill 出现在发现结果与 `enabled_skills` 中，无需重启任何进程

#### Scenario: 根未共享

- **WHEN** Frigate 与 sidecar 的技能根不一致
- **THEN** 工具结果或设置页提示该 skill 可能只对 Frigate 可见

### Requirement: 审计日志

每次创建、修改、删除尝试 SHALL 记录审计日志，包含操作者、动作、skill 名称与结果；成功记录正文大小，失败记录可读原因。日志 MUST NOT 包含 `SKILL.md` 正文、描述全文或任何凭据。成功使用 info 级别，失败使用 warning 级别。

#### Scenario: 成功审计

- **WHEN** 管理员创建一个 skill
- **THEN** 日志包含操作者、`create`、名称与正文大小，不包含正文内容

#### Scenario: 失败审计

- **WHEN** 校验或写盘失败
- **THEN** 日志包含操作者、动作、名称与失败原因，不包含正文

### Requirement: harness 侧正文可读

所有 harness 实例模式（react 与 deep、readonly 与 full）MUST 能用真实描述展示 skill，并 MUST 能通过 `skill_tool` 读取 `SKILL.md` 正文。只读模式 MUST 仍然只提供读能力，MUST NOT 因修复而获得执行或写入能力。

#### Scenario: react 实例读取描述

- **WHEN** react 实例列出已启用的 skill
- **THEN** 描述来自 front matter，而不是目录占位文本

#### Scenario: 只读实例读取正文

- **WHEN** `deep:readonly` 或 `react:readonly` 调用 `skill_tool`
- **THEN** 返回 `SKILL.md` 正文，且没有暴露写文件或命令执行工具

### Requirement: 部署状态与启动命令只读可见

系统 SHALL 在管理员只读接口与技能管理界面中展示每个技能的最新部署状态与启动命令。状态 MUST 包含阶段、结果与可读原因，展示 MUST 只读，MUST NOT 提供修改入口。响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容、密钥、数据库信息或带凭据的依赖地址，非管理员请求 MUST 返回 403。

#### Scenario: 展示成功部署的状态与启动命令

- **WHEN** 管理员查看一个已成功部署的技能
- **THEN** 接口与界面 MUST 返回该技能的部署阶段、结果与启动命令
- **AND** 界面 MUST NOT 提供修改部署状态或启动命令的入口

#### Scenario: 展示失败或未部署的状态

- **WHEN** 管理员查看一个部署失败或从未部署的技能
- **THEN** 接口与界面 MUST 返回失败阶段与可读原因，或标明该技能尚未部署
- **AND** MUST NOT 为它返回启动命令
- **AND** MUST NOT 把它展示为可用状态

#### Scenario: 不暴露敏感内容

- **WHEN** 管理员读取部署状态与启动命令
- **THEN** 响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容、密钥或数据库信息
- **AND** MUST NOT 包含带凭据的依赖地址

#### Scenario: 非管理员请求被拒绝

- **WHEN** 非管理员用户请求部署状态或启动命令
- **THEN** 系统 MUST 返回 403
- **AND** MUST NOT 返回部署状态、启动命令或失败详情

### Requirement: 部署写回遵循既有写入校验

部署写回 MUST 通过既有技能存储路径完成，MUST 只写入用户技能根，MUST NOT 写入内置技能根。写回内容 MUST 由服务端生成，MUST NOT 接受调用方提交的清单文本，并 MUST 通过既有的名称与内容校验；写回后该技能 MUST 仍能被既有发现逻辑加载。

#### Scenario: 写回后仍可被既有发现逻辑加载

- **WHEN** 部署把启动命令与状态写回一个用户技能根中的技能
- **THEN** 该技能 MUST 仍能被既有发现逻辑加载
- **AND** 其名称与来源 MUST 保持不变

#### Scenario: 拒绝写入内置技能根

- **WHEN** 部署写回的目标位于内置技能根
- **THEN** 系统 MUST 拒绝该写回并给出可读错误
- **AND** 内置技能根 MUST 保持不变

#### Scenario: 非法写回内容被拒绝

- **WHEN** 写回内容不满足既有的名称或内容校验
- **THEN** 系统 MUST 拒绝该写回并给出指出字段的可读错误
- **AND** 磁盘 MUST NOT 产生变化

### Requirement: 部署写回保持原子性与失败回滚

部署写回 MUST 先写同目录临时文件再原子替换。写回失败时 MUST 保留原内容不变并清理临时文件，MUST NOT 留下空目录或只写了一半的内容。

#### Scenario: 原子替换

- **WHEN** 部署写回一个已有技能
- **THEN** 旧内容 MUST 在新内容完整写入后才被替换
- **AND** 过程中 MUST NOT 出现空文件或半写文件

#### Scenario: 失败保留原内容

- **WHEN** 写盘或替换失败
- **THEN** 原内容 MUST 仍可读
- **AND** 临时文件 MUST 被清理，调用方 MUST 收到可读错误

#### Scenario: 失败不留空目录

- **WHEN** 部署写回过程中失败
- **THEN** 用户技能根下 MUST NOT 留下空目录或临时文件

### Requirement: 部署写回纳入既有审计

部署的每次写回尝试 MUST 记录审计日志，包含操作者、动作、技能名称、阶段与结果；成功 MUST 记录写入大小，失败 MUST 记录可读原因。日志 MUST NOT 包含 `SKILL.md` 正文、描述全文、密钥或带凭据的依赖地址。

#### Scenario: 成功写回审计

- **WHEN** 部署成功写回启动命令与状态
- **THEN** 审计日志 MUST 包含操作者、动作、技能名称、阶段、结果与写入大小
- **AND** MUST NOT 包含 `SKILL.md` 正文或描述全文

#### Scenario: 失败写回审计

- **WHEN** 部署写回因校验或写盘失败
- **THEN** 审计日志 MUST 包含操作者、动作、技能名称、阶段与可读原因

#### Scenario: 敏感内容不入审计

- **WHEN** 依赖地址带有凭据或环境中存在密钥
- **THEN** 审计日志 MUST NOT 包含密钥或带凭据的依赖地址

### Requirement: 部署入口遵循既有权限与审批

部署入口 MUST 要求 admin 角色，MUST 作为写工具出现在既有工具注册表中并参与既有审批暂停与恢复，MUST NOT 在只读权限模式下出现，也 MUST NOT 绕过工具注册表单独暴露。命中 always-allow 策略时 MAY 自动执行，但仍 MUST 校验角色。

#### Scenario: 非管理员被拒绝

- **WHEN** 非 admin 用户调用部署入口
- **THEN** 调用 MUST 被拒绝
- **AND** 技能根 MUST 保持不变

#### Scenario: 审批拒绝不写入

- **WHEN** 管理员在审批卡中选择拒绝
- **THEN** 部署 MUST NOT 执行
- **AND** 磁盘 MUST NOT 产生变化

#### Scenario: 只读模式不暴露部署入口

- **WHEN** run 使用只读权限
- **THEN** 部署入口 MUST NOT 出现在工具列表中
- **AND** 直接调用 MUST 被拒绝

#### Scenario: 始终允许仍校验角色

- **WHEN** 管理员已对部署入口设置始终允许
- **THEN** 后续部署 MAY 不再暂停审批
- **AND** 系统 MUST 仍然校验调用者身份与 admin 角色

### Requirement: 部署不改变启用名单

部署 MUST NOT 把技能加入或移出启用名单，MUST NOT 让技能在后续 run 中自动可用。启用 MUST 仍由运维者通过既有启用名单路径显式完成，既有的创建后自动加入与删除后自动移出行为 MUST 保持不变。

#### Scenario: 部署成功后仍未启用

- **WHEN** 一次部署成功完成
- **THEN** 启用名单 MUST 保持不变
- **AND** 该技能 MUST NOT 出现在后续 run 的上下文或工具列表中

#### Scenario: 显式启用后才可用

- **WHEN** 运维者通过既有启用名单路径启用一个已部署的技能
- **THEN** 后续 run MUST 按既有启用行为暴露该技能

#### Scenario: 既有创建与删除行为不变

- **WHEN** 管理员通过既有写工具创建或删除技能
- **THEN** 既有的自动加入与自动移出启用名单行为 MUST 保持不变

### Requirement: 可选清单扩展字段

`SKILL.md` front matter MAY 额外声明 `version`、`parameters` 与 `capabilities`。未声明这些字段的 skill MUST 保持现有加载、渐进披露与按名字启用的行为，front matter 校验 MUST NOT 因缺少这些字段而失败。

#### Scenario: 只含 name 与 description 的 skill 仍然有效

- **WHEN** 一个 skill 的 front matter 只有 `name` 与 `description`
- **THEN** 系统 MUST 照常发现并加载该 skill
- **AND** MUST NOT 把它报告为失败 skill

#### Scenario: 声明扩展字段的 skill 被接受

- **WHEN** 一个 skill 的 front matter 额外声明 `version`、`parameters` 或 `capabilities`
- **THEN** 系统 MUST 接受这些字段并按声明解析
- **AND** MUST NOT 要求其他 skill 也声明这些字段

#### Scenario: 未知字段不影响加载

- **WHEN** 一个 skill 的 front matter 含有系统不认识的额外字段
- **THEN** 系统 MUST 继续加载该 skill
- **AND** MUST NOT 因未知字段把该 skill 报告为失败

### Requirement: 技能类型由能力声明决定

声明了运行期能力（`capabilities`）的 skill MUST 被识别为进程型技能并交给可执行技能运行时承载。未声明运行期能力的 skill MUST 继续按提示词型处理，名称与描述常驻上下文、正文按需加载的行为 MUST 保持不变。

#### Scenario: 声明运行期能力

- **WHEN** 一个 skill 的 front matter 声明了运行期能力
- **THEN** 系统 MUST 把它识别为进程型技能
- **AND** MUST NOT 把它的正文常驻上下文

#### Scenario: 未声明运行期能力

- **WHEN** 一个 skill 的 front matter 没有声明运行期能力
- **THEN** 系统 MUST 按提示词型 skill 处理它
- **AND** 渐进披露与按名字启用的现有行为 MUST 保持不变

### Requirement: 类型化参数声明校验

声明了 `parameters` 的 skill MUST 为每个参数给出名称、类型与是否必填，并 MAY 给出默认值与取值约束。系统 MUST 校验参数声明本身，声明不合法时 MUST 给出可读原因，MUST NOT 让其他 skill 的加载失败。

#### Scenario: 合法参数声明

- **WHEN** 一个 skill 声明的每个参数都含名称、类型与是否必填
- **THEN** 系统 MUST 接受该声明
- **AND** MUST 保留声明中的默认值与取值约束

#### Scenario: 缺少名称或类型

- **WHEN** 一个 skill 声明的参数缺少名称或类型
- **THEN** 系统 MUST 判定该参数声明不合法
- **AND** MUST 给出指出字段的可读原因

#### Scenario: 重复名称或未知类型

- **WHEN** 一个 skill 声明的参数出现重复名称或不受支持的类型
- **THEN** 系统 MUST 判定该参数声明不合法
- **AND** MUST 给出可读原因

### Requirement: 无效可选元数据报告为失败 skill

`version`、`parameters` 或 `capabilities` 声明不合法时，系统 MUST 把该 skill 列入加载失败项并给出可读原因，MUST NOT 中断其他 skill 的加载，也 MUST NOT 让发现结果或管理列表整体失败。

#### Scenario: 无效版本声明

- **WHEN** 一个 skill 的 `version` 不是合法版本标识
- **THEN** 系统 MUST 把该 skill 报告为失败并给出可读原因
- **AND** 其他有效 skill MUST 继续返回

#### Scenario: 无效能力声明

- **WHEN** 一个 skill 的 `capabilities` 不是非空字符串列表
- **THEN** 系统 MUST 把该 skill 报告为失败并给出可读原因
- **AND** MUST NOT 让该 skill 出现在可启用列表中

#### Scenario: 失败原因不泄露内容

- **WHEN** 系统报告一个因元数据无效而失败的 skill
- **THEN** 失败原因 MUST 只包含可读问题描述与相关字段名
- **AND** MUST NOT 包含 `SKILL.md` 正文、脚本内容或配置根内容

### Requirement: 参数在管理接口与界面中类型化暴露

系统 SHALL 在管理员只读接口与技能管理界面中，为声明了 `parameters` 的 skill 展示每个参数的名称、类型、是否必填、默认值与取值约束，并按声明渲染为类型化输入字段。管理员提交参数值时系统 MUST 按声明校验，非法值 MUST 被拒绝并给出可读错误。

#### Scenario: 展示类型化参数

- **WHEN** 管理员查看一个声明了 `parameters` 的 skill
- **THEN** 接口与界面 MUST 返回每个参数的名称、类型、是否必填、默认值与取值约束
- **AND** 界面 MUST 按声明的类型渲染输入字段

#### Scenario: 非法参数值被拒绝

- **WHEN** 管理员提交不符合声明类型或取值约束的参数值
- **THEN** 系统 MUST 拒绝该值并给出可读错误
- **AND** MUST NOT 让该值生效

#### Scenario: 未声明参数的 skill 不显示参数

- **WHEN** 管理员查看一个没有声明 `parameters` 的 skill
- **THEN** 接口与界面 MUST NOT 为它返回或显示参数
- **AND** 该 skill 的现有展示 MUST 保持不变

#### Scenario: 不暴露 skill 内容

- **WHEN** 管理员读取带参数的 skill 信息
- **THEN** 响应 MUST NOT 包含 `SKILL.md` 正文、脚本内容、密钥或数据库信息

### Requirement: 技能注册信息只读可见

系统 SHALL 在管理员只读接口与技能管理界面中展示每个有效 skill 的注册信息：来源、状态、声明的版本、声明的能力、平台与依赖要求提示，以及该技能可解锁的界面项。注册信息 MUST 只读展示，MUST NOT 提供修改入口。

#### Scenario: 展示注册信息

- **WHEN** 管理员查看技能列表
- **THEN** 每个有效 skill MUST 包含来源、状态、声明的版本与声明的能力
- **AND** MUST 包含平台与依赖要求提示以及可解锁的界面项

#### Scenario: 注册信息只读

- **WHEN** 管理员在技能管理界面查看注册信息
- **THEN** 界面 MUST NOT 提供修改来源、状态、版本或能力的入口
- **AND** 启用集合的现有保存行为 MUST 保持不变

#### Scenario: 失败 skill 不展示注册信息

- **WHEN** 一个 skill 因元数据无效而加载失败
- **THEN** 列表 MUST 只显示它的名称与可读失败原因
- **AND** MUST NOT 把它当作可启用项

### Requirement: 智能体写工具不创建进程型技能

`create_skill` 与 `update_skill` MUST 只生成或替换提示词型 `SKILL.md`，MUST NOT 写入运行期能力声明、可执行文件或进程入口。通过写工具创建的 skill MUST 保持提示词型，现有写入、校验、原子替换与审计行为 MUST 保持不变。

#### Scenario: 创建的 skill 保持提示词型

- **WHEN** 管理员通过 `create_skill` 创建一个 skill
- **THEN** 生成的 `SKILL.md` MUST NOT 包含运行期能力声明
- **AND** 该 skill MUST 按提示词型 skill 加载

#### Scenario: 拒绝写入可执行内容

- **WHEN** 请求试图通过写工具写入可执行文件、进程入口或运行期能力声明
- **THEN** 请求 MUST 被拒绝并给出可读错误
- **AND** 磁盘 MUST NOT 产生变化
