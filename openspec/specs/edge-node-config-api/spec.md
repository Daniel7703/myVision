# edge-node-config-api Specification

## Purpose

定义管理员通过控制面 API 管理 Site 与边缘节点持久化配置的行为，确保配置读取完整、写入经过校验且原子生效，并与运行时配置和期望状态版本保持一致。

## Requirements

### Requirement: 管理员专用配置接口

Site 与边缘节点配置管理接口 SHALL 仅允许管理员角色访问；未认证请求 MUST 返回 401，已认证但无管理员权限的请求 MUST 返回 403，且拒绝访问时不得读取或修改配置。

#### Scenario: 未认证用户访问配置接口
- **WHEN** 未登录客户端请求 Site 或边缘节点配置管理接口
- **THEN** 系统返回 401 响应且不修改配置

#### Scenario: 非管理员用户访问配置接口
- **WHEN** 非管理员用户请求创建、更新或删除 Site 或边缘节点配置
- **THEN** 系统返回 403 响应且不修改配置

### Requirement: 完整字段读取

站点查询接口 SHALL 返回可编辑的 Site 完整字段，包括名称、语义搜索、保留策略、容量预算和容量告警阈值；边缘节点配置查询接口 SHALL 返回完整 `EdgeNodeConfig` 字段，不存在的 Site 或节点配置 MUST 返回 404。

#### Scenario: 读取 Site 完整配置
- **WHEN** 管理员查询已配置的 Site
- **THEN** 响应包含该 Site 的 `name`、`semantic_search`、`retention_policy`、`capacity_budget` 和 `capacity_alert_thresholds` 字段

#### Scenario: 读取边缘节点配置
- **WHEN** 管理员查询已配置的边缘节点配置
- **THEN** 响应包含该节点的 `site`、`capabilities` 和 `capacity_budget` 字段

#### Scenario: 查询不存在的配置
- **WHEN** 管理员查询不存在的 Site ID 或边缘节点 ID
- **THEN** 系统返回 404 响应

### Requirement: Site 配置创建与更新

`PUT /api/sites/{site_id}` SHALL 创建或完整替换指定 Site 的配置，并按现有配置模型校验字段取值范围与组合约束；校验失败时 MUST 返回 400 且不得修改现有配置。

#### Scenario: 创建或更新 Site 配置
- **WHEN** 管理员向 `PUT /api/sites/{site_id}` 提交合法的 Site 完整配置
- **THEN** 系统持久化该配置并返回更新后的 Site 配置

#### Scenario: 拒绝非法的保留策略
- **WHEN** 管理员提交 `template` 为 `custom` 但缺少或给出非法 `retention_days` 的保留策略
- **THEN** 系统返回 400 响应、指出出错的字段路径且保持原配置不变

### Requirement: 边缘节点配置创建与更新

`PUT /api/edge-nodes/{node_id}` SHALL 创建或完整替换指定边缘节点配置，接受所属 Site、能力列表和容量预算；所属 Site 允许为空，但非空时 MUST 引用已存在的 Site。

#### Scenario: 创建或更新边缘节点配置
- **WHEN** 管理员向 `PUT /api/edge-nodes/{node_id}` 提交引用现有 Site 的合法边缘节点配置
- **THEN** 系统持久化该节点配置并返回更新后的配置

#### Scenario: 拒绝引用不存在的 Site
- **WHEN** 管理员提交的 `site` 指向不存在的 Site
- **THEN** 系统返回 400 响应且不修改任何配置

### Requirement: 配置删除与引用保护

Node 配置与 Site 配置删除接口 SHALL 删除对应持久化配置；当 Site 仍被摄像头或边缘节点引用时 MUST 返回 409 并保留原配置，删除不存在的配置 MUST 返回 404。

#### Scenario: 删除未被引用的 Site
- **WHEN** 管理员删除未被任何摄像头或边缘节点引用的 Site
- **THEN** 系统删除该 Site 配置并返回成功

#### Scenario: 拒绝删除被引用的 Site
- **WHEN** 管理员删除仍被边缘节点或摄像头引用的 Site
- **THEN** 系统返回 409 响应、说明引用冲突并保留原 Site 配置

#### Scenario: 删除边缘节点配置
- **WHEN** 管理员删除已配置的边缘节点
- **THEN** 系统删除该边缘节点配置且不隐式删除节点运行态历史记录

### Requirement: 配置写入原子性与并发保护

配置变更 SHALL 在文件锁保护下原子写入 YAML；任何校验、写入或运行时刷新失败时 MUST 回滚并保持磁盘与运行时配置不变；基于过期配置版本的修改 MUST 返回 409 且不得覆盖较新配置。

#### Scenario: 基于过期版本提交修改
- **WHEN** 客户端携带的预期配置版本与当前配置版本不一致时提交配置变更
- **THEN** 系统返回 409 响应且配置保持不变

#### Scenario: 写入失败时原子回滚
- **WHEN** 一次 Site 或边缘节点配置更新在写入或应用阶段失败
- **THEN** 系统恢复到更新前的配置内容，磁盘配置与运行时配置均不留下部分变更

#### Scenario: 配置锁被占用
- **WHEN** 其他进程持有配置更新锁超过等待时间
- **THEN** 系统返回 503 响应且不修改配置

### Requirement: 运行时刷新与期望状态联动

配置写入成功后 SHALL 立即刷新运行时配置、递增配置版本并发布配置变更通知，使相关节点下一次查询期望状态时获得新的期望版本；响应 MUST 指示是否需要重启。

#### Scenario: 配置成功变更后刷新运行时配置
- **WHEN** 管理员成功创建、更新或删除 Site 或边缘节点配置
- **THEN** 系统返回成功响应及是否需要重启的指示，后续配置版本和期望状态版本反映该变更

#### Scenario: 配置变更触发新的期望状态
- **WHEN** 修改了影响某边缘节点期望状态的 Site 或节点配置
- **THEN** 该节点后续查询 desired-state 时获得更新后的期望版本或变更后的期望配置

### Requirement: 配置写入错误响应

配置管理接口的失败响应 SHALL 使用 4xx 或 503 状态码并返回一致的错误结构，包含出错的配置字段路径和不含敏感值的可读原因，不得返回部分写入结果。

#### Scenario: 字段校验失败返回字段路径
- **WHEN** 管理员提交的 Site 或边缘节点配置包含非法字段值
- **THEN** 错误响应包含失败字段路径和可读原因，且不包含配置中的敏感值或密钥

#### Scenario: 空更新请求
- **WHEN** 管理员提交没有有效配置字段的更新请求
- **THEN** 系统返回 400 响应且不修改配置
