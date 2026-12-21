# brand-camera-provider Specification

## Purpose

定义品牌云账号摄像头的接入能力：系统通过受支持的品牌 provider 发现账号下的摄像头、把它们接入现有 go2rtc 实时流，并按需拉取事件片段，同时规定能力缺失、认证失败与 provider 故障时的可读失败语义和凭据保护边界。

## Requirements

### Requirement: provider 注册表与能力声明

系统 SHALL 维护一份显式的受支持品牌 provider 注册表，并为每个 provider 声明其支持的能力（发现摄像头、实时流、事件片段）。系统 MUST 只对注册表内的 provider 提供接入入口，未声明支持的能力 MUST 被拒绝并给出可读原因。

#### Scenario: 查看受支持 provider 与能力

- **WHEN** 管理员打开品牌摄像头接入入口
- **THEN** 系统 MUST 列出注册表中的 provider
- **AND** MUST 标明每个 provider 支持的能力

#### Scenario: 请求未注册的 provider

- **WHEN** 管理员或接口请求一个未在注册表中的品牌
- **THEN** 系统 MUST 拒绝该请求
- **AND** MUST 返回说明该品牌当前不受支持的可读原因
- **AND** MUST NOT 创建任何账号配置或摄像头配置

#### Scenario: 请求未声明的能力

- **WHEN** 管理员对一个未声明事件片段能力的 provider 请求拉取事件片段
- **THEN** 系统 MUST 拒绝该操作
- **AND** MUST 说明该 provider 不支持该能力
- **AND** MUST NOT 用空结果冒充成功

### Requirement: 品牌账号凭据类型化与脱敏

每个 provider SHALL 声明其账号凭据的字段类型（如用户名、密码、令牌、区域或主机）。凭据 MUST 默认打码，MUST 在配置接口响应和任何导出中脱敏，MUST NOT 出现在日志、错误消息或非管理员响应中。

#### Scenario: 配置接口返回脱敏凭据

- **WHEN** 已认证用户读取包含品牌账号的配置
- **THEN** 每个凭据字段 MUST 被替换为固定掩码
- **AND** 响应 MUST NOT 包含原始凭据或可逆的凭据编码

#### Scenario: 日志与错误不含凭据

- **WHEN** provider 认证失败，或系统解析包含品牌账号的配置
- **THEN** 日志和错误消息 MUST NOT 包含原始凭据
- **AND** 错误 MUST 只指出账号标识和失败原因类别

#### Scenario: 导出不含凭据

- **WHEN** 管理员导出配置或诊断信息
- **THEN** 导出内容 MUST 使用与配置接口一致的掩码
- **AND** MUST NOT 包含原始凭据

#### Scenario: 未修改的掩码保持原值

- **WHEN** 管理员提交配置时凭据字段仍是未修改的掩码
- **THEN** 系统 MUST 保留已保存的原始凭据
- **AND** MUST NOT 把掩码写入配置

### Requirement: 品牌摄像头发现

系统 SHALL 允许管理员使用已配置的品牌账号发现摄像头，并返回每个摄像头的稳定设备标识、显示名称和可用状态。发现作用域（账号或局域网）MUST 由 provider 声明并对管理员可见，发现失败 MUST 返回可读原因。

#### Scenario: 发现成功

- **WHEN** 管理员对一个凭据有效的账号发起发现
- **THEN** 系统 MUST 返回该作用域内可见的摄像头清单
- **AND** 每个条目 MUST 包含稳定设备标识、显示名称和可用状态

#### Scenario: 认证失败

- **WHEN** 账号凭据无效、过期或被撤销
- **THEN** 发现 MUST 失败
- **AND** MUST 返回可读的认证失败原因
- **AND** MUST NOT 返回部分或猜测的摄像头清单

#### Scenario: 发现失败不影响已有摄像头

- **WHEN** 某个品牌账号的发现请求失败或超时
- **THEN** 已有摄像头的实时流、检测和录像 MUST 保持不变
- **AND** 系统 MUST NOT 写入任何摄像头配置或 go2rtc 流

### Requirement: 品牌摄像头实时流接入

系统 SHALL 通过现有 go2rtc 把发现到的品牌摄像头接入为实时流，并创建消费该流本地 restream 的摄像头配置。系统 MUST NOT 为品牌摄像头引入第二条取流通道。

#### Scenario: 接入后通过本地 restream 工作

- **WHEN** 管理员选择一个发现到的摄像头并确认接入
- **THEN** 系统 MUST 创建或复用对应的 go2rtc 流
- **AND** 摄像头 MUST 通过该流的本地 restream 进行检测和录像
- **AND** 该摄像头的 ffmpeg 输入 MUST 包含 detect 和 record 角色

#### Scenario: 名称冲突

- **WHEN** 管理员使用的摄像头名称已存在，或同名 go2rtc 流已存在
- **THEN** 系统 MUST 拒绝创建
- **AND** MUST 说明冲突对象
- **AND** MUST NOT 覆盖已有摄像头或流

#### Scenario: 取流失败

