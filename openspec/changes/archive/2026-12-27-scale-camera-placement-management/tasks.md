# Tasks

## 1. 配置模型与调度约束

- [x] 1.1 在 `myVision/config/camera/camera.py` 增加 `CameraPlacementConfig` 与 `CameraConfig.placement`，并在 `FrigateConfig` 校验中检查站点存在、节点存在且同站点、硬性与软性节点不冲突、能力标签合法；同时检查 EdgeNode 删除和更新时的摄像头 placement 引用。通过新增配置校验单元测试与 Site/EdgeNode 配置 HTTP 测试验证。 
- [x] 1.2 为新增配置字段补充英文和中文标题与描述，运行 `.venv/bin/python generate_config_translations.py` 更新 `web/public/locales/en/config/` 与 `web/public/locales/zh-CN/config/` 产物，并验证配置枚举与翻译检查通过。
- [x] 1.3 在调度模块实现共享摄像头需求解析，扩展 `CameraDemand`、`PlacementReason`、`PlacementDecision` 和候选能力提取以支持硬性节点、软性首选节点、能力并集和 `required_node_unavailable`；让 `POST /api/scheduler/admission` 与 `GET /api/scheduler/status` 复用该逻辑。通过调度器单元测试和调度 HTTP 测试验证硬性拒绝、软性回退、降级/cordon/drain 不可绕过及能力更新生效。
- [x] 1.4 更新 `docs/docs/configuration/scale.md` 的摄像头配置、Site 与 Node 归属区别、placement 字段和亲和/容量调度规则，验证文档描述与配置模型一致且不包含 em dash 字符。

## 2. 位置事务与期望状态

- [x] 2.1 在 `myVision/scale/ownership.py` 增加 `assign_camera`、`release_camera`、位置结果/异常类型及期望状态同步辅助逻辑，保证首次分配幂等、跨节点冲突、显式目标失败不回退、释放 epoch 校验和租约历史保留。通过新增协调者单元测试验证成功、幂等、冲突、释放和错误场景。
- [x] 2.2 扩展 `migrate_camera`、`reassign_expired_cameras` 和 `drain_node` 以复用位置需求解析，并在迁移/重分配/排空时同步源节点和目标节点期望状态、写入围栏与失败补偿回滚。通过协调者故障注入测试验证源或目标应用失败时源租约与期望状态保持不变且无遗留位置声明。
- [x] 2.3 实现活动未过期租约拥有摄像头的统一查询，并让所有节点期望状态生成、查询和状态更新路径使用 `owned_cameras` 过滤；调整现有期望状态测试并新增测试验证无租约返回空摄像头、分配/迁移/释放后两端 `cameras` 与 `camera_allocations` 一致且 `desired_version` 正确提升。
- [x] 2.4 更新 `docs/docs/configuration/scale.md` 中位置操作、迁移源节点同步、释放不触发自动重分配和期望状态按有效租约渲染的语义，验证与 API/协调者行为一致且不包含 em dash 字符。
- [x] 2.5 在 `OwnershipCoordinator` 增加 `renew_node_leases`，并让 HTTP 与 WebSocket 节点心跳续约该节点持有的活动未过期摄像头租约，保持 epoch 且不复活过期、释放或撤销租约；补充协调者、HTTP 和 WebSocket 回归测试并更新规模文档与规格。

## 3. 位置管理 HTTP API

- [x] 3.1 在 `myVision/api/app.py` 实现管理员 `GET /api/placements`，支持 `camera_id`、`site_id`、`node_id`、`state` 过滤、分页字段、未绑定状态和位置约束信息，并返回结构化 401/403/校验错误。通过 HTTP 测试验证过滤、字段、排序/分页和权限。
- [x] 3.2 实现管理员 `POST /api/placements` 与 `DELETE /api/placements/{camera_id}`，接入协调者新增方法并映射 `placement_conflict`、`placement_unavailable`、`lease_conflict`、`placement_apply_failed`、`not_found`、`validation_error` 和 `placement_unavailable_service` 结构化错误；同步验证 `POST /api/migrations` 新需求解析、源节点同步和旧响应字段兼容。通过 HTTP 测试覆盖成功、幂等、404/409/503、认证权限与迁移兼容。
- [x] 3.3 运行 `.venv/bin/python generate_api_auth_spec.py` 重新生成 `docs/static/frigate-api.yaml`，并运行 `.venv/bin/python generate_api_auth_spec.py --check` 验证新增位置路由鉴权标注与源码一致。

## 4. 前端位置管理 UI

