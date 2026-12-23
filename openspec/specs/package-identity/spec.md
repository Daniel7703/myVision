# package-identity Specification

## Purpose

定义 Python 包名与运行时标识符的命名契约：包名与导入名为 `myVision`，日志器名、统计键、日志服务名与服务标签跟随改名，协议常量与部署身份保持不变，旧配置键失效时给出可读提示。


## Requirements

### Requirement: 包名与导入名

系统 SHALL 以 `myVision` 作为 Python 包名与导入名。源码、测试、脚本与镜像 MUST 以 `myVision` 导入本包，系统 MUST NOT 再提供名为 `frigate` 的可导入包。

#### Scenario: 导入本包

- **WHEN** 任何模块、测试或脚本导入本包
- **THEN** 导入名 MUST 为 `myVision`
- **AND** 系统 MUST NOT 存在名为 `frigate` 的可导入包

#### Scenario: 命令行入口

- **WHEN** 以命令行启动主程序或测试套件
- **THEN** 系统 MUST 接受 `python -m myVision` 与 `python -m myVision.test`

#### Scenario: 旧入口不可用

- **WHEN** 使用 `python -m frigate` 启动
- **THEN** 系统 MUST 启动失败并给出可读原因

### Requirement: 运行时标识符跟随包名

系统 SHALL 让对外可见的运行时标识符以 `myVision` 为前缀，包括日志器名、统计键、线程名、进程名与按模块路径动态加载的内部模块。

#### Scenario: 日志器名

- **WHEN** 系统记录日志
- **THEN** 日志器名 MUST 以 `myVision` 开头

#### Scenario: 全系统统计键

- **WHEN** 系统发布全系统统计
- **THEN** 统计键 MUST 为 `myVision.full_system`

#### Scenario: 线程与进程名

- **WHEN** 系统创建工作线程或子进程
- **THEN** 其名称 MUST 以 `myVision` 开头

#### Scenario: 动态加载内部模块

- **WHEN** 系统按模块路径动态加载内部模块
- **THEN** 模块路径 MUST 以 `myVision` 开头

### Requirement: 日志服务名

系统 SHALL 以 `myVision` 作为主服务的日志服务名。日志读取接口 MUST 接受 `myVision`、`nginx` 与 `go2rtc`，对其他取值 MUST 拒绝并给出可读原因。

#### Scenario: 读取主服务日志

- **WHEN** 管理员以 `myVision` 请求主服务日志
- **THEN** 系统 MUST 返回主服务日志

#### Scenario: 旧服务名被拒绝

- **WHEN** 以 `frigate` 请求日志
- **THEN** 系统 MUST 拒绝该请求并给出可读原因

#### Scenario: 其他服务不受影响

- **WHEN** 管理员以 `nginx` 或 `go2rtc` 请求日志
- **THEN** 系统 MUST 返回对应服务的日志

### Requirement: 以 root 执行的服务标签

系统 SHALL 以 `myVision` 作为判断哪些服务以 root 执行的服务标签。`FRIGATE_ROOT_SERVICES` MUST 只匹配 `myVision`。

#### Scenario: 新标签生效

- **GIVEN** `FRIGATE_ROOT_SERVICES` 的取值为 `myVision`
- **WHEN** 系统判断主服务是否以 root 执行
- **THEN** 结果 MUST 为是

#### Scenario: 旧标签不生效

- **GIVEN** `FRIGATE_ROOT_SERVICES` 的取值为 `frigate`
- **WHEN** 系统判断主服务是否以 root 执行
- **THEN** 结果 MUST 为否

### Requirement: 旧配置键失效时的可读反馈

系统 SHALL 在启动时对已失效的旧配置给出可读提示，包括 `FRIGATE_ROOT_SERVICES` 中无法匹配任何已知服务标签的条目，以及 `logger.logs` 中以 `frigate.` 开头的键。提示 MUST NOT 阻止启动。

#### Scenario: 根服务变量含未知条目

- **GIVEN** `FRIGATE_ROOT_SERVICES` 含有无法匹配任何已知服务标签的条目
- **WHEN** 系统启动
- **THEN** 系统 MUST 记录一条可读警告，指出该条目不生效
- **AND** 系统 MUST 继续启动

#### Scenario: 日志级别键使用旧前缀

- **GIVEN** `logger.logs` 含有以 `frigate.` 开头的键
- **WHEN** 系统加载配置
- **THEN** 系统 MUST 记录一条可读警告，指出这些键不生效
- **AND** 这些键 MUST NOT 改变任何日志级别

#### Scenario: 新前缀生效

