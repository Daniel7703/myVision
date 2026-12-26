# Design

## Context

运行时节点注册记录保存在 `NodeRegistry` 管理的 `scale_node_registry` 表中，节点注册、心跳、能力更新、cordon、uncordon、drain、取消 drain 以及期望状态查询接口均位于 `myVision/api/app.py`。`OwnershipCoordinator` 持有 `NodeRegistry`、`CameraLeaseManager` 和运行时配置，负责摄像头租约分配、迁移与 drain 进度。当前 `NodeRegistry` 只有注册、查询和更新方法，没有删除或注销能力，`DELETE /api/nodes/{node_id}` 返回 405。

持久化 `sites`/`edge_nodes` 配置由上一变更的配置写入接口维护，删除 EdgeNode 配置时明确保留运行时节点记录与期望状态历史；本变更需要反向提供独立的运行时节点注销能力，并保持同样的隔离语义。前端 `System -> Scale -> Nodes` 面板已经展示运行时节点列表以及 Desired state、Cordon/Uncordon、Drain 等管理员操作，但运行时节点行没有删除入口。本设计参见 `proposal.md` 与 `specs/` 中的行为要求。

## Goals / Non-Goals

**Goals:**

- 提供管理员专用、可审计且幂等语义清晰的运行时节点注销接口。
- 在注销前原子检查活动摄像头租约和 drain 状态，防止产生孤儿租约或中断迁移。
- 明确区分“删除运行时节点注册”与“删除持久化 EdgeNode 配置”，不修改 YAML、期望状态历史或租约历史。
- 在现有 Scale 管理界面中提供与其它破坏性操作一致的确认、提交状态、错误反馈、焦点恢复和列表刷新体验。
- 保持现有节点 API、调度协议、配置格式和数据库 schema 向后兼容。

**Non-Goals:**

- 不实现级联释放活动租约、强制中断正在进行的迁移或删除摄像头配置。
- 不修改 YAML `edge_nodes`/`sites` 配置，不改变期望状态生成或边缘侧 reconciler 协议。
- 不新增数据库表或迁移脚本。
- 不改变现有节点注册、心跳、能力更新、cordon 和 drain 接口的请求/响应格式。
- 不实现节点批量注销或自动过期清理策略。

## Decisions

### 决策 1：新增管理员专用 `DELETE /api/nodes/{node_id}` 并使用结构化响应

在 `myVision/api/app.py` 增加管理员路由 `DELETE /api/nodes/{node_id}`，通过现有 `require_role(["admin"])` 依赖保证 401/403。成功响应返回 200 和 `{ "success": true, "node_id": "<id>", "deleted": true }`。错误响应统一使用与规模配置写入接口一致的 `{ "success": false, "message": "...", "error": { "code": "...", "message": "...", ... } }` 结构：非法标识符为 400 `validation_error`，未知节点为 404 `not_found`，节点占用/排空为 409 `node_in_use`，注册表不可用或已关闭为 503 `registry_unavailable`。

替代方案是沿用旧节点路由的 `HTTPException(detail=...)`，但新管理界面使用 `ScaleApiError` 解析结构化错误以提供字段/错误码级本地化反馈；新接口采用结构化响应可避免前端针对不同路由维护两套错误解析。旧节点路由保持不变以兼容现有客户端和测试。

### 决策 2：`NodeRegistry` 提供受锁保护的注销方法

在 `myVision/scale/node_registry.py` 增加 `unregister(node_id)`（或等价命名）方法：验证标识符、获取数据库锁、确认注册表未关闭、查询目标记录并在不存在时抛出 `NodeNotFoundError`、执行单条 `DELETE FROM scale_node_registry WHERE node_id = ?` 并提交事务，返回被删除的记录或 `True`。该方法不触碰 `desired_state_nodes`、租约表、历史表或 YAML 配置。

注销后，现有 `GET /nodes` 不再返回该节点，`GET /nodes/{node_id}` 返回 404，心跳/能力更新/生命周期操作返回 404；使用相同 `node_id` 再次注册会创建全新的运行时记录。配置中的 `edge_nodes` 条目仍保留，`build_node_candidates` 在注册表缺少状态时按现有逻辑将该节点标记为不健康，期望状态接口仍可基于配置查询。

替代方案是在 API 层直接执行 SQL 删除，但会绕过 `NodeRegistry` 的锁、关闭状态和错误契约，因此不采用。

### 决策 3：通过 `OwnershipCoordinator` 原子检查活动租约与排空状态

在 `myVision/scale/ownership.py` 增加协调器级注销入口（例如 `unregister_node(node_id)`），在协调器锁内读取目标节点的 `draining` 状态并检查 `CameraLeaseManager` 中未过期且处于 ACTIVE 状态的摄像头租约。若正在排空或存在活动租约，抛出包含 `draining` 与 `active_cameras` 的专用冲突错误，由 API 映射为 409 `node_in_use`，并在 `error` 中附带 `draining` 与 `active_cameras` 字段；否则调用 `NodeRegistry.unregister(node_id)` 完成删除。

