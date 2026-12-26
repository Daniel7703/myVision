# Tasks

## 1. Backend Site and EdgeNode Config API

- [x] 1.1 扩展 `GET /api/sites` 与 `GET /api/sites/{site_id}` 返回完整的 Site 配置字段，包括 `capacity_alert_thresholds`，并保持现有节点、摄像头摘要字段兼容。验证：在 `myVision/test/http_api/` 增加响应字段断言测试，运行相关 unittest 通过。
- [x] 1.2 新增管理员专用 `GET /api/edge-nodes` 与 `GET /api/edge-nodes/{node_id}` 配置查询接口，返回 `site`、`capabilities`、`capacity_budget` 配置字段，未知节点返回 404。验证：新增接口测试覆盖列表、单条和未知节点场景。
- [x] 1.3 在 `myVision/api/config_write.py` 或相邻模块实现 Site/EdgeNode 配置写入公共流程，复用文件锁、YAML 原子更新、`FrigateConfig.parse` 校验和失败回滚，并在成功后调用运行时配置刷新与 `update_config_state`，返回 `config_version`、`etag` 与 `restart_required`。验证：单元测试覆盖成功写入、校验失败回滚、文件锁超时 503、运行时配置版本递增和期望状态版本更新。
- [x] 1.4 新增管理员专用 `PUT /api/sites/{site_id}`，支持创建与完整替换 Site 配置，校验 `retention_policy`（含 custom 必须提供合法 `retention_days`）、容量预算和告警阈值，支持 `If-Match` 配置版本冲突返回 409，校验错误返回带字段路径的 400 且不泄露敏感值。验证：接口测试覆盖创建、更新、400、409、401、403，并确认失败时配置文件不变。
- [x] 1.5 新增管理员专用 `DELETE /api/sites/{site_id}`，未知 Site 返回 404，被 camera 或 edge_node 引用时返回 409 且保留配置；新增管理员专用 `PUT/DELETE /api/edge-nodes/{node_id}`，校验 Site 引用，删除仅删除持久化配置并保留 NodeRegistry 运行记录。验证：接口测试覆盖引用冲突、删除成功、未知资源 404 和运行记录保留行为。
- [x] 1.6 更新配置写入错误映射和响应模型，确保 4xx/503 响应结构一致、包含字段路径和可读原因、空更新请求返回 400。验证：接口测试覆盖错误结构和脱敏断言，并通过 ruff、mypy 检查。
- [x] 1.7 为新端点补充管理员鉴权信息并重新生成 OpenAPI 鉴权规范，更新相关 API 文档与后端测试。验证：运行 `python3 generate_api_auth_spec.py` 与 `python3 generate_api_auth_spec.py --check`，相关后端 unittest 全部通过。

## 2. Frontend API Client and Sites Management

- [x] 2.1 在前端新增 Site/EdgeNode 配置 API 客户端、请求/响应类型与错误解析，映射 400 字段路径错误、404、409 版本冲突和 503 重试提示。验证：TypeScript 类型检查、相关单元测试和构建通过。
- [x] 2.2 在系统 -> 规模管理 -> 站点面板实现 Site 列表、创建、编辑、删除流程，表单覆盖 `name`、`semantic_search`、`retention_policy`、`capacity_budget`、`capacity_alert_thresholds`，并处理 custom retention days 校验、删除确认和 409 引用冲突提示。验证：增加表单校验/序列化测试和 Playwright 流程用例，运行前端测试通过。
- [x] 2.3 为 Site 管理流程补充 en/zh-CN 文案键与错误提示，保持当前 Scale 页面的 Tabs、卡片、空态、加载态和按钮风格。验证：运行 `npm run i18n:extract:ci` 与 `npm run build`，页面在中文和英文下无硬编码文案。
- [x] 2.4 更新规模管理相关文档，说明 Site 配置字段、创建/编辑/删除流程和引用保护行为。验证：文档变更通过项目文档测试，相关链接与示例有效。

