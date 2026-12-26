# camera-placement-management Specification

## Purpose

定义摄像头在 Site 静态配置归属之外的可选节点亲和与能力约束、容量感知调度行为、管理员位置分配/迁移/释放 API，以及位置变化后的租约围栏与期望状态一致性。

## Requirements

### Requirement: 摄像头节点亲和与能力配置
摄像头的可选 `placement` 配置 SHALL 支持 `required_node_id`、`preferred_node_id` 和 `required_capabilities`。配置了 `placement` 的摄像头 MUST 同时配置 `site`，且所引用的节点 MUST 存在于 `edge_nodes` 并归属于同一站点；系统 MUST 拒绝同时设置不同的 `required_node_id` 与 `preferred_node_id`，并将错误以结构化校验错误返回字段路径。

#### Scenario: 接受合法的节点亲和配置
- **WHEN** 管理员在 `cameras.front` 上设置 `site: site-a` 和 `placement.required_node_id: edge-1`，且 `edge-1` 属于 `site-a`
- **THEN** 配置校验通过，摄像头以 `site-a` 作为静态归属并以 `edge-1` 作为硬性运行节点约束

#### Scenario: 拒绝缺少站点或跨站点的节点亲和
- **WHEN** 摄像头设置 `placement.preferred_node_id: edge-2` 但未设置 `site`，或 `edge-2` 属于其他站点
- **THEN** 配置校验失败并返回指向 `placement.preferred_node_id` 或 `site` 的结构化字段错误

#### Scenario: 拒绝冲突的硬性与软性节点约束
- **WHEN** 摄像头同时设置不同的 `required_node_id` 与 `preferred_node_id`
- **THEN** 配置校验失败并返回结构化校验错误

#### Scenario: 校验必需能力列表
- **WHEN** 摄像头设置空字符串、非字符串或超长项的 `required_capabilities`
- **THEN** 配置校验失败并指出具体字段路径

### Requirement: 调度需求解析与能力约束
调度和位置 API SHALL 从摄像头配置解析站点、`required_capabilities`、硬性节点和首选节点，并与请求显式提供的 `required_capabilities` 合并。节点 MUST 同时满足站点一致、健康、未隔离、未排空、能力覆盖和容量与预留余量约束；请求的 `allow_degraded` 只能放宽降级限制，MUST NOT 绕过健康、隔离、排空、站点、能力或容量约束。

#### Scenario: 合并配置能力与请求能力
- **WHEN** 摄像头配置 `required_capabilities: ["gpu"]`，调度预检请求另带 `required_capabilities: ["npu"]`
- **THEN** 只有同时具备 `gpu` 与 `npu` 的候选节点进入容量评估

#### Scenario: 隔离或排空节点保持不可调度
- **WHEN** 唯一候选节点被隔离或正在排空，即使请求设置 `allow_degraded: true`
- **THEN** 调度或分配请求被拒绝且不会选择该节点

#### Scenario: 显式节点与硬性亲和冲突
- **WHEN** 摄像头配置 `required_node_id: edge-1`，请求显式指定 `node_id: edge-2`
- **THEN** 系统拒绝该请求并返回结构化冲突错误

### Requirement: 硬性节点亲和调度
当摄像头配置 `required_node_id` 时，调度器 SHALL 仅在满足全部资格与容量约束的该节点上放置摄像头；该节点缺失、不可调度或容量不足时 MUST 拒绝放置并返回 `required_node_unavailable` 原因及阻塞维度，不能回退到其他节点。

#### Scenario: 硬性节点可用时成功选择
- **WHEN** 摄像头要求 `required_node_id: edge-1`，且 `edge-1` 健康、未排空、能力匹配并具有足够余量
- **THEN** 调度决策接受并将 `node_id` 设为 `edge-1`

#### Scenario: 硬性节点容量不足时拒绝
- **WHEN** 摄像头要求 `required_node_id: edge-1`，但 `edge-1` 的摄像头数量或加速器容量已满
- **THEN** 调度决策拒绝，`reason` 为 `required_node_unavailable`，并列出阻塞维度，不回退到其他节点

