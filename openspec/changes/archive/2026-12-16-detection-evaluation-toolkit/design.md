# Design

## Context

项目现有 `testing-scripts/object_dataset.py` 和 `face_dataset.py` 面向分类器或数据集质量检查，没有统一的检测评估入口。`face-plate-runtime-accuracy` 规范要求在相同片段上进行调参前后对比，但当前只能人工查看结果。检测运行时使用 numpy 和 OpenCV，主镜像不包含 matplotlib、Pillow 或 supervision。

后续在设置页和 HTTP API 中增加仅管理员可用的离线评估入口，复用同一评估核心，仍不运行模型推理。

## Goals / Non-Goals

### Goals

- 提供可离线运行的检测评估 CLI，支持 YOLO 与 COCO 检测标注和标准化预测 JSON。
- 输出可复现的 Precision/Recall/F1、混淆矩阵、mAP 与尺寸分桶结果。
- 输出 JSON 机器可读报告、Markdown 摘要以及可选 OpenCV 核对图。
- 对坏输入快速失败并给出可定位的错误。
- 提供仅管理员可用的 Web 管理界面和 multipart API 进行离线评估、结果展示与下载。

### Non-Goals

- 不实现模型推理运行器，不负责调用 ONNX、OpenVINO 或 Frigate 检测进程。
- 不修改检测运行时处理链、事件数据库、配置模型、WebSocket 或现有实时视频界面；仅新增独立离线评估 API 与设置页。
- 不引入 supervision、matplotlib、Pillow 或新的第三方依赖。
- 不实现平台级排行榜、阈值自动搜索或训练流程。

## Decisions

### D1: 独立离线包与 CLI

评估核心位于 `myVision/detection_evaluation/`，按职责拆分为数据模型、数据集加载、预测加载、匹配与指标、报告、核对图和 CLI 模块，随主镜像一起分发。`testing-scripts/detection_eval.py` 仍是命令行入口，启动时把仓库根目录加入 `sys.path`，参数采用显式命令行选项。测试放在 `testing-scripts/tests/`。后端 API 与前端页面直接复用同一评估核心，不复制算法。

### D2: 统一内部数据模型

所有格式转换为以图片路径为标识的内部模型：图片记录包含规范化相对路径、宽高；真值框包含类别名和像素 xyxy；预测框额外包含有限分数 `[0, 1]`。类别名来自数据集声明的类别表，整体按类别名排序以消除文件系统遍历顺序影响。

YOLO 输入要求图片目录、标签目录和类别名称文件；归一化中心点及宽高按图像宽高换算为像素 xyxy，超出归一化范围的记录直接报错。COCO 输入解析 `images`、`annotations`、`categories`，拒绝重复图片标识、缺失图片、未知 `category_id` 和越界框。

预测 JSON 使用以数据集相对路径匹配图片的列表结构，每个图片项包含预测列表，每个预测包含 `label`、`score` 和 `box` 四个数字。未知图片、重复图片项、未知类别、非有限数值、`x2 <= x1`、`y2 <= y1`、越界框和非法分数都使评估失败。缺失预测的图片按零预测处理。

### D3: 匹配与指标语义

评估在配置的置信度阈值下先过滤预测，再按 `(-score, box, 原始索引)` 排序进行贪心匹配。匹配优先在同类别未匹配真值中选择 IoU 最高者，其次才在同 IoU 阈值内的跨类别未匹配真值中选择，保证同类别匹配优先且每个真值最多使用一次。

- Precision、Recall、F1 将跨类别匹配同时计为对应预测的假阳性和对应真值的假阴性。
- 混淆矩阵以真值类别加背景为行、预测类别加背景为列。跨类别匹配记入对应行列交叉格；假阴性记入真值类别行与背景列；假阳性记入背景行与预测类别列。
- COCO 风格 mAP 使用同类别匹配，IoU 阈值覆盖 0.5 到 0.95（步长 0.05），每张图片按 COCO 约定最多取前 100 个预测，AP 使用 101 点召回插值。输出 AP@0.5、AP@0.75 和 AP@0.5:0.95；每类 AP 在无真值时为 0.0，mAP 只对声明类别中存在真值的类别求平均，无真值时 mAP 为 0.0。
- 所有零分母指标返回 0.0，报告不得输出 NaN 或 Infinity 字面量。
- 尺寸分桶使用真值框面积连续像素面积：小于 32×32 为 `small`，大于等于 32×32 且小于 96×96 为 `medium`，大于等于 96×96 为 `large`。分桶召回按同类别匹配统计，假阳性按预测框面积归入同一分桶。