- **GIVEN** `logger.logs` 含有以 `myVision.` 开头的键
- **WHEN** 系统加载配置
- **THEN** 对应日志器的日志级别 MUST 生效

### Requirement: 协议常量与部署身份保持不变

系统 MUST 保持以下标识符不变：MQTT 主题与默认值、跨进程方法名与服务器名、Home Assistant 服务名、文档域名、`FRIGATE_` 开头的环境变量名、Linux 用户与组、部署路径、磁盘上的运行时清单目录。

#### Scenario: MQTT 主题与默认值

- **WHEN** 系统以默认配置连接 MQTT
- **THEN** 主题前缀与客户端标识 MUST 仍为 `frigate`

#### Scenario: 跨进程协议名

- **WHEN** 系统与对话智能体的 sidecar 通信
- **THEN** MCP 服务器名 MUST 仍为 `frigate`
- **AND** 工具名前缀 MUST 仍为 `mcp_frigate_`
- **AND** 跨进程方法名 MUST 仍为 `frigate/take_extra_user_messages`

#### Scenario: 部署路径与运行用户

- **WHEN** 系统在镜像或开发环境中运行
- **THEN** 工作目录、媒体目录与运行用户 MUST 保持现有取值

#### Scenario: 环境变量名

- **WHEN** 系统读取环境变量
- **THEN** 变量名 MUST 保持 `FRIGATE_` 前缀

#### Scenario: 已安装的运行时清单

- **GIVEN** 磁盘上的运行时清单目录里已有清单
- **WHEN** 系统读取运行时依赖清单
- **THEN** 系统 MUST 仍能从该目录读到这些清单

### Requirement: 默认数据库文件名与一次性迁移

系统 SHALL 以配置目录下的 `myVision.db` 作为默认数据库文件名。当配置没有显式设置 `database.path` 时，系统 MUST 在打开数据库之前做一次性改名：默认路径不存在而同目录的 `frigate.db` 存在时，系统 MUST 把 `frigate.db` 连同存在的 `-wal` 与 `-shm` 伴随文件改名为 `myVision.db`。迁移前的备份 MUST 仍是数据库同目录的 `backup.db`。系统 MUST NOT 删除任何数据库文件。

#### Scenario: 默认文件名

- **GIVEN** 配置没有显式设置 `database.path`，且配置目录里既没有 `myVision.db` 也没有 `frigate.db`
- **WHEN** 系统启动
- **THEN** 系统 MUST 使用配置目录下的 `myVision.db` 作为数据库文件

#### Scenario: 一次性迁移

- **GIVEN** 配置没有显式设置 `database.path`，`frigate.db` 存在且 `myVision.db` 不存在
- **WHEN** 系统启动
- **THEN** 系统 MUST 把 `frigate.db` 连同存在的 `-wal` 与 `-shm` 伴随文件改名为 `myVision.db`
- **AND** 系统 MUST 打开改名后的 `myVision.db`
- **AND** 迁移前的备份 MUST 为数据库同目录的 `backup.db`

#### Scenario: 显式路径不受影响

- **GIVEN** 配置显式设置了 `database.path`
- **WHEN** 系统启动
- **THEN** 系统 MUST NOT 改名任何文件
- **AND** 系统 MUST 使用显式设置的路径

#### Scenario: 目标已存在

- **GIVEN** 配置没有显式设置 `database.path`，`myVision.db` 与 `frigate.db` 同时存在
- **WHEN** 系统启动
- **THEN** 系统 MUST 打开 `myVision.db`
- **AND** 系统 MUST NOT 改名或删除 `frigate.db`
- **AND** 系统 MUST 记录一条可读警告，指出旧数据库文件未被迁移

### Requirement: 仓库内的包路径引用一致

仓库里的文档、规格、脚本与注释 MUST 用 `myVision/` 引用包内路径。文档站的包相关路由 MUST 使用 `/myVision/`，旧路由 MUST NOT 继续存在。

#### Scenario: 源码路径引用

- **WHEN** 文档、规格、脚本或注释引用包内文件路径
- **THEN** 该路径 MUST 以 `myVision/` 开头

#### Scenario: 残留审计

- **WHEN** 对仓库做残留审计
- **THEN** MUST NOT 存在指向包目录的 `frigate/` 源码路径
- **AND** MUST NOT 存在指向本包的 `frigate.` 模块路径
- **AND** 保持不变的协议常量与部署身份 MUST 不在审计的清除范围内

#### Scenario: 文档路由

- **WHEN** 用户访问文档站里与本包相关的页面
- **THEN** 路由 MUST 以 `/myVision/` 开头
- **AND** 以 `/frigate/` 开头的旧路由 MUST NOT 继续存在
