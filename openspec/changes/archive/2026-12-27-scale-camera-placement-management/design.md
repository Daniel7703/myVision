# Design

## Context

现有规模能力已具备 Site 与 EdgeNode 配置管理、运行时节点注册与生命周期、容量感知调度、租约围栏、迁移与期望状态管理。摄像头配置只有静态 `site` 归属，实际执行位置由 `scale_camera_leases` 决定，但 `CameraLeaseManager.acquire_lease` 尚未通过公开 API 暴露给管理员，`POST /api/migrations` 只处理已有活动租约，`OwnershipCoordinator.migrate_camera` 目前只更新目标节点期望状态，且节点期望状态接口未按活动租约过滤摄像头。前端规模管理页缺少位置操作、节点已绑定摄像头、调度状态、容量过滤、迁移重试、保留策略和媒体索引过滤等入口。

本次设计基于现有 SQLite 租约与期望状态基础设施扩展，不引入新的持久化存储或新服务。动机与行为契约见 `proposal.md` 和三个 delta spec。

## Goals / Non-Goals

**Goals:**

- 在不破坏 Site 静态归属语义的前提下，为摄像头提供可选硬性/软性节点亲和与能力约束。
- 提供统一、可审计、受围栏保护的管理员位置 API，覆盖首次分配、迁移和释放。
- 确保分配、迁移、排空、过期重分配和释放后源节点与目标节点期望状态、写入围栏和租约保持一致。
- 在规模管理 UI 中补齐位置操作和观测操作，保持现有对话框、错误提示、中英文和键盘可访问性模式。

**Non-Goals:**

- 不引入新的数据库表或修改租约表结构，复用 `scale_camera_leases`、`scale_camera_lease_history` 和 `scale_lease_rejections`。
- 不把静态 `node_id` 作为摄像头的唯一执行位置；硬性节点仅作为可选亲和策略，运行时仍由调度与租约管理。
- 不实现语义索引重建/补建、告警确认与静默、审计日志、独立站点成员批量编辑页面或节点历史指标图表。
- 不新增节点故障自动恢复算法或改变现有 cordon、drain、reassign 的核心语义。

## Decisions

### 1. 摄像头位置配置与校验

在 `myVision/config/camera/camera.py` 增加可选嵌套模型 `CameraPlacementConfig`，字段为 `required_node_id: str | None`、`preferred_node_id: str | None`、`required_capabilities: list[str]`。`CameraConfig` 增加 `placement: CameraPlacementConfig | None`。继续保留 `site` 为静态站点归属。

校验放在 `FrigateConfig` 的现有模型校验阶段，并复用配置写入路径的 `ScaleConfigError` 字段错误包装：

- `placement` 非空时 `camera.site` 必须存在并指向已配置站点。
- `required_node_id` 与 `preferred_node_id` 至少一个节点必须存在于 `edge_nodes`，且节点 `site` 与摄像头 `site` 相同。
- 同时设置不同的 `required_node_id` 和 `preferred_node_id` 视为冲突。
- `required_capabilities` 按现有节点能力标签规则去空、去重并拒绝空串或超长项。
- 删除或修改 EdgeNode 配置前检查是否有摄像头通过 `placement` 引用该节点；有引用时沿用既有配置写入冲突模式拒绝，避免产生悬空亲和配置。

选择嵌套 `placement` 而不是直接向 `CameraConfig` 添加多个扁平字段，便于配置界面分组和后续扩展；选择保持 Site 作为配置归属，避免在不同站点间复制策略或绕过容量调度。

### 2. 统一调度需求解析与亲和规则

在调度模块新增共享需求解析函数，从 `CameraConfig.site`、`placement` 和请求参数构造 `CameraDemand`。`CameraDemand` 增加 `required_node_id` 和 `preferred_node_id`；请求显式 `required_capabilities` 与配置能力取并集。现有的容量字段和 `camera_slots` 默认值保持不变。

`PlacementReason` 增加 `required_node_unavailable`。`PlacementDecision` 和预检响应增加 `required_node_id`、`preferred_node_id`、`preferred_node_honored`：

