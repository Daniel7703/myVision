# detection-evaluation Specification

## Purpose

规定离线检测评估工具的数据输入、指标计算、报告输出和错误校验，为模型、阈值和增强流程提供可复现的量化对比。

## Requirements

### Requirement: 评估数据集与预测输入

系统 SHALL 支持读取 YOLO 和 COCO 格式的目标检测真值数据集，以及标准化的预测 JSON，并在评估前完成类别、图片和框坐标的一致性校验。

#### Scenario: 读取 YOLO 数据集

- **WHEN** 用户提供包含图片目录、标签目录和类别名称文件的 YOLO 格式数据集
- **THEN** 系统 MUST 读取每张图片的类别和归一化框并换算为像素坐标
- **AND** 系统 MUST 保留图片标识与图像尺寸供评估报告使用

#### Scenario: 读取 COCO 数据集

- **WHEN** 用户提供包含 images、annotations 和 categories 的 COCO JSON 及图片目录
- **THEN** 系统 MUST 解析类别名称、图像尺寸和真值框
- **AND** 系统 MUST 将标注按图片标识和类别映射到统一内部表示

#### Scenario: 读取预测 JSON

- **WHEN** 用户提供包含图像标识、预测类别、置信度和 xyxy 像素框的预测 JSON
- **THEN** 系统 MUST 将其与真值图片逐一匹配
- **AND** 系统 MUST 按置信度降序参与指标计算

#### Scenario: 输入校验失败

- **WHEN** 数据集中出现缺失图片、越界框、重复图片记录、未知类别或格式错误的预测记录
- **THEN** 系统 MUST 终止评估并返回包含来源文件和记录位置的可读错误
- **AND** 系统 MUST NOT 静默丢弃错误记录后继续生成报告

### Requirement: 检测指标计算

系统 SHALL 计算并输出指定置信度阈值下的整体与按类别 Precision、Recall、F1，以及 IoU 阈值 0.5、0.75 和 0.5 至 0.95 步长 0.05 的 COCO 风格 mAP。

#### Scenario: 置信度阈值指标

- **WHEN** 用户指定置信度阈值并完成预测匹配
- **THEN** 系统 MUST 输出每个类别的真阳性、假阳性、假阴性、Precision、Recall 和 F1
- **AND** 系统 MUST 输出整体微平均和宏平均指标

#### Scenario: mAP 计算

- **WHEN** 评估包含一个或多个类别的预测和真值
- **THEN** 系统 MUST 输出每个类别的 AP@0.5、AP@0.75 和 AP@0.5:0.95
- **AND** 系统 MUST 输出对应的 mAP 汇总值
- **AND** 没有任何真值或预测的类别 MUST 按确定性规则报告，不得产生 NaN 文本

#### Scenario: 同类别匹配优先

- **WHEN** 一个预测框同时与多个真值框达到 IoU 阈值且存在同类别真值
- **THEN** 匹配 MUST 优先选择同类别且 IoU 最高的真值框
- **AND** 每个真值框 MUST 最多匹配一次

#### Scenario: 无预测或无真值

- **WHEN** 数据集中没有任何预测或没有任何真值框
- **THEN** 系统 MUST 输出完整但为零值的指标结构和明确的计数汇总
- **AND** 系统 MUST 正常退出而不是崩溃

### Requirement: 混淆矩阵与尺寸分桶

系统 SHALL 输出按类别统计的混淆矩阵，并按真值框面积统计 small、medium、large 分桶的召回率与误检数量。

#### Scenario: 类别混淆

- **WHEN** 预测框与真值框达到 IoU 阈值但类别不同
- **THEN** 该匹配 MUST 计入对应类别对的混淆矩阵
- **AND** 该真值 MUST 不计为同类别真阳性

#### Scenario: 未匹配目标

- **WHEN** 真值框未匹配任何预测框或预测框未匹配任何真值框且未形成跨类匹配
- **THEN** 系统 MUST 分别计入假阴性和假阳性
- **AND** 系统 MUST 在混淆矩阵中保留背景行或背景列以表达这两类错误

#### Scenario: 面积分桶

- **WHEN** 真值框参与评估
- **THEN** 系统 MUST 按 COCO 默认面积阈值（32×32 以下为 small、32×32 至 96×96 为 medium、96×96 及以上为 large）归类
- **AND** 系统 MUST 按分桶输出匹配成功数、真值总数和召回率

### Requirement: 离线报告与核对图

系统 SHALL 生成机器可读 JSON 报告、Markdown 摘要，并可按用户要求输出预测与真值叠加的核对图片，且不得修改输入数据集。

#### Scenario: 生成报告文件

- **WHEN** 用户指定输出目录完成评估
- **THEN** 系统 MUST 写入包含配置阈值、类别映射、指标、混淆矩阵、面积分桶和计数的 JSON 报告
- **AND** 系统 MUST 写入包含关键指标表和失败统计的 Markdown 摘要

#### Scenario: 输出核对图

