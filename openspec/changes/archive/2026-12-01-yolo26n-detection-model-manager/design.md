# Design

## Context

Frigate 当前默认使用 SSDLite MobileDet（`/cpu_model.tflite`，320x320），`models` 配置已经支持多 scene 和每相机 `detect.scene`，但 Settings 中的 Detection models 只是一个通用配置表单。用户需要手工准备权重、填写 `path`、`labelmap_path`、输入尺寸、颜色格式和 `model_type`，无法在 UI 中导入、校验或查看模型状态。

YOLO26n 的默认 one-to-many 导出可以被现有 `yolo-generic` 后处理解析，但 80 类 COCO labelmap、640x640 输入、NCHW/RGB/float 配置以及端到端输出头限制都容易配错。本次设计在不改变现有配置模型和默认 MobileDet 的前提下，为模型导入、校验、分配和回滚提供独立管理界面。

约束：

- 模型切换仍需要重启检测进程，首版不实现热切换。
- 不把 YOLO26n 权重或第三方模型提交进仓库。
- 不改变现有 `models` 字段、Frigate+、profiles/overrides 和手写 YAML 的语义。
- 导入和删除是管理员操作；模型文件必须限制在 `model_cache` 内。
- 复用现有配置写入路径 `/config/set`，不新增第二套配置持久化逻辑。

## Goals / Non-Goals

### Goals

- 提供 Settings > System > Detection models 独立管理页，包含 Manage 和 Advanced 两个视图。
- 支持管理员上传 ONNX、OpenVINO IR 或从 HTTPS URL 导入模型，并保存到 `model_cache`。
- 自动或手动填写模型元数据，支持 YOLO26n 预设和 COCO-80 labelmap。
- 在导入和保存前校验模型输入输出、labelmap 类别数和 Frigate 后处理兼容性。
- 展示模型目录、使用相机、加载状态和推理速度。
- 支持全局 `default` 和每相机 `detect.scene` 分配，支持批量应用和重启提示。
- 保留现有高级配置表单作为 Advanced 视图和回滚入口。

### Non-Goals

- 不实现模型训练、模型市场或自动下载任意第三方模型。
- 不实现检测进程热切换。
- 不支持 YOLO26 `nms=False` 端到端 `(1, 300, 6)` 输出头。
- 不默认打包 YOLO26n 权重，也不改变 MobileDet 的默认地位。
- 不支持非管理员导入、校验或删除模型。
- 首版不支持 TFLite 导入；现有 TFLite 模型继续通过 Advanced 配置使用。
- 不替代 profiles/overrides 机制，也不改变 Frigate+ 模型下载流程。

## Decisions

### 1. 独立页面复用现有设置路由

将 `web/src/pages/Settings.tsx` 中的 `SystemDetectionModelsPage` 替换为新的 `DetectionModelsView`，仍注册在 `systemDetectorsAndModel`，因此导航、权限和路由保持不变。

`DetectionModelsView` 使用两个 tab：

- **Manage**：模型目录、导入向导、全局默认和每相机分配。
- **Advanced**：嵌入现有 `SingleSectionPage sectionKey="models" level="global"`，保留全部字段、校验、保存和重启提示。

这样既提供专用管理体验，又不复制或削弱现有 RJSF 配置表单。高级用户仍可直接编辑 `models`，现有书签和设置入口不失效。

替代方案：

- 只增强现有 `ModelsField`：改动集中，但无法提供独立导入/状态/分配体验，且会让配置表单进一步复杂化。
- 新建完全独立页面并移除旧表单：体验统一，但会丢失现有高级字段和 Frigate+ 流程，风险较高。

### 2. 配置读取复用现有 API

Manage 视图通过现有 `GET /config` 读取 `models` 和 `cameras.*.detect.scene`，通过现有 `GET /stats` 读取检测器推理速度；不新增重复的配置读取 API。

模型目录中的“已配置模型”来自 `config.models`；导入但尚未分配的模型来自新的模型资产 API。两者在 UI 中合并展示，但保留来源标识：

- `configured`：已出现在 `models` 中。
- `imported`：已保存到 `model_cache/imported/`，尚未分配 scene。
- `plus`：Frigate+ 模型，只读，不允许通过模型管理页删除。

### 3. 配置写入统一走 `/config/set`

全局默认和每相机分配都通过现有 `PUT /config/set` 写入，请求中包含更新后的 `models` 和 `cameras` 配置，并设置 `requires_restart: 1`。前端不直接写 YAML，也不新增模型分配专用写接口。

保存流程：