### Requirement: 软性首选节点回退
当摄像头配置 `preferred_node_id` 且未配置 `required_node_id` 时，调度器 SHALL 在满足全部资格与容量约束的候选节点中优先选择首选节点；首选节点不可用或无法容纳时 MUST 回退到其他合格节点，并在决策结果中标记 `preferred_node_honored: false`。

#### Scenario: 首选节点可用时优先选择
- **WHEN** `preferred_node_id` 为 `edge-2`，且 `edge-2` 与其他合格节点均满足约束
- **THEN** 决策选择 `edge-2` 且 `preferred_node_honored` 为 `true`

#### Scenario: 首选节点不可用时回退
- **WHEN** `preferred_node_id` 为 `edge-2`，但 `edge-2` 已排空，且 `edge-1` 合格
- **THEN** 决策选择 `edge-1` 且 `preferred_node_honored` 为 `false`

### Requirement: 调度预检与状态可观测性
`POST /api/scheduler/admission` SHALL 使用与位置分配相同的摄像头亲和与能力解析，并返回 `required_node_id`、`preferred_node_id`、`preferred_node_honored`、`reason` 和 `blocked_dimensions`。`GET /api/scheduler/status` MUST 继续返回每个配置节点的能力、容量、使用量、资格、容量违规、余量违规和降级原因，供管理界面展示。

#### Scenario: 预检展示首选节点是否满足
- **WHEN** 管理员对配置了首选节点但该节点不可用的摄像头调用调度预检
- **THEN** 响应接受其他合格节点并包含 `preferred_node_honored: false` 和原始 `preferred_node_id`

#### Scenario: 预检展示硬性节点不可用原因
- **WHEN** 管理员对硬性节点被隔离的摄像头调用调度预检
- **THEN** 响应中 `accepted` 为 `false`，`reason` 为 `required_node_unavailable`，并包含阻塞维度

### Requirement: 摄像头位置查询 API
系统 SHALL 提供管理员专用 `GET /api/placements`，列出配置中的摄像头及其当前租约位置，支持按 `camera_id`、`site_id`、`node_id` 和 `state` 过滤。每条记录 MUST 包含 `camera_id`、`site_id`、当前 `node_id` 或空值、`state`（`active`、`expired`、`released`、`revoked` 或 `unassigned`）、租约的 `epoch`、`fencing_token`、`granted_at`、`expires_at`、`grace_until`，以及摄像头位置约束字段。

#### Scenario: 列出已绑定与未绑定摄像头
- **WHEN** 管理员请求 `GET /api/placements?site_id=site-a`
- **THEN** 响应包含该站点已配置的已绑定和未绑定摄像头，已绑定项带当前节点与租约信息，未绑定项 `state` 为 `unassigned`

#### Scenario: 按节点和状态过滤
- **WHEN** 管理员请求 `GET /api/placements?node_id=edge-1&state=active`
- **THEN** 响应只包含当前在 `edge-1` 上持有有效租约的摄像头

#### Scenario: 非管理员访问被拒绝
- **WHEN** 未认证用户或无管理员角色的用户请求位置列表
- **THEN** 系统分别返回 HTTP 401 或 403 的结构化错误响应

### Requirement: 首次分配摄像头位置 API
系统 SHALL 提供管理员专用 `POST /api/placements`，接收 `camera_id`、可选 `node_id` 和可选 `allow_degraded`。系统 MUST 验证摄像头存在且配置了站点，使用显式节点或调度器自动选点，准备并应用目标节点期望状态，然后获取带围栏的租约。对同一摄像头的相同活动节点重复请求 MUST 幂等返回现有位置且不增加 epoch。

#### Scenario: 自动选择节点并首次分配
- **WHEN** 管理员为 `site-a` 的未绑定摄像头 `front` 提交不带 `node_id` 的分配请求
- **THEN** 系统选择合格节点，准备目标期望状态，获取新租约并返回 `created: true` 与位置信息