- 任何节点必须先通过健康、未隔离、未排空、站点一致、能力覆盖、硬容量和预留余量约束，再进入亲和选择。
- 存在 `required_node_id` 时仅保留该候选；该节点不满足任一约束或不存在时直接拒绝并返回 `required_node_unavailable` 和阻塞维度，不回退。
- 存在 `preferred_node_id` 时，在通过全部约束的候选中优先选择首选节点；若首选节点不可用或容量不足，则在剩余合格候选中按现有容量感知策略选择，并返回 `preferred_node_honored: false`。
- `allow_degraded` 只影响降级节点判定，不改变上述硬约束。

`build_node_candidates` 继续合并配置能力与注册表应报能力，并补充从结构化运行时能力提取 `gpu`、`npu`、`features` 等标签，确保节点更新能力后调度立即感知。`POST /api/scheduler/admission` 和 `GET /api/scheduler/status` 复用该解析与候选构建逻辑，不另写一套规则。

### 3. OwnershipCoordinator 位置事务与期望状态同步

在 `OwnershipCoordinator` 增加公开方法：

- `assign_camera(camera_id, *, target_node_id=None, allow_degraded=False, now=None)`
- `release_camera(camera_id, *, expected_epoch=None, now=None)`

并扩展 `migrate_camera`、`reassign_expired_cameras` 和 `drain_node` 的需求解析与期望状态同步。所有操作在协调者 `RLock` 内执行，继续依赖租约 epoch 和写入围栏。

分配流程：

1. 校验摄像头存在且配置了 `site`；读取现有租约。
2. 若存在同节点活动租约，返回 `created: false`；若存在其他节点活动租约，抛出位置冲突。
3. 解析调度需求并评估候选；显式目标节点时只评估该节点，不自动回退到其他节点；自动选点时使用调度器决策。
4. 使用现有目标期望状态准备机制为目标节点生成包含现有活动租约摄像头与新摄像头的期望状态，并应用、同步写入 epoch。失败时补偿恢复先前期望状态和写入 epoch，不创建租约。
5. 调用租约管理器获取带新 epoch 的租约，返回放置结果与租约信息。

迁移流程：

- 保留源租约必须处于活动未过期状态的约束，以及先验证源写入、准备目标状态、封存源分段、再转移租约的顺序。
- 成功迁移后，除保留现有目标期望状态更新外，重新生成并应用源节点期望状态，使其只包含仍由源节点持有的摄像头。
- 目标与源期望状态更新均需要补偿语义：任一应用或同步失败时恢复已成功阶段的期望状态与写入 epoch，保留源租约，并返回失败结果。实现可复用现有 `EdgeApplyOutcome`、`target_appliers`、`target_reconcilers` 和 `target_prepare` 注入点，补充源节点对应回调，方便测试故障路径。

释放流程：

- 校验存在活动未过期租约；提供 `expected_epoch` 时校验与当前 epoch 一致，否则返回租约冲突。
- 先为当前节点生成不包含该摄像头的期望状态并应用，更新围栏；成功后调用租约管理器释放租约，历史状态记录为 `released`。
- 期望状态应用失败时保留租约和原围栏；释放不调用节点失败检查，不写入中断记录，后续过期重分配不会处理主动释放的摄像头。

### 4. 期望状态只反映活动位置

统一通过辅助函数从租约管理器查询某节点当前活动未过期租约的摄像头集合，并作为 `owned_cameras` 传入 `DesiredStateManager.get_or_generate`。所有生成节点期望状态的入口，包括单个节点查询、状态读取、分配、迁移、排空、过期重分配和释放，都使用该辅助函数，确保返回的 `cameras` 和 `camera_allocations` 与该节点有效租约一致。

保留现有 `DesiredStateManager` 在内容变化时提升 `desired_version` 的机制。无活动租约的站点节点返回空摄像头列表，不把站点内所有摄像头自动推送到每个节点；摄像头与站点、策略的关系继续由 Site 配置和策略解析负责。

### 5. 位置管理 API 与结构化错误