## 3. EdgeNode Config Management UI

- [x] 3.1 在节点面板新增 EdgeNode 配置列表与创建/编辑/删除表单，支持 `site` 选择、`capabilities` 标签编辑和 `capacity_budget` 配置，并校验 Site 引用和删除影响提示。验证：增加表单校验/序列化测试和 Playwright 流程用例，确认删除配置不影响运行记录展示。
- [x] 3.2 将 EdgeNode 配置 CRUD 接入现有 SWR 数据刷新流程，在创建、编辑、删除成功后刷新 Sites/Nodes 数据，并正确展示冲突与校验错误。验证：Playwright 用例覆盖成功、400、409 和网络错误提示。
- [x] 3.3 为 EdgeNode 配置管理补充 en/zh-CN 文案键和错误提示，确保标签、空态、删除确认与系统其他页面一致。验证：运行 i18n 检查、构建和组件 lint。

## 4. Node Registration, Lifecycle and Desired State UI

- [x] 4.1 在节点面板实现边缘节点注册对话框，支持 `node_id`、`site`、`version` 和结构化能力字段（GPU/NPU、嵌入模型、流容量、CPU/内存/磁盘/网络、特性），提交调用 `/api/nodes/register` 并处理成功、400、503 反馈，成功后刷新节点列表。验证：表单校验测试和 Playwright 注册流程用例通过。
- [x] 4.2 为节点行增加 cordon/uncordon 操作，带确认、提交中禁用重复点击、成功后刷新节点状态和错误提示。验证：Playwright 用例覆盖确认、取消、成功状态更新和失败提示。
- [x] 4.3 为节点行增加 drain、取消排空和排空进度查看流程，支持可选 `target_node_id`，在排空中轮询进度并在完成后刷新节点与迁移信息。验证：Playwright 用例和接口 mock 测试覆盖 drain 启动、进度展示、取消排空和错误恢复。
- [x] 4.4 增加期望状态查看对话框，展示 `desired_version`、`applied_version`、`config_version`、ETag、`convergence_state`、`converged`、`pending_changes`、conditions、错误和 `last_reported_at`，支持手动刷新及 404 未配置节点提示。验证：Playwright 用例覆盖状态字段渲染、刷新、304/404 和错误状态。
- [x] 4.5 为注册、生命周期操作和期望状态界面补充 en/zh-CN 文案与可访问性属性，确保键盘导航、焦点管理和读屏标签可用，视觉风格与系统存储/摄像头页面一致。验证：运行 i18n 检查、eslint 和 Playwright 无障碍冒烟检查。

## 5. Integration, Docs and Verification

- [x] 5.1 更新文档与示例，说明前端 Site/EdgeNode 配置管理、节点注册、cordon/drain 和期望状态查看操作，以及配置写入版本冲突与重启提示。验证：相关文档测试和示例校验通过。
- [x] 5.2 执行后端集成验证：运行相关 unittest、ruff、mypy 与 `python3 generate_api_auth_spec.py --check`，确认配置写入后 ConfigState 版本、通知事件和期望状态版本一致更新。验证：所有后端检查命令退出码为 0。
- [x] 5.3 执行前端集成验证：运行 prettier、eslint、`npm run build`、`npm run i18n:extract:ci` 和相关 Playwright 用例，确认管理员与非管理员权限行为、配置 CRUD、节点生命周期和期望状态流程符合规格。验证：所有前端检查与端到端用例通过，浏览器控制台无新增错误。
- [x] 5.4 运行 OpenSpec 严格校验并复核变更范围，确认未修改单机默认部署行为且无未计划的协议或调度变更。验证：`openspec validate edge-node-management-ui --strict` 通过，`openspec status --change edge-node-management-ui` 显示全部 artifact done。

## Workflow follow-up

- 实现完成并经用户评审后，使用 OpenSpec archive 流程归档 `edge-node-management-ui`，并确认主 specs 包含新增的两个能力。