将检查放在 `OwnershipCoordinator` 锁内，可与租约获取、迁移和 drain 状态变更串行化，避免“检查时无租约、删除后租约被创建”的竞争窗口。替代方案是直接级联释放或撤销活动租约，但这会中断正在录制的摄像头并可能造成数据丢失；替代方案二是只检查注册表而不检查租约，会产生指向已不存在节点的孤儿租约，均不采用。已 cordon、unhealthy 或 stale 的空闲节点允许注销，以便清理误注册或下线节点。

### 决策 4：前端复用现有确认对话框与焦点管理模式

在 `web/src/api/scale.ts` 增加 `deleteNode(nodeId)` 请求封装，调用 `DELETE /nodes/{node_id}` 并复用 `ScaleApiError` 解析结构化错误。在 `web/src/views/system/scale/NodeLifecycleDialogs.tsx` 增加 `NodeDeleteDialog`，沿用 `AlertDialog`、`ScaleErrorAlert`、`useDialogFocusRestore()` 模式：

- 确认标题包含节点 ID，说明仅删除运行时注册/心跳状态，不删除持久化 EdgeNode 配置、期望状态历史和租约历史，重新注册可恢复。
- 取消或 Escape 关闭且不发起请求；提交中禁用取消和确认按钮，防止重复请求。
- 成功后显示本地化 toast，关闭对话框并调用节点变更刷新回调，刷新节点、Site 与迁移相关 SWR 数据。
- 409 错误展示本地化的“节点正在排空或仍持有活动摄像头租约”说明并列出占用摄像头；404、503/网络错误、401/403 均显示本地化错误，503 保留对话框以便重试。

在 `web/src/views/system/ScaleManagementMetrics.tsx` 的运行时节点操作区增加管理员专用删除按钮（本地化 aria-label 如 `Delete runtime node {nodeId}` / `删除运行时节点 {nodeId}`），非管理员不渲染任何管理操作。所有新增文案加入 `web/public/locales/en/views/system.json` 与 `web/public/locales/zh-CN/views/system.json`。

替代方案是把删除操作放在持久化 EdgeNode 配置区或复用配置删除对话框，但两者数据来源和影响范围不同，容易让管理员误以为会删除 YAML 配置，因此不采用。

### 决策 5：测试与契约更新覆盖全链路

- `myVision/test/test_scale_node_registry.py`：覆盖注销成功、未知节点 404 语义、非法标识符、注销后可重新注册、持久化后重新打开数据库不再存在记录。
- `myVision/test/test_scale_ownership.py`（或现有 ownership/drain 测试文件）：覆盖活动租约与 draining 状态拒绝注销、取消排空或释放租约后成功注销、冲突错误包含活动摄像头列表。
- `myVision/test/http_api/test_http_scale_nodes.py` 或新测试文件：覆盖 401/403、成功 200、未知 404、活动租约/排空 409 结构化响应、注册表关闭 503，并断言注销前后配置文件内容与 EdgeNode 配置/期望状态数据保持不变。
- 前端 `web/e2e/helpers/scale-mock.ts` 增加 `DELETE /nodes/{node_id}` 默认处理器和状态移除；`web/e2e/specs/scale-management.spec.ts` 增加取消不请求、确认成功刷新、409 占用提示、503 重试、非管理员无删除入口等用例。
- 运行 `.venv/bin/python generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml` 的鉴权标注，并在 `docs/docs/configuration/scale.md` 补充运行时节点注销说明及与 EdgeNode 配置删除的区别。

## Risks / Trade-offs

- [删除检查与并发租约分配竞争] → 在 `OwnershipCoordinator` 锁内检查活动租约并调用注册表注销，确保与协调器管理的租约/迁移操作串行化。
- [管理员混淆运行时节点删除与 EdgeNode 配置删除] → 确认对话框、toast 和文档明确说明仅删除运行时注册，保留 YAML 配置、期望状态与租约历史。
- [误删仍有业务价值的节点注册] → 仅管理员可见、强制二次确认、活动租约/排空保护；节点可随时使用相同 `node_id` 重新注册恢复。
- [删除后配置仍存在导致调度候选不健康] → 这是预期隔离语义，UI 同时展示 EdgeNode 配置区与运行时节点区，并在文档说明重新注册后恢复健康状态。
- [删除过程中节点心跳或 desired-state 请求并发] → 删除后后续请求按现有未知节点规则返回 404，不产生部分删除；注册表事务保证原子性。
- [测试中未配置协调器导致活动租约检查缺失] → HTTP 测试显式注入带 `CameraLeaseManager` 的协调器并覆盖 409 场景，API 路由始终通过协调器入口执行注销。

## Migration Plan

1. 先部署后端 `NodeRegistry.unregister`、协调器保护逻辑和 `DELETE /api/nodes/{node_id}` 路由，并更新 OpenAPI 鉴权规范；现有注册表和配置无需迁移。
2. 部署前端删除按钮、确认对话框与中英文文案，发布前运行后端/前端单元测试、Playwright 桌面与移动端流程测试、lint、i18n 与构建检查。
3. 验证注销空闲节点后节点列表移除、重复注册可恢复、活动租约/排空节点返回 409、注销不修改 YAML 配置和期望状态历史。
4. 回滚时先回退前端入口，再移除新增删除路由；已注销的节点如需恢复可由管理员重新注册，配置和历史数据不受回滚影响。
