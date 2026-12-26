# Design

## Context

边缘节点所需的节点注册、心跳、能力更新、cordon、uncordon、drain、取消排空以及期望状态查询接口已经存在于 `myVision/api/app.py`，运行态节点信息保存在 `NodeRegistry` 中。Site 与 EdgeNode 的持久化配置位于 YAML 配置的 `sites` 和 `edge_nodes` 映射中，模型定义在 `myVision/config/scale.py`，当前只有只读的 `GET /api/sites` 与 `GET /api/sites/{site_id}`，没有写入接口。`_site_payload` 也还没有暴露 `SiteConfig.capacity_alert_thresholds`。

配置文件写入已经有一套共享能力：`myVision/api/config_write.py` 通过文件锁、YAML 批量更新、`FrigateConfig` 校验和失败回滚保证完整性；`myVision/api/config_util.py` 的 `swap_runtime_config` 在写入成功后刷新运行时配置、更新 `ConfigState` 版本并发布配置变更通知。期望状态由 `ConfigState` 生成，因此配置刷新后新的期望版本可以被节点拉取。

前端 `System -> Scale` 页面已经完成中文本地化，并与存储、摄像头等系统页面保持一致的视觉风格，但 Sites 和 Nodes 面板目前只展示状态，没有管理入口。前端使用管理员会话和现有 API 客户端，不需要引入新的鉴权机制。详见 `proposal.md` 的动机与范围。

## Goals / Non-Goals

**Goals:**

- 提供管理员专用的 Site 与 EdgeNode 持久化配置读写接口，覆盖完整的配置模型字段、引用校验、乐观并发保护和原子写入。
- 将配置写入安全地接入运行时刷新和 `ConfigState` 版本更新流程，使期望状态能够自动生成新版本。
- 在 System -> Scale 页面中提供 Site/EdgeNode 配置管理、节点注册、cordon/uncordon、drain/取消排空和期望状态查看的完整管理体验。
- 复用已有节点运行态与期望状态接口，区分持久化配置和节点运行态，避免两套状态互相混淆。
- 保持 en/zh-CN 国际化、管理员权限约束、错误反馈和系统页面的视觉与交互一致性。

**Non-Goals:**

- 不改变节点注册、心跳、期望状态生成算法或边缘侧 reconciler 的协议。
- 不实现 Site 级迁移调度策略、容量分配算法或自动选择目标节点的调度器。
- 不负责边缘代理程序的安装、镜像分发或主机 provisioning。
- 不替代通用 YAML Configuration Editor，也不开放任意配置路径编辑。
- 不新增 WebSocket 专用管理主题；实时状态继续通过请求刷新和轮询获取。

## Decisions

### 决策 1：保留节点运行态与配置接口分离，并补齐 Site/EdgeNode 配置接口

新增管理员接口：

- `GET /api/edge-nodes` 与 `GET /api/edge-nodes/{node_id}`：读取 `EdgeNodeConfig` 配置投影（`node_id`、`site`、`capabilities`、`capacity_budget`）以及当前配置版本。
- `PUT /api/sites/{site_id}` 与 `DELETE /api/sites/{site_id}`：创建或整体替换 Site 配置，或删除 Site 配置。
- `PUT /api/edge-nodes/{node_id}` 与 `DELETE /api/edge-nodes/{node_id}`：创建或整体替换 EdgeNode 配置，或删除其持久化配置。
- 扩展现有 `GET /api/sites` 和 `GET /api/sites/{site_id}` 的返回字段，补充 `capacity_alert_thresholds`，保证读取接口足以回填编辑表单。

`GET /api/nodes`、节点注册、能力更新、cordon/uncordon、drain 与 desired-state 接口保持现有语义。持久化配置读写只负责 YAML 中的 Site/EdgeNode 定义，不直接修改 `NodeRegistry` 的运行态记录。删除 EdgeNode 配置不会删除节点注册历史和运行态状态；删除 Site 配置前必须检查所有 `camera.site` 与 `edge_node.site` 引用，存在引用时返回 409 并保留原配置。

替代方案是让前端直接调用通用 `PUT /api/config/set`，但这样会把 `replace_paths`、引用校验和错误路径映射暴露给前端，也难以对 Site/EdgeNode 字段做独立的校验和冲突提示，因此不采用。

### 决策 2：复用现有配置写入完整性机制

新增一个共享的 Scale 配置写入流程，复用 `config_write.py` 的文件锁、原始 YAML 读取、`update_yaml_file_bulk`、`FrigateConfig.parse` 校验、失败回滚以及 `update_config_state`/`swap_runtime_config` 的运行时刷新逻辑。每个保存请求先构造完整的 Site/EdgeNode 对象，经过 Pydantic 模型校验后，再以整个映射条目的方式写入，避免旧字段残留。

写入失败时保持原文件不变并返回带配置路径的可读错误；空更新或非法标识符返回 400；无法取得配置锁时返回 503。配置读取响应提供 `ETag` 与 `config_version`，修改请求可通过 `If-Match` 携带期望版本；版本不匹配时返回 409 和当前版本，由前端提示重新加载。写入成功后增加 `ConfigState` 版本并发布配置变更通知，同时让期望状态根据新配置生成新的 `desired_version`。

替代方案是在配置写入后等待进程重启或由边缘节点轮询文件；这会延迟期望状态更新并绕过现有配置状态版本管理，因此不采用。

### 决策 3：Site 删除使用发布前引用检查，配置写入保持单锁语义