- **WHEN** 用户启用核对图选项
- **THEN** 系统 MUST 为指定图片生成包含真值框、预测框和匹配结果标签的图片
- **AND** 核对图 MUST 区分真阳性、假阳性、假阴性和类别混淆
- **AND** 系统 MUST NOT 修改原始图片或标注文件

#### Scenario: 确定性输出

- **WHEN** 同一数据集和预测输入以相同参数重复评估
- **THEN** JSON 报告中的类别顺序、指标、混淆矩阵和统计结果 MUST 保持一致
- **AND** 输出不得依赖文件系统遍历顺序

#### Scenario: 不引入运行时依赖

- **WHEN** 用户在现有 Frigate Python 环境中运行评估工具
- **THEN** 工具 MUST 只依赖现有标准库、numpy 和 OpenCV 等已安装依赖
- **AND** 工具 MUST NOT 要求安装 supervision、matplotlib 或 Pillow

### Requirement: Web 管理界面入口
系统 SHALL 在设置页提供仅管理员可用的离线检测评估入口，支持通过表单提交 YOLO 或 COCO 数据集、预测 JSON、阈值和可选核对图，并展示评估结果与错误。

#### Scenario: 管理员打开离线检测评估页面
- **WHEN** 管理员在设置中打开离线检测评估页面
- **THEN** 页面 MUST 展示数据集格式选择、对应格式的数据文件与预测文件上传项、置信度阈值、IoU 阈值、生成叠加核对图开关和开始评估按钮
- **AND** 页面 MUST 根据 YOLO 或 COCO 格式切换必需文件项

#### Scenario: 缺少必填文件时阻止提交
- **WHEN** 管理员没有选择所选格式必需的数据文件或预测文件
- **THEN** 页面 MUST 禁用提交或提示缺失文件
- **AND** 页面 MUST NOT 发送不完整的评估请求

#### Scenario: 展示评估结果与下载
- **WHEN** 评估 API 返回成功报告
- **THEN** 页面 MUST 展示整体精确率、召回率、F1、mAP、按类别指标、尺寸分桶和混淆矩阵
- **AND** 页面 MUST 提供 report.json 与 report.md 下载
- **AND** 当响应包含核对图时页面 MUST 展示叠加图预览

#### Scenario: 展示评估错误
- **WHEN** 评估 API 返回校验错误或处理错误
- **THEN** 页面 MUST 展示可读的错误消息与问题列表
- **AND** 页面 MUST NOT 因错误响应崩溃

#### Scenario: 非管理员无法使用入口
- **WHEN** 非管理员用户访问设置页
- **THEN** 离线检测评估菜单项和页面 MUST 不对其开放

### Requirement: 评估 API 与安全上传
系统 SHALL 提供仅管理员可调用的 `POST /detection-evaluation/run` multipart API，在受限临时目录中处理上传数据，复用同一离线评估核心并返回确定性报告、Markdown 和可选核对图。

#### Scenario: API 执行 YOLO 评估
- **WHEN** 管理员向 `/detection-evaluation/run` 提交 `format=yolo` 以及 `images_zip`、`labels_zip`、`classes_file`、`predictions`、`confidence_threshold`、`iou_threshold` 和 `generate_overlays` 字段
- **THEN** API MUST 使用与 CLI 相同的 YOLO 数据集、预测加载、匹配和报告逻辑
- **AND** API MUST 返回成功响应，包含 `success`、`report`、`markdown` 和 `overlays` 字段

#### Scenario: 使用默认评估阈值
- **WHEN** 请求未提供 `confidence_threshold` 或 `iou_threshold`
- **THEN** API MUST 使用 0.5 作为默认阈值

#### Scenario: API 执行 COCO 评估并生成核对图
- **WHEN** 管理员提交 `format=coco`、`images_zip`、`annotations_file`、`predictions` 并将 `generate_overlays` 设为 true
- **THEN** API MUST 使用 COCO 加载器与同一评估核心
- **AND** 响应中的每个核对图条目 MUST 包含相对路径 `path`、`content_type` 和 `data_base64`
- **AND** 请求结束后 MUST 清理临时目录且不改动上传输入

#### Scenario: 缺失参数或无效输入返回问题列表
- **WHEN** 请求缺少必填文件、格式或阈值非法、压缩包损坏，或数据集与预测校验失败
- **THEN** API MUST 返回 HTTP 400 与 `success=false`
- **AND** 响应 MUST 包含可读的 `message` 与 `issues` 列表
- **AND** API MUST NOT 写入部分报告

#### Scenario: 拒绝不安全上传与超限输入
- **WHEN** 上传压缩包包含绝对路径、路径穿越、盘符前缀、符号链接或加密条目，或超过单个压缩包 256 MiB、JSON 16 MiB、类别文件 2 MiB、解压总量 1 GiB 或 10000 个文件限制
- **THEN** API MUST 拒绝该请求并返回包含问题列表的 HTTP 400 响应
- **AND** API MUST NOT 在临时目录之外写入或解压文件

#### Scenario: 非管理员调用评估 API
- **WHEN** 未认证用户或非管理员角色调用 `/detection-evaluation/run`
- **THEN** 鉴权层 MUST 拒绝该请求