在 `myVision/api/app.py` 增加管理员路由，统一使用 `_require_config_auth` 与 `require_role(["admin"])` 依赖，保证未认证返回 401、非管理员返回 403。响应和错误沿用现有结构化格式：

- `GET /api/placements`：支持 `camera_id`、`site_id`、`node_id`、`state` 过滤。遍历配置摄像头并关联当前租约，缺省状态为 `unassigned`。返回 `placements`、`count`、`total` 和可选 `next_cursor`。
- `POST /api/placements`：请求体包含 `camera_id`、可选 `node_id` 和 `allow_degraded`。成功返回 `{success: true, created, placement}`，其中 `placement` 与列表项结构一致。
- `DELETE /api/placements/{camera_id}`：支持可选 `expected_epoch` 查询参数，成功返回 `{success: true, released: true, camera_id, node_id, epoch, placement}`。

继续复用 `ScaleConfigError.to_response()` 生成 `{success: false, message, error: {code, message, ...}}`。新增错误映射：`placement_conflict`（摄像头已在其他节点持有活动租约）、`placement_unavailable`（调度、亲和、容量或能力拒绝，携带 `reason`、`blocked_dimensions`、`required_node_id`、`preferred_node_id`、`preferred_node_honored`）、`lease_conflict`（释放 epoch 不匹配，携带 `current_epoch`）、`placement_apply_failed`（期望状态或写入同步失败，携带阶段与结果字段）。资源不存在、校验失败、服务不可用继续使用 `not_found`、`validation_error` 和 `placement_unavailable_service`。

`POST /api/migrations` 保持既有请求和响应字段兼容，只扩展需求解析与源节点期望状态同步；旧 `/scheduler/*`、`/capacity/*`、`/migrations*` 路由继续保留，后续如需统一错误结构可另行兼容处理。位置和迁移 handler 捕获协调者/注册表异常并映射为上述结构错误，不让底层异常直接泄露。

### 6. 前端位置管理与操作补全

在 `web/src/api/scale.ts` 增加位置、调度预检/状态、迁移重分配、保留策略和媒体索引类型与函数；扩展 `ScaleApiError` 解析 `reason`、`blocked_dimensions`、`current_epoch`、`required_node_id`、`preferred_node_id`、`preferred_node_honored` 等结构化字段。所有面板继续使用现有 auth axios 封装和 SWR 刷新模式。

新增 `placements` 规模管理分区（`ScaleManagementMetrics.tsx` 及 `web/src/views/system/scale/PlacementManagement.tsx`）：

- 位置列表展示摄像头、站点、当前位置/状态、epoch、过期时间、亲和约束和能力约束；支持站点、节点、状态过滤；未配置站点摄像头禁用分配并提示到配置编辑器设置 `site`。
- 分配/迁移对话框复用 `AlertDialog`、`ScaleErrorAlert`、`useDialogFocusRestore` 和现有表单字段组件。打开时调用调度预检，节点选择列出自动调度和配置节点，显示阻塞维度、降级原因和首选节点是否满足；提交期间禁用按钮，失败保留对话框与输入，成功后提示并刷新位置、节点、站点和迁移数据。
- 释放确认对话框说明仅释放当前节点租约、保留历史且不会自动重分配；支持取消/Escape 无请求、提交禁用、成功后刷新。
- 节点运行时行增加能力标签和当前已绑定摄像头摘要，数据由位置列表或节点专项数据合并得出；节点列表字段增加 `capabilities` 以获取运行时应报能力。

操作补全沿用现有面板结构：

- `CapacityPanel` 增加站点、节点、摄像头、时间窗口过滤和调度状态表；订阅调度状态接口并展示节点能力、容量/使用量、资格和违规原因。
- `NodesPanel` 增加能力编辑对话框，预填当前度结构化能力字段，提交调用节点能力更新接口并刷新节点、调度状态和位置数据。
- `MigrationsPanel` 增加来源节点、目标节点、结果和数量过滤，以及管理员重分配确认对话框，展示重分配结果与未解决中断数量。
- 容量或站点相关面板增加只读保留策略卡片，支持站点/摄像头过滤和有效策略展示。
- `IndexesPanel` 增加节点、类型和可用性过滤并持久化在 SWR 查询键中。