`DELETE /api/sites/{site_id}` 在同一次文件锁内读取最新配置，检查所有摄像头的 `site` 与所有 EdgeNode 的 `site` 是否引用该 Site；若有引用则返回 409、列出占用方并保持原配置。删除不存在对象返回 404。删除 EdgeNode 配置时只移除 `edge_nodes[node_id]`，运行态记录和期望状态历史保留，后续期望状态查询按现有规则对该节点返回 404。

替代方案是级联删除摄像头或清空 EdgeNode 的 `site`；这会产生隐式破坏性操作，因此不采用。

### 决策 4：前端在现有 Scale 页面内扩展示例管理区域

继续使用 `System -> Scale` 页面和现有 `ToggleGroup` 内部导航，不新增顶层路由。将复杂管理表单拆分为独立的对话框组件和共享类型/API 请求模块：

- Sites 面板：展示持久化 Site 配置与运行态摘要，提供新建、编辑和删除；表单覆盖 `name`、`semantic_search`、`retention_policy`（包含模板、`retention_days` 和 `asset_overrides`）、`capacity_budget`、`capacity_alert_thresholds`。
- EdgeNode 配置面板：展示 `edge_nodes` 配置，提供新建、编辑和删除；表单覆盖 `site`、能力标签列表和 `capacity_budget`。
- 节点管理面板：展示运行态节点列表，提供注册、cordon/uncordon、drain、取消排空、drain 进度查看和期望状态入口。
- 期望状态对话框：读取 `/nodes/{node_id}/desired-state/status` 与 `/nodes/{node_id}/desired-state`，展示版本、ETag、收敛状态、未完成变更、conditions、错误和最近回报时间，支持手动刷新。

节点注册表单复用 `parse_capabilities_payload` 接受的字段语义，提供身份、站点、版本以及 GPU/NPU、嵌入模型、流容量、CPU、内存、磁盘、网络和能力特性等结构化输入；EdgeNode 配置中的 `capabilities` 作为标签列表编辑。表单提交期间禁用重复提交，成功或失败后通过 SWR `mutate` 刷新相关列表；409 冲突提示重新加载最新配置，503 提示稍后重试。

替代方案是引入独立的管理页面或全屏路由，这会让运维需要在多个入口切换，并且无法复用 Scale 页面已有的状态摘要和视觉规范，因此不采用。

### 决策 5：drain 进度采用活动期间轮询，期望状态按需刷新

drain 启动或取消后立即刷新节点列表，并在节点处于 draining 状态时对 drain 进度接口进行短间隔轮询；排空完成或用户关闭对话框后停止轮询。期望状态对话框打开时请求最新状态并保留手动刷新按钮，不新增 WebSocket 管理订阅。

替代方案是为管理页面增加新的 WebSocket 主题，但这需要额外的主题分类、认证和广播过滤逻辑，且当前刷新和轮询已能满足管理操作反馈，因此不采用。

### 决策 6：沿用系统页面视觉规范并集中处理本地化

新增表单、确认框、状态标签、卡片和错误提示均使用现有 UI 组件与 `rounded-lg bg-background_alt` 风格，页面根容器、标题层级、筛选栏和空状态与存储、摄像头页面保持一致。所有用户可见文本、枚举、校验提示和操作结果使用 `views/system` 命名空间的中英文翻译，动态状态值在未知时回退为原始值。对话框保证键盘焦点管理、可关闭性和明确的确认/取消路径。

## Risks / Trade-offs

- [并发编辑或两个管理员同时保存导致覆盖] → 使用配置文件锁串行化写入，并通过 `If-Match`/配置版本检查返回 409，前端提示重新加载后再提交。
- [配置写入失败导致 YAML 损坏或部分更新] → 在内存中完成更新和 `FrigateConfig` 校验后再原子写入，任何校验或写入异常都恢复原始配置并返回字段路径。
- [删除 Site 破坏摄像头或 EdgeNode 引用] → 在锁内执行引用检查，存在引用时返回 409 并保持配置不变，前端二次确认删除影响。
- [运行时刷新后期望状态或页面显示滞后] → 写入成功后同步刷新运行时配置和 `ConfigState` 版本并发布通知，前端在操作成功后重新拉取节点和期望状态。
- [删除 EdgeNode 配置与删除节点运行态混淆] → 在 UI 和 API 文案中明确区分“删除节点配置”与“节点运行态记录”，删除仅移除 YAML 配置并保留注册历史。
- [复杂嵌套表单产生难以理解的错误] → 表单按 Site 功能分区展示，后端错误映射到具体字段路径，前端同时提供摘要提示和字段级错误。
- [管理员误执行 cordon/drain] → 操作前展示影响说明并要求确认，提交期间禁用按钮，drain 支持取消并展示进度。
- [配置模型后续增加字段导致前后端漂移] → 后端以 `SiteConfig`/`EdgeNodeConfig` 模型为唯一校验来源，前端类型和表单测试覆盖字段映射，必要时随 schema 更新。

## Migration Plan

1. 先部署后端配置读写接口、读取字段扩展和管理员权限校验，保持现有单机模式和当前无 `sites`/`edge_nodes` 的配置兼容；旧配置无需迁移，缺失时视为空映射。
2. 部署前端管理界面和中英文翻译，发布前通过构建、静态检查和浏览器流程验证新建/编辑/删除、cordon/drain、期望状态查看及权限限制。
3. 验证配置写入后 `ConfigState` 版本递增、配置变更通知正常发布、节点期望状态出现新版本；确认删除被引用 Site 时返回 409 且 YAML 不变。
4. 回滚时先回退前端入口，再移除新增 API；已经写入的 Site/EdgeNode 配置仍符合现有配置模型，可继续由集群运行时使用，必要时从配置备份或版本管理系统恢复删除前的 YAML。
