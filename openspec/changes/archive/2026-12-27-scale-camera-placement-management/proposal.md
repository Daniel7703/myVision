# Proposal

## Why

当前摄像头只能通过 `site` 归属到站点，运行时执行节点只能依赖内部租约，管理员既没有公开 API 也没有前端入口完成首次绑定、迁移或释放；同时节点能力、调度候选、容量过滤、迁移重试和保留策略等规模管理能力仍缺少可视化与操作闭环，导致创建站点和节点后无法在 UI 中观察摄像头实际运行位置。

## What Changes

- 保持 Site 作为静态配置与策略归属，Node 作为运行时执行位置，不将运行时节点硬编码为摄像头的静态归属。
- 为摄像头增加可选的节点亲和配置：硬性 `required_node_id`、软性 `preferred_node_id` 和 `required_capabilities`，并在配置校验、调度器、调度预检和运行时调度中生效；任何亲和规则都不能绕过健康、隔离、排空和容量约束。
- 新增管理员摄像头位置管理 API：查询当前位置与租约状态、首次分配节点、迁移或重绑节点、释放当前租约；现有 `/migrations` 扩展为复用同一调度需求与源节点期望状态同步。
- 修复位置变更后的期望状态一致性：分配、迁移、排空、过期重分配和释放后，目标节点与源节点的期望状态及 `camera_allocations` 必须与有效租约一致。
- 在规模管理 UI 增加管理员专用的摄像头位置区域和节点运行信息：展示已绑定与未绑定摄像头、节点租约摄像头、配置与运行时能力标签，提供分配、迁移、释放确认对话框及调度预检、阻塞原因、冲突/503 本地化错误、焦点恢复与中英文文案。
- 补齐规模管理观测与操作缺口：
  - 容量区域支持站点、节点、摄像头和时间窗口过滤，并展示调度器状态、节点容量使用、资格与阻塞原因。
  - 迁移区域支持来源节点、目标节点、结果和数量过滤，提供管理员确认后重新分配过期租约的操作与结果反馈。
  - 节点区域支持查看并更新运行时应报能力标签。
  - 容量或站点区域增加只读有效保留策略查看器，支持站点与摄像头过滤。
  - 索引区域增加媒体索引节点、类型和可用性过滤。
- 更新相关后端测试、前端单元测试、Playwright mock 与桌面/移动端用例、配置翻译、API 鉴权规范与规模管理文档。
- 后续审计中未纳入本次变更的能力包括：独立站点成员批量编辑页面、语义索引重建/补建任务入口、告警确认与静默、审计日志查看、节点运行时指标时间序列图以及媒体播放可用性巡检操作。这些能力需要额外后端接口，建议作为后续独立变更。

## Capabilities

### New Capabilities

- `camera-placement-management`: 摄像头位置约束、容量感知调度与亲和规则、管理员位置 API、租约分配/迁移/释放及期望状态一致性。
- `scale-placement-ui`: 规模管理中的摄像头位置管理界面、节点已绑定摄像头和能力展示、分配/迁移/释放对话框、调度预检、本地化与可访问性行为。
- `scale-operations-ui`: 规模管理容量与调度观测、迁移过滤与过期重分配操作、运行时能力维护、保留策略查看和媒体索引过滤。

### Modified Capabilities

- 无。现有相关能力位于本次变更前尚未归档的变更中，本变更以新的能力规格独立描述新增行为，不修改主规格目录中的现有能力。

## Impact

- 后端：`myVision/config/camera/camera.py`、`myVision/config/scale.py`、`myVision/scale/scheduler.py`、`myVision/scale/ownership.py`、`myVision/scale/leases.py`、`myVision/scale/desired_state.py`、`myVision/scale/config_state.py`、`myVision/api/app.py` 及配置校验与序列化代码。
- 前端：`web/src/api/scale.ts`、`web/src/views/system/ScaleManagementMetrics.tsx`、`web/src/views/system/scale/` 下的新增表单与对话框、`web/public/locales/en/views/system.json`、`web/public/locales/zh-CN/views/system.json`。
- API：新增管理员位置管理路由并扩展现有调度、迁移和节点能力响应；新增路由需要同步更新 `docs/static/frigate-api.yaml`。
- 配置：摄像头配置新增可选位置亲和字段，配置字段翻译需要重新生成；现有未配置亲和字段的摄像头保持兼容。
- 测试与文档：补充后端单元/HTTP 测试、前端单元测试、Playwright mock 与规格测试，更新 `docs/docs/configuration/scale.md`。
