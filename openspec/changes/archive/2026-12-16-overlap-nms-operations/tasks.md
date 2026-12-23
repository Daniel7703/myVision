# Tasks

## 1. 共享重叠工具

- [x] 1.1 新增 `myVision/util/overlap.py`，实现 `OverlapMetric` 与 `box_overlap_matrix` 的 IoU/IoS、半开与包含端点像素面积约定、空输入和非法框零重叠处理，验证 `myVision/test/test_overlap.py` 的矩阵测试通过
- [x] 1.2 实现确定性 `box_nms`，覆盖类别感知/无关、得分阈值、并列排序、严格大于阈值抑制与非法框过滤，验证 `myVision/test/test_overlap.py` 的 NMS 测试通过
- [x] 1.3 实现 `box_merge` 与 `box_weighted_fusion` 的 NMS-free 簇分配、联合外框、得分加权坐标和最高得分规则，验证 `myVision/test/test_overlap.py` 的合并与融合测试通过

## 2. 现有调用方迁移

- [x] 2.1 将 `myVision/object_detection/ondemand.py` 的分块去重迁移到共享重叠/NMS 逻辑并移除本地 `_box_iou`，保持阈值、坐标映射、标签顺序和返回结构兼容，验证 `myVision/test/test_ondemand.py` 与新增迁移回归用例通过
- [x] 2.2 将 `myVision/util/object.py::reduce_boxes` 迁移到共享合并逻辑并显式使用包含端点像素面积约定，保持函数签名、联合外框与阈值语义兼容，验证对应对象/工具测试通过
- [x] 2.3 确认 `myVision/util/image.py::intersection_over_union` 与核心检测器插件 `cv2.dnn.NMSBoxes` 路径未改变外部行为，运行相关测试及 `ruff check`、`ruff format --check` 通过

## Workflow follow-up

- 在评审和验证通过后归档该 change。
- 验证归档后规格同步结果。
