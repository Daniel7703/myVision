# Tasks

## 1. NodeRegistry 注销能力

- [x] 1.1 在 `myVision/scale/node_registry.py` 增加受锁保护的 `unregister(node_id)` 方法，校验标识符与关闭状态、在记录不存在时抛出 `NodeNotFoundError`、删除 `scale_node_registry` 对应行并提交事务，验证单元测试覆盖成功注销、未知节点、非法标识符、关闭注册表和重新打开 SQLite 后记录不存在。
- [x] 1.2 在 `myVision/test/test_scale_node_registry.py` 补充注销后可重新注册且生成新记录、注销不修改 `runtime_status_json` 之外其他表或历史数据的断言，并运行 `.venv/bin/python -u -m unittest myVision.test.test_scale_node_registry` 通过。

## 2. OwnershipCoordinator 注销保护

- [x] 2.1 在 `myVision/scale/ownership.py` 增加协调器级节点注销入口及专用冲突错误，在协调器锁内检查目标节点 `draining` 状态和未过期活动摄像头租约，存在占用时抛出包含 `draining` 与 `active_cameras` 的错误，否则调用 `NodeRegistry.unregister`，验证单元测试覆盖活动租约拒绝、draining 拒绝以及释放租约或取消 drain 后成功注销。
- [x] 2.2 在 `myVision/test/test_scale_ownership.py` 或现有 ownership/drain 测试文件补充协调器注销保护的单元测试，并运行对应 unittest 通过。

## 3. 管理员 DELETE /api/nodes/{node_id} 接口与契约

- [x] 3.1 在 `myVision/api/app.py` 增加管理员专用 `DELETE /api/nodes/{node_id}`，成功返回 `{success: true, node_id, deleted: true}`，将非法标识符映射为 400 `validation_error`、未知节点为 404 `not_found`、占用或排空为 409 `node_in_use`（包含 `draining` 与 `active_cameras`）、注册表异常为 503 `registry_unavailable` 的结构化错误，验证 HTTP 测试覆盖 401/403/200/400/404/409/503。
- [x] 3.2 在 `myVision/test/http_api/test_http_scale_nodes.py` 或相邻测试文件补充成功注销后节点列表移除、单节点查询 404、重新注册恢复、活动租约/排空 409、注销不修改 YAML 配置/EdgeNode 配置/期望状态历史等断言，并运行相关 HTTP unittest 通过。
- [x] 3.3 运行 `.venv/bin/python generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml` 鉴权标注，并运行 `.venv/bin/python generate_api_auth_spec.py --check` 以及 `.venv/bin/ruff check`、`.venv/bin/ruff format --check`、`.venv/bin/python -u -m mypy --config-file myVision/mypy.ini myVision` 确认通过。

## 4. 前端运行时节点删除入口与流程

- [x] 4.1 在 `web/src/api/scale.ts` 增加 `deleteNode(nodeId)` 请求封装与类型，复用 `ScaleApiError` 解析结构化错误；在 `web/e2e/unit/scale-forms.test.ts` 或新增单元测试中验证成功响应和 409/404/503 错误解析，运行 `cd web && node --test e2e/unit/scale-forms.test.ts` 通过。
- [x] 4.2 在 `web/src/views/system/scale/NodeLifecycleDialogs.tsx` 增加运行时节点删除确认对话框，支持取消/Escape 不请求、提交中禁用、成功 toast、409 占用信息、404/503/401/403 本地化错误和 `useDialogFocusRestore` 焦点恢复，并在 `web/public/locales/en/views/system.json` 与 `web/public/locales/zh-CN/views/system.json` 补齐中英文文案。
- [x] 4.3 在 `web/src/views/system/ScaleManagementMetrics.tsx` 的运行时节点行增加仅管理员可见的删除按钮，成功后通过现有刷新回调刷新节点、Site 和迁移列表；在 `web/e2e/helpers/scale-mock.ts` 增加 `DELETE /nodes/{node_id}` 默认处理器和状态移除，验证 `web/e2e/specs/scale-management.spec.ts` 覆盖取消、确认成功、409 冲突、503 重试、404 与非管理员无入口场景。
- [x] 4.4 更新 `docs/docs/configuration/scale.md` 说明运行时节点注销接口、确认流程、活动租约/排空保护以及其与删除 EdgeNode 持久化配置的区别；运行 `cd web && npm run prettier:write`、`npm run lint`、`npm run i18n:extract:ci`、`npm run e2e:lint`、`npm run build` 和严格模式 Playwright 规格测试通过。

## 5. 集成验证与收尾

- [x] 5.1 运行后端相关 unittest（节点注册表、ownership、HTTP scale 节点与配置测试）、ruff、mypy 和 API 鉴权规范检查，确认新增删除接口不影响现有 Site/EdgeNode 配置与期望状态测试。
- [x] 5.2 运行前端单元测试、严格模式 Playwright 桌面与移动端流程、lint、i18n 检查和构建，确认新增删除入口在桌面与移动端均无控制台错误且非管理员不可见。
- [x] 5.3 运行 `openspec validate runtime-node-unregister --strict` 与 `openspec status --change runtime-node-unregister`，确认所有 artifacts 与任务完整后逐项勾选任务。

## Workflow follow-up

- 实现验证完成后向用户报告结果，并在用户确认后归档该 OpenSpec 变更。
