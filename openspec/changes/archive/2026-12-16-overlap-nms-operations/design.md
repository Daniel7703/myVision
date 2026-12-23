# Design

## Context

当前代码存在三套重叠相关实现：

- `myVision/object_detection/ondemand.py` 的 `_box_iou` 使用半开 xyxy 框，并在 `collect_host_detections` 中按标签分组、按置信度及框排序后做贪心抑制，抑制条件为 `IoU > iou_threshold`。
- `myVision/util/object.py` 的 `reduce_boxes` 直接遍历簇列表，调用 `intersection_over_union` 与当前簇联合框比较，内部调用 `myVision/util/image.py` 的包含端点像素面积约定（宽高各加 1）。
- 其他调用方直接使用 `intersection_over_union`，无法选择 IoS，也没有统一的类别无关、合并或加权融合语义。

## Goals / Non-Goals

### Goals

- 提供可复用的向量化框重叠矩阵和确定性后处理策略。
- 覆盖空输入、退化框、非有限值、阈值边界和并列得分等边界。
- 迁移按需宿主检测去重与 `reduce_boxes`，保持调用方行为兼容。

### Non-Goals

- 不替换核心检测器插件使用的 `cv2.dnn.NMSBoxes` 批量路径。
- 不改变检测器模型输出格式、配置、API、数据库或前端。
- 不实现基于学习或外观特征的长距离框融合。
- 不引入 supervision 或 scipy 等新依赖。

## Decisions

### D1: 模块与接口

新增 `myVision/util/overlap.py`，提供：

- `OverlapMetric` 枚举 `IOU`、`IOS`。
- `box_overlap_matrix(first, second, metric=IOU, inclusive_pixels=False)`，返回二维 numpy 浮点矩阵。
- `box_nms(boxes, scores, labels=None, iou_threshold=0.5, metric=IOU, class_agnostic=False, min_score=None, inclusive_pixels=False)`，返回原输入索引列表。
- `box_merge(boxes, scores, labels=None, iou_threshold=0.5, metric=IOU, class_agnostic=False, min_score=None, inclusive_pixels=False)`，执行 NMS-free 联合框合并。
- `box_weighted_fusion(...)`，使用相同参数执行加权框融合。

坐标使用 xyxy 数组，标签使用可比较的类别标识。返回结果按确定性顺序输出，不依赖字典或集合遍历顺序。

### D2: 面积与边界约定

默认采用半开像素框，宽度为 `max(0, x2 - x1)`、高度为 `max(0, y2 - y1)`，边或角接触时交集为 0。`inclusive_pixels=True` 时宽高计算为 `max(0, x2 - x1 + 1)` 和 `max(0, y2 - y1 + 1)`，交集宽高也各加 1，用于兼容 `intersection_over_union` 和 `reduce_boxes` 的既有像素面积语义。

IoS 定义为交集面积除以两个框中较小的面积。任一框宽高为 0 时面积为 0，重叠结果返回 0.0；坐标不是有限值、坐标顺序颠倒时，低层矩阵返回 0 行重叠，后处理函数显式拒绝或过滤，不产生非有限结果。`box_nms` 的抑制条件是重叠严格大于阈值，与现有按需检测逻辑一致；`min_score` 保留大于等于阈值的分数。

### D3: 排序与确定性

后处理首先按得分降序排序，其次按坐标元组升序和原始索引升序排序。类别感知模式下仅在相同 `labels` 值之间比较，类别无关模式下忽略标签。类别缺失时默认视为所有框同属一个类别，除非调用方要求类别无关。并列得分由于坐标和原始索引参与排序而稳定，重复执行结果一致。

### D4: NMS、合并与加权融合

- 硬 NMS 按排序顺序遍历，保留与已保留框重叠不超过阈值的框。
- NMS-free 合并将框分配到同类别（或类别无关时全局）已存在簇：若与簇当前联合框的重叠严格大于阈值则并入并扩展联合框，否则新建簇。最终输出簇联合框，得分为簇内最高得分。该规则与 `reduce_boxes` 的顺序扩展语义一致。
- 加权框融合采用相同簇分配规则，簇输出坐标为按框得分加权的平均坐标，得分为簇内最高得分，类别为簇种子标签。所有组均不修改原始输入数组。

### D5: 调用方迁移

- `ondemand.py` 删除本地 `_box_iou`，在 `collect_host_detections` 中按标签分组使用共享矩阵或 NMS 逻辑，保留原有标签分组顺序、最终 `(-confidence, label, box)` 排序、坐标映射和返回对象索引结构。默认半开像素面积与阈值 0.5 不变。
- `reduce_boxes` 保留函数签名和返回元组列表格式，内部改为调用共享合并逻辑并显式传 `inclusive_pixels=True`，保持与 `intersection_over_union` 相同的包含端点语义和 `>` 阈值判断。
- `intersection_over_union` 保留原有公共行为，避免影响其他调用方；是否委托共享实现不改变其外部结果。
- 检测器插件中的 `cv2.dnn.NMSBoxes` 继续保留。

## Risks / Trade-offs

- 包含端点与半开框在相邻框上会产生不同的 IoU，必须通过显式参数和迁移测试防止静默改变按需检测或区域合并结果。
- 加权融合结果的坐标可能不是整数，调用方若需要整型框应自行取整；本工具不擅自修改坐标类型。
- 共享工具新增后可能出现后续调用方不声明像素约定导致误用，文档和函数参数命名需突出 `inclusive_pixels` 含义。
- 向量化矩阵在小规模输入上可能比循环多分配内存，但按需检测和区域合并的框数量有限，且大规模输入性能更稳定。

## Migration Plan

1. 先新增共享模块及单元测试，不修改现有调用方。
2. 迁移 `ondemand.py` 并补充与旧贪心结果对比的回归测试。
3. 迁移 `reduce_boxes` 并验证包含端点面积与现有行为一致。
4. 运行 `myVision/test/test_ondemand.py`、`myVision/test/test_util.py` 或对应对象工具测试以及 Ruff 检查。
5. 无数据库或配置迁移；回滚可恢复原调用实现而不影响外部接口。