- [x] 4.1 在 `web/src/api/scale.ts` 增加位置列表、分配、释放及相关类型与函数，扩展 `ScaleApiError` 解析 `reason`、`blocked_dimensions`、`current_epoch` 和亲和诊断字段；在 `web/e2e/unit/scale-forms.test.ts` 增加结构化位置错误和辅助逻辑测试并运行 `cd web && node --test e2e/unit/scale-forms.test.ts`。
- [x] 4.2 新增 `web/src/views/system/scale/PlacementManagement.tsx` 并在 `ScaleManagementMetrics.tsx` 加入管理员位置分区，包含过滤、未配置站点提示、分配/迁移对话框及调度预检展示、释放确认、提交禁用、取消/Escape 无请求、焦点恢复、成功刷新位置/节点/站点/迁移和本地化错误详情；在同改动中补全中英文 locale 文案并通过 `npm run i18n:extract:ci`。
- [x] 4.3 在节点运行时列表获取 `capabilities` 并展示能力标签与当前已绑定摄像头摘要，位置分配/迁移/释放后刷新节点和位置数据；补充中英文文案并验证 `npm run i18n:extract:ci` 与 TypeScript 构建通过。
- [x] 4.4 扩展 `web/e2e/helpers/scale-mock.ts` 的租约/位置/调度预检状态和处理器，并在 `web/e2e/specs/scale-management.spec.ts` 增加桌面与移动端位置场景，覆盖非管理员隐藏、过滤、未配置站点禁用、预检阻塞、分配/迁移成功、释放确认、取消/Escape 焦点恢复、提交禁用、刷新及 400/401/403/404/409/503 错误保留输入。通过 `npm run e2e:build` 和 strict Playwright 规模管理用例验证。
- [x] 4.5 更新 `docs/docs/configuration/scale.md` 的位置管理 UI 操作说明、调度预检与释放影响说明，并列出位置 API 与期望状态行为示例，验证文档与界面文案一致且不包含 em dash 字符。

## 5. 规模管理操作补全

- [x] 5.1 扩展容量面板的站点、节点、摄像头和时间窗口过滤，接入调度状态与调度预检接口并展示节点能力、容量/使用量、资格和违规原因；补充中英文文案并用 SWR 查询键与过滤参数变化测试/构建验证。
- [x] 5.2 在节点运行时列表增加能力编辑对话框，复用运行时能力更新 API 与现有表单/错误/焦点模式，提交禁用、失败保留输入并刷新节点、调度状态和位置数据；补充中英文文案并验证表单辅助逻辑与构建。
- [x] 5.3 扩展迁移面板的摄像头、来源节点、目标节点、结果和数量过滤，增加管理员重分配过期租约确认对话框、结果摘要与未解决中断提示，成功后刷新迁移、节点、站点和位置数据；补充中英文文案并验证对话框状态与构建。
- [x] 5.4 增加只读保留策略查看卡片，支持站点与摄像头过滤并展示模板、有效天数、资源覆盖、来源和元数据提示；扩展媒体索引面板的摄像机、节点、类型和可用性过滤。补充中英文文案并验证空态、404、加载和错误状态。
- [x] 5.5 扩展 `web/e2e/helpers/scale-mock.ts` 的节点能力更新、调度状态/预检、迁移重分配、保留策略和媒体索引处理器，并在 `web/e2e/specs/scale-management.spec.ts` 增加桌面与移动端场景覆盖操作补全、非管理员隐藏、加载/空态/错误及键盘焦点。通过 `npm run e2e:lint`、`npm run e2e:build` 和 strict Playwright 验证。
- [x] 5.6 更新 `docs/docs/configuration/scale.md` 的容量与调度状态、节点能力维护、迁移重分配、保留策略查看和媒体索引过滤说明，验证文档与现有及新增 API 字段一致且不包含 em dash 字符。

## 6. 集成验证

- [x] 6.1 运行后端格式、静态检查、类型检查和测试套件，包含 `.venv/bin/ruff format --check myVision`、`.venv/bin/ruff check myVision`、`.venv/bin/python -u -m mypy --config-file myVision/mypy.ini myVision`、相关新增测试及完整后端测试，确认全部通过且 API 鉴权规范检查通过。
- [x] 6.2 运行前端格式化、lint、国际化和构建检查，包含 `cd web && npm run lint`、`npm run i18n:extract:ci`、`npm run build`、`npm run e2e:build`、单元测试与 strict Playwright 桌面/移动端规模管理用例，确认全部通过。
- [x] 6.3 运行 `openspec validate scale-camera-placement-management --strict` 和 `openspec status --change scale-camera-placement-management`，确认规格校验通过、产物完整且任务勾选与实现一致。

## Workflow follow-up

- 在所有实现与验证完成后，等待用户确认再执行 OpenSpec archive 流程。
- 归档前确认已有未归档变更与本变更的规格同步要求满足项目评审约定。
