# Tasks

## 1. 后端模型资产与校验

- [x] 1.1 新增 `myVision/api/detection_models.py` 路由骨架和 `Tags.models`，在 `myVision/api/fastapi_app.py` 注册，验证 `GET /api/models` 出现在 OpenAPI schema 中
- [x] 1.2 实现模型资产目录 `MODEL_CACHE_DIR/imported/<model_id>/`、`metadata.json` 结构和原子写入，验证单测覆盖创建、读取和失败清理
- [x] 1.3 实现 ONNX 输入/输出 shape 读取（使用 `onnxruntime.InferenceSession`，不依赖 `onnx` 包），验证单测覆盖 4D 输入、动态维度和缺失输出
- [x] 1.4 实现 OpenVINO IR 读取（使用 `openvino.Core().read_model`）和 `.xml`/`.bin` 配对校验，验证单测覆盖缺失 `.bin` 和有效 IR
- [x] 1.5 实现 `yolo-generic` 输出兼容性校验、COCO-80 labelmap 类别数校验和 `(1, 300, 6)` 端到端头拒绝，验证单测覆盖通过、类别数不匹配和端到端拒绝
- [x] 1.6 实现扩展名白名单、大小上限、路径穿越防护和 `safe_join` 约束，验证单测覆盖非法路径、超大文件和错误扩展名

## 2. 后端导入、删除与安全

- [x] 2.1 实现 `POST /api/models/import/upload`，支持 ONNX、OpenVINO `.xml` + `.bin` 和可选 labelmap，验证 API 测试覆盖成功导入、缺文件和未授权请求
- [x] 2.2 实现 `POST /api/models/import/url`，限制 HTTPS、校验 DNS 解析结果、逐跳检查重定向、流式限流和超时，验证单测覆盖 localhost、私网、链路本地地址和恶意重定向
- [x] 2.3 实现 `POST /api/models/validate` 和 `GET /api/models`，验证 API 测试覆盖已认证读取、admin 校验和未知模型错误
- [x] 2.4 实现 `DELETE /api/models/{model_id}`，只允许删除 `model_cache/imported/` 下的资产，并检查 `models` 和相机 scene 引用，验证测试覆盖成功删除、被引用冲突和 Frigate+ 拒绝
- [x] 2.5 为导入、校验、删除路由加 `require_role(["admin"])`，验证非管理员请求返回 403 且不产生文件
- [x] 2.6 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，并用 `python3 generate_api_auth_spec.py --check` 验证

## 3. 配置兼容与模型分配

- [x] 3.1 确认导入模型的 `path` 能通过现有 `FrigateConfig.parse` 校验，验证配置测试覆盖 `model_cache/imported/` 路径和缺失文件错误
- [x] 3.2 确认 `models` 多 scene、`cameras.*.detect.scene` 和 `default` 回退逻辑无需新增配置字段，验证配置测试覆盖默认分配和单相机覆盖
- [x] 3.3 增加配置校验：scene 必须存在、同一路径不能重复注册、被引用的导入模型不能删除，验证单测覆盖这些错误路径
- [x] 3.4 确认 `/config/set` 保存模型和相机 scene 后仍执行现有整体校验、FileLock 和失败回滚，验证 API 测试覆盖成功保存和非法 scene 回滚

## 4. 前端页面骨架与模型目录

- [x] 4.1 新增模型资产 API client 和 TypeScript 类型，覆盖列表、上传、URL 导入、校验和删除，验证类型检查和相关请求单测
- [x] 4.2 新建 `DetectionModelsView`，提供 Manage 和 Advanced 两个 tab，并在 `web/src/pages/Settings.tsx` 替换 `SystemDetectionModelsPage` 注册，验证设置页导航和 tab 渲染
- [x] 4.3 在 Manage 视图实现模型目录表格，展示 scene、文件、设备、使用相机、来源、加载状态和推理速度，验证组件测试覆盖空目录、多模型和状态未知
- [x] 4.4 增加 `detectionModels` 命名空间下的页面、目录、状态和空态文案，运行 `npm run i18n:extract` 验证英文 locale 同步
- [x] 4.5 验证 Advanced tab 仍渲染现有 `SingleSectionPage sectionKey="models" level="global"`，原有字段和保存行为不变

## 5. 前端模型导入向导

- [x] 5.1 实现 Upload/URL 来源切换、ONNX/OpenVINO 格式选择和文件校验提示，验证组件测试覆盖缺 `.bin`、错误扩展名和空文件
- [x] 5.2 实现元数据表单和 YOLO26n 预设（640x640、`yolo-generic`、NCHW、RGB、float、COCO-80），验证预设填充和手动覆盖
- [x] 5.3 实现 labelmap 选择、类别数提示和 AGPL-3.0 许可提示，验证组件测试覆盖许可文本和类别数错误
- [x] 5.4 接入导入 API，展示进度、成功结果和后端校验错误，验证成功、失败和重试路径
- [x] 5.5 在 `docs/docs/configuration/object_detectors.md` 增加 YOLO26n 导出、COCO-80、导入和许可说明，验证文档中的命令和路径与实现一致

## 6. 前端分配、删除与重启

- [x] 6.1 实现全局 `default` 模型卡片和每相机 `detect.scene` 下拉，验证组件测试覆盖默认回退和单相机覆盖
- [x] 6.2 实现多选批量应用模型，验证批量保存只更新选中相机且不影响其他相机
- [x] 6.3 通过 `/config/set` 保存分配，展示变更摘要和“需要重启检测进程”提示，验证成功保存和保存失败回滚提示
- [x] 6.4 实现删除确认、引用冲突提示和删除后目录刷新，验证组件测试覆盖成功删除、被引用阻止和 Frigate+ 不可删除
- [x] 6.5 在文档中补充模型分配、重启、回滚到 MobileDet 和删除限制，验证文档步骤与 UI 行为一致

## 7. 集成与端到端验证

- [x] 7.1 新增前端 E2E 覆盖进入 Detection models、查看模型列表、打开导入向导和切换 Advanced，验证 `npm run e2e` 通过
- [x] 7.2 新增后端 API 集成测试，覆盖导入 -> 校验 -> 分配 -> 保存 -> 删除的完整流程，验证测试隔离临时 `model_cache`
- [x] 7.3 用 YOLO26n 在 `xiaomi_c700` 上做人工冒烟：导入、分配、重启、确认 `inference_speed` 和检测画面，再回滚到 `default`
- [x] 7.4 运行后端 `uvx ruff format --check myVision/`、`uvx ruff check myVision/`、目标 unittest 和 mypy，验证全部通过
- [x] 7.5 运行前端 `npm run lint`、`npm run build` 和 `npm run i18n:extract:ci`，验证全部通过

## Workflow follow-up

- 在项目 review 通过后归档该 change，并确认主 specs 与 `docs/static/frigate-api.yaml` 已同步。