1. 读取当前配置，合并模型和相机 scene 变更。
2. 调用 `/config/set`。
3. 后端执行现有 `FrigateConfig.parse` 校验；失败时回滚并返回错误。
4. 成功后显示“需要重启检测进程”提示，不自动重启。

这样模型分配与现有配置保存共享校验、锁、凭据恢复和回滚逻辑。

### 4. 模型资产 API 只负责文件生命周期

新增 `myVision/api/detection_models.py`，注册到 `create_fastapi_app`，使用独立的 `Tags.models`。建议接口：

- `GET /api/models`：列出导入资产及元数据；已认证用户可读。
- `POST /api/models/import/upload`：multipart，管理员；字段包括模型文件、可选 OpenVINO `.bin`、可选 labelmap 和 JSON 元数据。
- `POST /api/models/import/url`：JSON，管理员；字段包括模型 URL、可选 labelmap URL、文件名和元数据。
- `POST /api/models/validate`：JSON，管理员；校验已存在文件或待导入元数据。
- `DELETE /api/models/{model_id}`：管理员；只删除导入资产。

模型资产使用 UUID 作为 `model_id`，不直接用 scene 作为删除键，避免 scene 重命名或复用导致误删。删除时检查配置引用；被相机或 `models` 引用时拒绝删除，要求先重新分配。

### 5. 导入目录和元数据

导入文件保存到：

```text
MODEL_CACHE_DIR/imported/<model_id>/
  model.onnx | model.xml + model.bin
  labelmap.txt
  metadata.json
```

`metadata.json` 记录：

- 原始文件名、大小、SHA-256。
- 来源（upload/url）和原始 URL。
- 导入时间、许可标识（例如 `AGPL-3.0`）。
- 模型格式、输入形状、输出形状、输入布局、像素格式、数据类型。
- `model_type`、labelmap 类别数、YOLO26n 预设标识。

目录和文件名必须经过清理；所有路径通过 `safe_join` 限制在 `MODEL_CACHE_DIR/imported/` 内。写入使用临时目录或 `.part` 文件，校验通过后原子 rename，失败时清理临时内容。

### 6. 模型校验使用现有运行时

不引入新的 Python 依赖：

- ONNX：使用 `onnxruntime.InferenceSession` 读取输入/输出形状。当前环境未安装 `onnx` 包，不能依赖 `import onnx`。
- OpenVINO：使用 `openvino.Core().read_model` 读取 IR 输入/输出形状。
- 现有 `onnxruntime` 和 `openvino` 版本已满足读取需求。

校验规则：

- 输入必须是 4D，batch 和空间维度必须是固定值；动态维度拒绝，要求用户导出固定 shape。
- 必须有至少一个输出；输出 shape 必须可解析。
- `yolo-generic` 支持常见 one-to-many 输出，例如 `(1, 84, 8400)` 或转置形式；类别数为通道数减 4。
- 明确拒绝 `(1, 300, 6)` 端到端输出头，因为现有 `post_process_yolo` 会把它误解析为 300 行检测。
- labelmap 类别数与可推断的模型类别数不一致时拒绝；无法推断类别数时要求用户显式确认，不静默通过。
- 扩展名白名单：`.onnx`、`.xml`、`.bin`、`.txt`；OpenVINO 必须同时存在同名 `.xml` 和 `.bin`。
- 单文件和总导入大小设置上限，避免磁盘和内存耗尽。

### 7. URL 导入需要 SSRF 防护

现有 `ModelDownloader.download_from_url` 会跟随重定向，不能直接用于不受信任的 URL。设计新增受限下载封装，或在下载器中增加可选的 URL 校验回调：

- 只允许 `https`；如果支持 `http`，必须拒绝私网、loopback、链路本地和保留地址。
- 解析主机名后校验所有解析结果，防止 DNS rebinding。
- 禁止重定向到不允许的地址；每一跳都重新校验。
- 连接和读取超时；流式写入并限制最大字节数。
- 下载完成后校验扩展名、文件签名/格式和 SHA-256；校验失败删除临时文件。
- 下载来源和摘要写入 `metadata.json`。

### 8. 前端导入与分配交互

Manage 视图使用现有 UI 组件（Dialog、Tabs、Table、Select、Card、Alert、Progress 等），不引入新的组件库。

导入向导步骤：

1. 选择来源：Upload 或 URL。
2. 选择格式：ONNX 或 OpenVINO IR；OpenVINO 同时要求 `.xml` 和 `.bin`。
3. 填写或自动识别元数据；提供 YOLO26n 预设按钮。
4. 选择 labelmap；默认提供 COCO-80，但允许上传自定义 labelmap。
5. 显示 AGPL-3.0 提示和“不分发权重”的说明。
6. 调用导入 API，展示校验结果；成功后刷新模型目录。

