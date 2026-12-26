# edge-node-runtime-api Specification

## Purpose

定义管理员注销运行时节点的接口行为，确保注销操作经过权限校验和活动租约/排空状态保护，并且不修改持久化配置或期望状态历史。

## Requirements

### Requirement: 管理员专用运行时节点注销接口

`DELETE /api/nodes/{node_id}` SHALL 仅允许管理员角色访问；未认证请求 MUST 返回 401，已认证但无管理员权限的请求 MUST 返回 403，且拒绝访问时不得删除或修改任何节点记录。

#### Scenario: 未认证用户请求注销节点
- **WHEN** 未登录客户端请求 `DELETE /api/nodes/{node_id}`
- **THEN** 系统返回 401 响应且节点记录保持不变

#### Scenario: 非管理员用户请求注销节点
- **WHEN** 已认证但非管理员的用户请求 `DELETE /api/nodes/{node_id}`
- **THEN** 系统返回 403 响应且节点记录保持不变

### Requirement: 注销已注册运行时节点

当目标节点存在且未处于排空状态且没有活动摄像头租约时，`DELETE /api/nodes/{node_id}` SHALL 删除对应的运行时节点注册记录并返回成功响应；成功响应 MUST 包含 `success: true`、`node_id` 和 `deleted: true`。注销后该节点 MUST 从节点列表查询中消失，针对该节点的状态查询 MUST 返回 404。

#### Scenario: 成功注销空闲运行时节点
- **WHEN** 管理员删除一个已注册、未排空且无活动摄像头租约的运行时节点
- **THEN** 系统返回 200 成功响应，后续节点列表不再包含该节点且单节点查询返回 404

#### Scenario: 重新注册已注销节点
- **WHEN** 管理员在节点注销后再次以相同 `node_id` 注册节点
- **THEN** 系统创建新的运行时注册记录并恢复节点查询与生命周期操作

### Requirement: 活动租约与排空状态保护

当目标节点正在排空或仍持有未过期活动摄像头租约时，`DELETE /api/nodes/{node_id}` MUST 返回 409 冲突响应且保留运行时节点记录；错误响应 SHALL 使用结构化错误格式并在 `error` 中提供 `code: "node_in_use"`、当前 `draining` 状态和占用该节点的活动摄像头 ID 列表。管理员取消排空或迁移/释放全部活动租约后，MUST 可以成功注销该节点。

#### Scenario: 节点持有活动摄像头租约
- **WHEN** 管理员删除仍持有活动摄像头租约的运行时节点
- **THEN** 系统返回 409 响应、列出活动摄像头 ID，并保留节点注册记录

#### Scenario: 节点正在排空
- **WHEN** 管理员删除处于 draining 状态的运行时节点
- **THEN** 系统返回 409 响应并保留节点注册记录，取消排空或完成迁移后可再次删除

### Requirement: 运行时节点注销错误响应

注销不存在或非法标识符的节点 MUST 返回 404 或 400，节点注册表不可用 MUST 返回 503；错误响应 SHALL 使用与规模配置写入接口一致的 `{success: false, message, error: {code, message, ...}}` 结构，且不得泄露敏感数据或产生部分删除。

#### Scenario: 注销不存在的节点
- **WHEN** 管理员请求注销未注册的节点 ID
- **THEN** 系统返回 404 响应，错误码为 `not_found`，且其他节点不受影响

#### Scenario: 节点注册表不可用
- **WHEN** 节点注册表已关闭或无法完成删除操作
- **THEN** 系统返回 503 响应，错误码为 `registry_unavailable`，且不返回成功结果

### Requirement: 运行时记录与持久化配置隔离

注销运行时节点 SHALL 仅删除节点注册记录，不得修改 YAML 中的 `edge_nodes` 或 `sites` 配置、期望状态历史或租约历史；存在持久化 EdgeNode 配置的节点注销后，配置查询接口 MUST 继续返回该配置，期望状态查询 SHALL 继续按现有配置语义工作，重新注册后恢复运行时状态展示。

#### Scenario: 注销已配置的运行时节点
- **WHEN** 管理员注销同时存在 `edge_nodes` 持久化配置的运行时节点
- **THEN** 运行时节点列表不再包含该节点，但 EdgeNode 配置列表和期望状态历史保持不变

#### Scenario: 删除运行时节点不修改配置文件
- **WHEN** 管理员成功注销运行时节点
- **THEN** 配置文件内容、配置版本以及 Site/EdgeNode 配置查询结果保持不变