#### Scenario: 显式分配到指定节点
- **WHEN** 管理员提交 `camera_id: front` 且 `node_id: edge-1`，该节点满足全部约束
- **THEN** 摄像头在 `edge-1` 上获得活动租约，目标节点期望状态包含该摄像头

#### Scenario: 相同节点重复分配保持幂等
- **WHEN** `front` 已在 `edge-1` 上持有活动租约，管理员再次请求将其分配到 `edge-1`
- **THEN** 系统返回现有位置、`created: false`，且租约 epoch 保持不变

#### Scenario: 已绑定到其他节点时拒绝直接分配
- **WHEN** `front` 已在 `edge-1` 上持有活动租约，管理员调用首次分配 API 指定 `node_id: edge-2`
- **THEN** 系统返回 HTTP 409 结构化错误，错误码为 `placement_conflict`，并保持原租约不变

#### Scenario: 摄像头或节点不存在
- **WHEN** 分配请求引用未配置的摄像头或节点
- **THEN** 系统返回 HTTP 404 结构化错误且不创建租约

#### Scenario: 无可用节点时拒绝分配
- **WHEN** 自动选点没有健康且具备容量与能力的候选节点
- **THEN** 系统返回 HTTP 409 结构化错误，错误码为 `placement_unavailable`，包含 `reason`、`blocked_dimensions`、`required_node_id` 和 `preferred_node_id`

### Requirement: 迁移复用位置约束并同步源节点期望状态
现有 `POST /api/migrations` SHALL 使用与位置分配一致的摄像头亲和、能力和容量需求，继续要求源摄像头持有活动租约并在失败时保留源租约。迁移成功 MUST 为目标节点生成包含该摄像头的期望状态，并 MUST 重新生成和应用源节点期望状态以移除已迁出的摄像头；源节点期望状态应用失败时 MUST 保留源租约并返回失败结果。

#### Scenario: 成功迁移后更新两端期望状态
- **WHEN** 管理员将 `front` 从 `edge-1` 迁移到 `edge-2`，目标节点应用成功
- **THEN** 租约以更高 epoch 转移到 `edge-2`，`edge-2` 期望状态包含 `front`，`edge-1` 期望状态不再包含 `front`

#### Scenario: 迁移遵守硬性亲和约束
- **WHEN** `front` 配置 `required_node_id: edge-1` 且当前位于 `edge-2`
- **THEN** 不带目标节点的自动迁移无法选择 `edge-1` 以外的节点，并返回结构化失败结果

#### Scenario: 目标节点应用失败时保留源租约
- **WHEN** 迁移目标节点期望状态应用失败
- **THEN** 源租约、源节点归属和源节点期望状态保持不变，响应报告迁移失败原因

### Requirement: 释放摄像头位置 API
系统 SHALL 提供管理员专用 `DELETE /api/placements/{camera_id}`，可选接受 `expected_epoch` 查询参数。系统 MUST 先将节点期望状态更新为不再包含该摄像头并同步围栏，然后释放活动租约并将租约历史标记为 `released`；该释放 MUST NOT 创建节点失联中断，也 MUST NOT 自动将摄像头重新分配到其他节点。无活动租约时 MUST 返回 HTTP 404，`expected_epoch` 不匹配时 MUST 返回 HTTP 409 `lease_conflict`。

#### Scenario: 成功释放位置
- **WHEN** 管理员释放 `edge-1` 上的活动摄像头 `front`
- **THEN** 响应返回 `released: true` 与节点、epoch 信息，`front` 变为 `unassigned`，租约历史保留且状态为 `released`，`edge-1` 期望状态不再包含 `front`

#### Scenario: 释放不触发自动重分配
- **WHEN** 管理员成功释放 `front` 后后台重新分配过期租约任务运行
- **THEN** 系统不会为主动释放的 `front` 创建重新分配，除非管理员再次显式分配

