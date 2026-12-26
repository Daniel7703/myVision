# Proposal

## Why

当前规模管理页面已经支持注册运行时节点以及 cordon、drain 等生命周期操作，但管理员无法注销已经注册的运行时节点。误注册、节点下线或测试节点残留后只能手工修改 SQLite 数据库，既容易遗漏关联状态，也无法通过界面获得明确的确认和错误反馈。例如节点仅存在于 `NodeRegistry` 运行态记录中而未配置持久化 EdgeNode 配置时，界面没有可用的删除入口。

## What Changes

- 新增管理员专用接口 `DELETE /api/nodes/{node_id}`，用于注销 `NodeRegistry` 中的运行时节点记录。
- 在 `NodeRegistry` 中增加受锁保护的节点注销方法；接口返回成功结果，并对未知节点、非法标识符、节点仍在排空或持有活动摄像头租约、注册表不可用分别返回 404、400、409、503。
- 删除运行时节点前检查排空状态和活动摄像头租约，存在活动租约或正在 drain 时拒绝删除并返回当前占用信息，避免产生孤儿租约或中断迁移。
- 注销只移除运行时注册记录，不删除 YAML 中的 `edge_nodes` 配置、期望状态历史或租约历史；已配置节点在重新注册前仍保持配置，但运行时列表不再显示该节点且调度候选视为不健康。
- 在前端「系统 → 规模管理 → 节点」的运行时节点行增加管理员专用的删除按钮和确认对话框，支持提交中禁用、取消不发起请求、成功提示并刷新节点列表、409/404/503/401/403 的本地化错误反馈以及焦点恢复。
- 补充中英文文案、后端单元与 HTTP 接口测试、前端 Playwright 流程测试、API 鉴权规范与规模管理文档。

## Capabilities

### New Capabilities

- `edge-node-runtime-api`: 定义管理员注销运行时节点接口及其删除保护、错误响应和与持久化配置/期望状态历史的隔离语义。
- `edge-node-management-ui`: 在现有规模管理界面能力（由未归档的 `edge-node-management-ui` 变更定义）中增加运行时节点删除/注销操作、确认流程和本地化反馈要求。

### Modified Capabilities

无。

## Impact

- 后端：`myVision/scale/node_registry.py` 新增节点注销能力，`myVision/scale/ownership.py` 增加活动租约与 drain 保护，`myVision/api/app.py` 新增管理员 `DELETE /api/nodes/{node_id}` 路由及结构化错误映射。
- API 与契约：新增删除接口并更新 `docs/static/frigate-api.yaml` 的鉴权标注；现有节点注册、心跳、能力更新、cordon、drain、期望状态和配置接口保持向后兼容。
- 前端：`web/src/api/scale.ts` 增加删除请求封装，`web/src/views/system/scale/NodeLifecycleDialogs.tsx` 与 `web/src/views/system/ScaleManagementMetrics.tsx` 增加确认对话框和操作按钮，`web/public/locales/en` 与 `web/public/locales/zh-CN` 的 `views/system` 命名空间补充文案。
- 配置与部署：不修改 YAML 配置格式，不改变单机默认行为，不新增数据库迁移；删除运行时节点不会删除配置或历史记录。
- 测试与文档：补充 NodeRegistry 单元测试、HTTP API 权限与冲突测试、Playwright 管理流程测试，并更新 `docs/docs/configuration/scale.md`。
