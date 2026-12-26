# Proposal

## Why

当前集群部署已经具备节点注册、能力上报、cordon、drain 和期望状态查询等控制面接口，但运维人员只能通过手工编辑 YAML 配置或直接调用 API 完成管理。前端「系统 → 规模管理」页面只提供只读状态展示，无法注册边缘节点、维护 Site 与节点配置、执行隔离/排空操作或查看期望状态收敛详情，导致集群运维门槛高、操作容易出错且缺少可追踪的界面反馈。

## What Changes

- 新增管理员专用的 Site 与边缘节点配置管理 API，支持读取、创建、编辑和删除 `sites`、`edge_nodes` 配置，覆盖 Site 的名称、语义搜索、保留策略、容量预算与容量告警阈值，以及边缘节点的所属 Site、能力列表与容量预算等完整字段。
- 配置写入复用现有配置持久化与校验机制，保证原子提交、失败回滚、引用完整性校验、并发冲突保护和运行时配置刷新，并在成功后更新配置版本，使边缘节点期望状态能够随配置变更重新生成。
- 扩展前端「系统 → 规模管理」页面，在现有 Sites 和 Nodes 面板中加入 Site 新建/编辑/删除、边缘节点配置新建/编辑/删除、节点注册、cordon/uncordon、drain/取消 drain 和 drain 进度展示入口。
- 在 Nodes 面板增加按节点查看期望状态的能力，展示期望版本、已应用版本、配置版本、ETag、收敛状态、待处理变更、条件、错误信息和最近上报时间，并支持手动刷新。
- 复用已有节点注册、能力更新、cordon、drain、期望状态查询接口以及上一变更定义的节点运行态与拓扑语义，不重复实现控制面调度和边缘 reconciler。
- 所有新增界面文案使用 i18n（英文与简体中文），交互、卡片、标签页、筛选器和状态徽标保持与「系统 → 存储/摄像头」等页面一致，并补充管理接口与前端交互的自动化测试。

## Capabilities

### New Capabilities

- `edge-node-config-api`: 定义管理员通过控制面 API 管理 Site 与边缘节点持久化配置的行为，包括完整字段读取、创建/编辑/删除、引用校验、原子写入、并发冲突处理和运行时配置同步。
- `edge-node-management-ui`: 定义管理员在前端规模管理页面管理 Site、边缘节点配置、节点注册、节点 cordon/drain 生命周期操作以及查看 desired-state 收敛详情的界面行为。

### Modified Capabilities

无。

## Impact

- 后端：扩展 `myVision/api/app.py` 的站点与节点配置路由，复用 `myVision/api/config_write.py`、`myVision/api/config_util.py` 的配置校验、原子写入和运行时刷新能力，必要时补充 `myVision/config/scale.py` 的字段校验辅助；保持全部管理接口仅管理员可访问。
- API 与契约：新增管理员配置管理接口并扩展站点返回字段，需要同步更新 API 文档与 OpenAPI 鉴权标注；节点注册、能力更新、cordon、drain 与 desired-state 查询接口保持向后兼容。
- 前端：重构 `web/src/views/system/ScaleManagementMetrics.tsx` 并拆分必要的表单、确认对话框和期望状态详情组件，新增 API 类型/请求封装；所有文案写入 `web/public/locales/en` 与 `web/public/locales/zh-CN` 的 `views/system` 命名空间。
- 配置与部署：不改变现有单机默认行为，未配置 `sites`/`edge_nodes` 时页面保持空状态；配置保存后按现有部署语义刷新运行时配置，必要时提示需要重启的场景。
- 测试与文档：补充后端管理 API 的权限、校验、原子回滚、并发冲突和运行时刷新测试，补充前端组件/端到端交互验证，并更新规模部署与配置文档。