- **WHEN** provider 无法为所选设备建立实时流
- **THEN** 系统 MUST 返回可读原因
- **AND** MUST NOT 留下部分摄像头配置或孤立 go2rtc 流

### Requirement: 品牌接入复用现有配置写入流程

品牌账号与品牌摄像头的创建和修改 SHALL 复用现有配置写入流程，执行完整配置校验、文件锁、原子写入和运行时配置切换，只提交实际修改的字段，并在任一步失败时回滚。系统 MUST NOT 引入第二条配置写入路径。

#### Scenario: 校验失败不写入

- **WHEN** 提交的品牌账号或摄像头配置无法通过完整配置校验
- **THEN** 系统 MUST 拒绝写入
- **AND** MUST 保留旧配置文件
- **AND** MUST 返回可读的字段错误

#### Scenario: 写入或重载失败时回滚

- **WHEN** 配置写入成功但 go2rtc 更新或服务重载失败
- **THEN** 系统 MUST 回滚已写入的配置和流
- **AND** MUST 恢复旧的服务状态
- **AND** MUST 向管理员报告失败原因

#### Scenario: 只提交变更字段

- **WHEN** 管理员只修改品牌账号的一个字段
- **THEN** 系统 MUST 只写入该字段的变更
- **AND** MUST NOT 改写其他账号字段或其他摄像头的配置

### Requirement: 事件片段拉取与媒体管理复用

系统 SHALL 允许管理员按需拉取品牌摄像头的事件片段，并把片段纳入现有媒体管理。片段的存储位置、保留与清理策略和访问控制 MUST 与现有媒体文件一致，MUST NOT 绕过现有权限。

#### Scenario: 片段纳入现有保留与清理

- **WHEN** 系统成功拉取一段事件片段
- **THEN** 片段 MUST 存放在现有媒体管理目录下
- **AND** MUST 受现有保留与清理策略约束
- **AND** 现有清理或重置操作 MUST NOT 遗留该片段

#### Scenario: 片段访问受现有权限约束

- **WHEN** 无权访问该摄像头媒体的用户请求该片段
- **THEN** 系统 MUST 拒绝该请求
- **AND** MUST NOT 返回片段内容或可直接下载的地址

#### Scenario: 拉取失败不产生孤立文件

- **WHEN** 片段下载中断或 provider 返回错误
- **THEN** 系统 MUST 返回可读原因
- **AND** MUST 清理本次产生的部分文件
- **AND** MUST NOT 把该片段登记为可用媒体

### Requirement: provider 故障隔离

单个 provider 的服务中断、认证失败或限流 MUST NOT 影响其他摄像头的实时流、检测和录像，也 MUST NOT 阻塞其他 provider 的操作。故障 MUST 以可读状态呈现。

#### Scenario: 单个账号失效

- **WHEN** 某个品牌账号的凭据失效或服务不可达
- **THEN** 该账号下的摄像头 MUST 显示可读的故障状态
- **AND** 其他摄像头的检测和录像 MUST 继续正常工作

#### Scenario: 故障期间不阻塞其他操作

- **WHEN** 某个 provider 的请求正在超时或重试
- **THEN** 其他 provider 的发现、接入和片段拉取 MUST 仍可完成
- **AND** 系统 MUST NOT 因单个 provider 超时而返回整体失败

#### Scenario: 恢复后重新可用

- **WHEN** provider 服务恢复，或管理员更新凭据后重试
- **THEN** 该账号下的摄像头 MUST 能重新建立实时流
- **AND** 系统 MUST NOT 要求管理员重建摄像头配置

### Requirement: 仅使用官方或文档化接口

provider MUST 只使用品牌官方接口或厂商文档化的本地接口，MUST NOT 使用逆向、抓取或未授权的访问方式。接口不可用或功能缺失时，系统 MUST 明确报告，MUST NOT 用模拟数据或静默降级伪装成成功。

#### Scenario: 接口不可用时明确报告

- **WHEN** provider 依赖的接口不可用或版本不满足要求
- **THEN** 系统 MUST 返回说明该能力当前不可用的可读原因
- **AND** MUST NOT 返回空结果或模拟数据冒充成功

#### Scenario: 能力缺失时不伪造

- **WHEN** 某型号或固件不支持实时流或事件片段
- **THEN** 系统 MUST 把该能力标记为不可用
- **AND** MUST 说明缺失的能力和原因
- **AND** MUST NOT 用其他来源的数据替代

### Requirement: provider 约束对管理员可见

系统 SHALL 为每个 provider 展示其已知约束，包括支持范围、必需版本、网络要求和能力缺口，并 MUST 在接入前对管理员可见。约束不满足时 MUST 给出可读提示。

#### Scenario: 接入前展示约束

- **WHEN** 管理员选择某个 provider 准备接入
- **THEN** 界面 MUST 展示该 provider 的支持范围、必需条件和已知限制
- **AND** MUST 标明该 provider 不支持的能力

#### Scenario: 约束不满足

- **WHEN** 目标设备型号、固件或网络条件不满足 provider 约束
- **THEN** 系统 MUST 给出可读提示并说明缺失条件
- **AND** MUST NOT 把该摄像头显示为可正常接入