### D4: 报告与核对图

JSON 报告包含 schema 版本、参数、类别顺序、整体指标、按类指标、混淆矩阵行列定义、mAP、面积分桶和匹配计数，所有浮点数使用固定格式化策略避免平台差异。Markdown 摘要复用同一评估结果生成表格。

核对图按需生成到输出目录的独立子目录，保留输入图片的相对目录结构并只写新文件。使用 OpenCV 绘制真值、预测和匹配标签，按真阳性、假阳性、假阴性和类别混淆使用不同颜色；不覆盖源数据集。

### D5: 校验与错误处理

加载阶段累计收集错误，错误包含来源文件与行号、图片路径或数组索引。存在任意错误时打印全部可读错误并以非零状态退出，不写部分报告。预测文件不存在、类别表为空、输出目录不可写同样直接失败。

API 入口返回与 CLI `report.json` 等价的 report 对象、`render_markdown` 字符串以及可选 `overlays` 列表，列表项包含 `path`、`content_type` 和 `data_base64`。CLI 仍把报告和核对图写入指定输出目录。

API 将 `EvaluationInputError` 和请求错误转换为 400 响应 `{success: false, message, issues}`，不写部分报告。

### D6: 管理界面与 API 评估入口

后端新增仅管理员可调用的 `POST /detection-evaluation/run`，接收 multipart 字段 `format`、`images_zip`、`labels_zip`、`classes_file`、`annotations_file`、`predictions`、`confidence_threshold`、`iou_threshold` 和 `generate_overlays`，在临时目录中安全解压并复用 `myVision/detection_evaluation/` 的加载、匹配、指标和报告逻辑。上传与解压限制为 ZIP 256 MiB、JSON 16 MiB、classes 2 MiB、解压总量 1 GiB、最多 10000 个文件，拒绝加密条目、符号链接、绝对路径、盘符和 `..` 路径，请求完成后清理临时目录且不修改输入。

前端在 Settings 的系统分组新增管理员页面 `systemDetectionEvaluation`，提供格式选择、文件上传、阈值、核对图开关、运行状态、错误列表、结果表格、`report.json` 和 `report.md` 下载以及核对图预览，并同步 en/zh 文案、OpenAPI 和文档。该入口不修改检测运行时、配置或数据库。

## Risks / Trade-offs

- 自实现 COCO 风格 AP 可能与 pycocotools 在小样本或边界框约定上存在细节差异；通过已知 IoU/置信度样例的单元测试固定本项目语义，并在文档说明是项目内部评估口径。
- 混淆矩阵与 mAP 在跨类匹配处理上不同，必须分别测试，避免把跨类匹配误计为真阳性。
- 核对图在密集场景可能拥挤，仅作为辅助排查，不参与指标计算。

- 同步请求的耗时和内存随上传数据集规模增长，大文件评估会占用请求线程资源。
- 以 base64 内嵌核对图会增大 JSON 响应体，图片较多时响应体积明显增加。
- 上传解压必须持续防御路径穿越、符号链接、加密条目和压缩炸弹，安全限制变更需要同步测试。
- 评估入口仅向管理员开放，仍需依赖现有鉴权中间件防止未授权调用。

## Migration Plan

- 评估核心从 `testing-scripts/detection_evaluation/` 迁移到 `myVision/detection_evaluation/`，以随主镜像分发并供 API、CLI 和测试共享。
- 保留 `testing-scripts/detection_eval.py` 命令行入口，并保留原有评估测试路径与命令。
- 新增管理员 API、设置页面、翻译、OpenAPI 与文档，不涉及数据库或配置迁移。
- 回滚时移除新增 API、前端页面与文档改动；CLI 可以保留在原入口，或随评估核心一起移除。