所有新增文本写入 `web/public/locales/en/views/system.json` 和 `web/public/locales/zh-CN/views/system.json`，不写死英文或中文。可访问名称包含摄像头或节点标识，沿用现有焦点恢复模式。配置字段标题和描述更新后运行 `generate_config_translations.py`，新增路由后运行 `generate_api_auth_spec.py`。

### 7. 测试与文档策略

后端新增/扩展测试覆盖：

- 配置校验与配置删除的节点引用冲突。
- 调度器硬性亲和拒绝、软性首选回退、能力并集、降级和 cordon/drain 不可绕过。
- 协调者首次分配、幂等、跨节点冲突、迁移源/目标期望状态同步、释放、epoch 冲突、期望状态应用失败补偿及历史保留。
- HTTP API 的 401/403、过滤、分页、成功响应、结构化 404/409/503 和 `/migrations` 兼容行为。
- 期望状态接口按活动租约过滤摄像头。

前端增加 `scale-forms` 或新单元测试覆盖错误解析与位置表单辅助逻辑；扩展 `web/e2e/helpers/scale-mock.ts` 维护位置、租约、调度状态、迁移和保留策略状态；在 `web/e2e/specs/scale-management.spec.ts` 增加桌面和移动端场景，覆盖位置分配/迁移/释放、预检阻塞、冲突/503 重试、非管理员隐藏、节点能力编辑、容量/调度过滤、迁移重分配、保留策略和索引过滤。Playwright strict 模式的 `expectedErrors` 继续使用单个可匹配全部预期 4xx/5xx 的正则。

文档在 `docs/docs/configuration/scale.md` 增加摄像头位置配置、亲和规则、位置 API、期望状态语义变化和规模管理 UI 操作说明，明确 Site 静态归属与 Node 运行时位置的区别，不包含 em dash。

## Risks / Trade-offs

- [位置操作与期望状态更新存在跨节点失败窗口] → 在协调者锁内按阶段执行并实现补偿回滚；为目标和源节点保留已应用状态快照或按旧租约集合重新生成并应用，测试每个失败阶段确保租约、围栏和期望状态一致。
- [期望状态改为按活动租约过滤可能影响现有站点级期望状态测试或依赖] → 统一通过租约拥有集合辅助函数生成，无租约节点返回空摄像头；同步调整现有测试与文档，确认 legacy 无 site 摄像头行为不变。
- [硬性亲和导致没有可调度节点] → 明确返回 `required_node_unavailable` 和阻塞维度，UI 禁止绕过并提示管理员修正配置或解除节点不可用状态，不静默回退。
- [EdgeNode 配置删除与摄像头 placement 引用产生悬空配置] → 配置校验和删除前引用检查返回结构化冲突，测试覆盖 required 和 preferred 引用。
- [新增 UI 区域增加前端测试和维护成本] → 复用现有对话框/错误/本地化组件与模式，SWR 查询键集中构造，mock 状态集中在 `scale-mock.ts`。
- [旧版本代码回滚时无法识别新配置字段] → 发布说明提示回滚前移除 `cameras.*.placement` 字段；新字段可选，数据库无结构变更，回滚不需要数据迁移。

## Migration Plan

1. 后端先发布配置模型、调度需求解析、协调者位置方法和期望状态过滤，再发布位置 API 与迁移同步逻辑，并重新生成 API 鉴权规范。
2. 更新配置翻译生成产物和前端代码，运行前后端测试、lint、类型检查、构建与 Playwright 桌面/移动端用例。
3. 不需要数据库迁移；现有节点注册、租约、迁移历史和期望状态数据继续有效。已有摄像头未配置 `placement` 时按站点和容量调度行为兼容运行。
4. 回滚时恢复前后端版本；若已写入 `cameras.*.placement` 配置，需要先移除这些字段再回滚到不支持该字段的旧版本。
