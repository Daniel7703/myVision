# Proposal

## Why

当前仓库只有面向分类器的数据集检查脚本（`testing-scripts/object_dataset.py`、`face_dataset.py`），缺少针对目标检测的统一离线评估工具：无法计算 mAP、混淆矩阵、按目标尺寸分桶的召回率，也无法生成预测与标注的并排核对图。这使人脸、车牌和通用检测模型在调参前后缺少可复现的量化对比，`face-plate-runtime-accuracy` 规范中的“同一段夜间片段前后对比”也只能依赖人工观察。

supervision 的 `MeanAveragePrecision`、`ConfusionMatrix`、`benchmark` 和数据集加载器提供了清晰的设计参考，但不应把其较重依赖引入 Frigate 主运行时。

## What Changes

- 新增离线检测评估工具，读取 YOLO 或 COCO 格式的检测标注数据集与标准化预测 JSON，计算并输出整体及按类别的 Precision、Recall、F1、混淆矩阵和 COCO 风格 mAP（@0.5、@0.75、@0.5:0.95）。
- 支持按真值框面积分桶（small、medium、large）统计召回与误检，便于诊断小脸、小车牌和远距离目标问题。
- 支持按配置的置信度阈值生成错误分类（TP、FP、FN、类别混淆）汇总，并可选用 OpenCV 输出预测与真值叠加的核对图片。
- 提供稳定的 JSON 机器可读报告和 Markdown 摘要，保证同一数据与预测输入得到确定性排序和结果。
- 严格校验标注、预测和类别映射，发现缺失图片、越界框、重复图片记录或未知类别时返回可定位的错误。
- 不引入 supervision、matplotlib 或 Pillow 作为运行时依赖；复用现有 numpy、OpenCV 和标准库。
- 新增仅管理员可用的 Settings 离线检测评估页面与 `POST /detection-evaluation/run` API，通过浏览器上传 YOLO/COCO 数据集压缩包与预测 JSON，在线查看指标、下载报告并预览核对图。
- 不修改检测运行时、事件处理、数据库、配置模型或主镜像依赖，也不在本变更中实现模型推理运行器；Web 与 API 入口复用同一离线评估核心。

## Capabilities

### New Capabilities

- `detection-evaluation`: 离线检测评估的数据集与预测输入、评估指标、报告、错误分析以及管理界面与 API 入口能力。

### Modified Capabilities

无。

## Impact

- 评估核心位于 `myVision/detection_evaluation/`，保留命令行入口 `testing-scripts/detection_eval.py`，并补充对应单元测试与使用文档。
- 新增仅管理员可用的 `myVision/api/detection_evaluation.py`（在 `myVision/api/fastapi_app.py` 注册），以及 Settings 离线检测评估页面、前端 API 客户端、类型定义、菜单入口与中英文文案。
- 同步更新 `docs/static/frigate-api.yaml`、评估文档与前后端测试。
- 复用现有 Python 依赖，不修改 `docker/main/requirements.txt`。
- 不修改数据库结构、配置模型或检测运行时处理链；Web 与 API 入口复用同一离线评估核心。
- 为后续接入检测模型/LPR/人脸模型录制片段回归评估提供基础。
