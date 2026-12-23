# Proposal

## Why

项目内存在多套相互独立的框重叠判定与去重实现：`myVision/object_detection/ondemand.py` 使用自定义 `_box_iou` 和逐类贪心抑制，`myVision/util/object.py` 的 `reduce_boxes` 使用 O(n²) 聚类合并，`myVision/util/image.py` 的 `intersection_over_union` 又采用另一种像素面积约定。它们缺少统一的 IoU/IoS、类别无关模式、合并或加权融合语义，也缺少边界值和确定性排序的统一测试，后续在按需宿主检测、区域合并或模型后处理中容易出现不一致行为。

supervision 的 `box_iou_batch`、NMS/merge/fusion 语义和 `Detections.with_nms` 接口可以作为设计参考，但无需引入该依赖。

## What Changes

- 新增内部重叠后处理工具模块，提供向量化成对重叠矩阵、IoU 与 IoS（交集除以较小框面积）、硬 NMS、NMS-free 合并（union merging）和加权框融合（weighted box fusion）。
- 统一定义类别感知、类别无关、得分阈值、NaN/非法框处理、得分并列时的确定性排序以及空输入/退化框行为。
- 将按需宿主检测的分块去重和现有区域框合并迁移到共享实现，并保持迁移前的外部结果兼容；源框与检测器插件的 `cv2.dnn.NMSBoxes` 路径不替换。
- 明确区分半开像素框与包含端点的像素面积约定，通过显式参数或调用方声明避免边界接触框在迁移后发生静默变化。
- 增加完整单元测试，覆盖空输入、单框、同类与跨类重叠、IoU/IoS 差异、阈值边界、并列为空的确定性、退化框和像素约定兼容。
- 不修改配置字段、API、数据库、模型输出格式或前端行为，不修改核心检测器插件的批量后处理路径。

## Capabilities

### New Capabilities

- `detection-overlap`: 检测框重叠度量以及去重、合并和融合后处理的确定性语义。

### Modified Capabilities

无。

## Impact

- 新增内部工具模块 `myVision/util/overlap.py` 及其测试。
- 修改 `myVision/object_detection/ondemand.py` 的分块检测去重和使用 `myVision/util/object.py::reduce_boxes` 的调用方。
- 保持 `myVision/util/image.py::intersection_over_union` 的现有调用兼容，不改变核心检测器插件的 `cv2.dnn.NMSBoxes` 路径。
- 不改变主依赖、配置结构、数据库、公共 API 和前端。