分配表：

- 顶部卡片编辑全局 `default`。
- 每行显示相机、当前 scene、可用模型下拉和“使用默认”选项。
- 支持多选后批量应用某个 scene。
- 保存前显示变更摘要和重启提示。
- 如果相机 scene 指向不存在的模型，显示阻断错误，不允许保存。

状态展示：

- 推理速度来自 `stats.detectors`；按检测器设备展示，无法精确归属到单个模型时标注为设备级数据。
- 加载/下载状态优先读取 dispatcher 的模型状态；不可用时显示 unknown。
- 不使用前端猜测的“已加载”状态。

### 9. 删除和回滚

删除只允许针对 `model_cache/imported/` 下的资产：

- 删除前检查 `models` 和 `cameras.*.detect.scene` 引用。
- 被引用时返回冲突错误，提示先分配回 `default` 或其他模型。
- Frigate+、系统自带模型和 `model_cache` 之外的路径一律拒绝。
- 删除目录和元数据；失败时保留原目录并返回错误。

回滚路径：

- 将相机 scene 改回 `default`，即恢复 MobileDet。
- 删除导入资产不影响现有 `models` 中未引用它的条目。
- Advanced 视图始终可以手工恢复 YAML 配置。

### 10. 认证、许可和文档

- 导入、校验、删除接口使用 `require_role(["admin"])`；读取接口要求已认证。
- 前端对非管理员隐藏或禁用导入/删除操作，但后端仍必须强制鉴权。
- 导入向导展示 YOLO26 的 AGPL-3.0 许可提示，说明权重由用户自行获取，Frigate 不分发。
- 更新 `docs/docs/configuration/object_detectors.md`，补充 YOLO26n 导出、COCO-80、输入配置、重启和限制。
- 新增 API 后运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`。

## Risks / Trade-offs

- **校验过于严格**：不同导出工具的输出 shape 可能不同，严格校验会拒绝可用模型。缓解：只对可确定的 `yolo-generic` 规则严格校验，其他模型保留 Advanced 手工配置；错误信息给出实际 shape。
- **labelmap 类别推断不完整**：不是所有模型都能从输出 shape 推断类别数。缓解：可推断时严格校验，不可推断时要求显式确认，并在 UI 标注风险。
- **URL 导入的 SSRF 风险**：仅靠 URL 字符串校验不够。缓解：解析后校验所有地址、逐跳校验重定向、限制大小和超时。
- **大文件导致资源耗尽**：上传和下载都可能消耗磁盘/内存。缓解：流式处理、单文件和总量上限、临时目录配额。
- **状态映射不精确**：`stats.detectors` 是设备级数据，多个模型共享设备时无法精确归属。缓解：显示设备级推理速度并标注，模型状态未知时显示 unknown。
- **UI 与高级表单重复**：两个视图都可能修改 `models`，存在并发覆盖风险。缓解：保存前重新读取配置，使用 `/config/set` 的 FileLock 和整体校验；冲突时提示刷新。
- **AGPL 合规**：YOLO26 权重和代码许可可能影响分发。缓解：不打包权重，明确提示用户自行获取并遵守许可。
- **GPU 可用性**：OpenVINO GPU 在部分环境不可用。模型管理页不承诺 GPU；设备选择仍由现有 HardwarePicker 和配置校验决定。

## Migration Plan

1. 保留现有 `models` 配置和默认 MobileDet，不做数据迁移。
2. 新页面读取现有配置；已有模型直接显示为 configured。
3. 导入资产保存在 `model_cache/imported/`，不写入仓库。
4. 用户可先只给一路相机分配 YOLO26n 做 A/B，其他相机继续使用 default。
5. 回滚只需把相机 scene 改回 `default`；不需要删除导入文件。
6. 如需完全移除功能，可恢复原 `SystemDetectionModelsPage` 注册并删除新路由；现有 YAML 仍然有效。

## Open Questions

- 模型状态是否能在首版精确按模型（而不是设备）展示，取决于 dispatcher 现有 `model_state` 的键设计；实现前需确认。
- 是否需要在首版支持 `.tflite` 导入，还是继续只通过 Advanced 配置使用现有 TFLite 模型。
- profiles/overrides 激活时，模型分配表是否要显示覆盖警告；建议首版只显示提示，不自动修改 profile。
- 是否把 COCO-80 labelmap 作为内置资源随 UI 提供，还是要求用户上传；首版建议提供内置只读副本，避免路径依赖。