#### Scenario: epoch 不匹配时拒绝释放
- **WHEN** 管理员携带过期 `expected_epoch` 请求释放 `front`
- **THEN** 系统返回 HTTP 409 `lease_conflict`，包含当前 epoch，且租约保持不变

#### Scenario: 释放没有活动租约的摄像头
- **WHEN** 管理员释放未绑定或已释放的摄像头
- **THEN** 系统返回 HTTP 404 结构化错误且不修改任何历史记录

### Requirement: 位置变化后的期望状态与租约一致性
节点期望状态中的 `cameras` 与 `camera_allocations` SHALL 仅反映当前在该节点持有活动未过期租约的摄像头。分配、迁移、排空、过期重分配和释放成功 MUST 更新受影响节点的期望状态并在内容变化时提升 `desired_version`；位置操作 MUST 在协调者锁内完成租约、围栏和期望状态更新，以保持单活动租约和 epoch 单调递增。

#### Scenario: 目标节点期望状态反映有效租约
- **WHEN** 管理员成功将 `front` 分配到 `edge-2`
- **THEN** 查询 `edge-2` 期望状态时包含 `front`，且 `camera_allocations` 与该节点的活动租约一致

#### Scenario: 源节点期望状态移除迁出摄像头
- **WHEN** `front` 从 `edge-1` 迁移或释放成功
- **THEN** 查询 `edge-1` 期望状态时不再包含 `front`，其 `desired_version` 在内容变化后递增

#### Scenario: 位置操作失败不破坏围栏状态
- **WHEN** 分配、迁移或释放过程中目标期望状态应用失败
- **THEN** 原有活动租约和写入 epoch 保持不变，后续写入仍受原围栏令牌约束

### Requirement: 节点心跳续约活动租约
`POST /api/nodes/{node_id}/heartbeat` 与 `/edge/connect` WebSocket `heartbeat` SHALL 为该节点持有的所有活动且未过期摄像头租约续约，沿用原 `epoch` 并延长 `expires_at` 与 `grace_until`。已过期、已释放或已撤销的租约 MUST NOT 因心跳恢复为活动状态，其他节点的租约 MUST NOT 被修改。

#### Scenario: 心跳延长活动租约
- **WHEN** 节点在租约到期前发送 HTTP 或 WebSocket 心跳
- **THEN** 该节点所有活动未过期租约保持 `active`，`epoch` 不变，`expires_at` 与 `grace_until` 延长至当前默认 TTL 与宽限期之后

#### Scenario: 心跳不复活已过期租约
- **WHEN** 摄像头租约已经过期而持有节点随后发送心跳
- **THEN** 该租约保持 `expired`，`expires_at` 不被延长

### Requirement: 位置管理结构化错误与可用性
位置管理 API SHALL 使用结构化错误响应体，包含 `code`、`message` 以及相关字段。未认证请求 MUST 返回 HTTP 401，非管理员 MUST 返回 HTTP 403，校验失败 MUST 返回 HTTP 400 `validation_error`，资源不存在 MUST 返回 HTTP 404 `not_found`，冲突 MUST 返回 HTTP 409 `placement_conflict`、`placement_unavailable`、`lease_conflict` 或 `placement_apply_failed`，注册表或租约存储不可用 MUST 返回 HTTP 503 `placement_unavailable_service`。系统 MUST 在失败响应中保持现有租约与配置不变。

#### Scenario: 位置 API 的认证与权限错误
- **WHEN** 未认证或非管理员用户调用任意位置管理 API
- **THEN** 系统分别返回 HTTP 401 或 HTTP 403 的结构化错误响应

#### Scenario: 注册表不可用时返回 503
- **WHEN** 位置分配过程中节点注册表或租约存储不可用
- **THEN** 系统返回 HTTP 503 结构化错误且不会遗留活动租约或修改期望状态

#### Scenario: 失败时返回可诊断字段
- **WHEN** 分配因为容量不足被拒绝
- **THEN** 错误响应包含 `code: placement_unavailable`、`reason`、`blocked_dimensions` 和摄像头标识，便于界面展示阻塞原因
