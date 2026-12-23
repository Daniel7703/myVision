# Tasks

## 1. 共享标签布局实现

- [x] 1.1 在 `myVision/util/image.py` 新增 `LabelLayout` 与文本折行、候选位置评分辅助逻辑，并为 `draw_box_with_label` 增加 `label_layout`、`max_label_width` 可选参数，未启用时保持原单行路径与默认参数完全不变，验证现有 `myVision/test/test_debug_drawing.py` 通过且新增默认兼容测试通过
- [x] 1.2 在启用 `LabelLayout` 时实现候选位置避让、重叠最小回退、画面边界硬约束、长标签折行及背景多行对齐，继续使用现有字体、颜色、描边与抗锯齿参数，验证新增布局单元测试通过

## 2. 实时调试接入与验证

- [x] 2.1 在 `myVision/camera/state.py` 的实时调试绘制路径按确定性空间顺序排序目标、每帧创建共享 `LabelLayout` 并传给目标与属性标签绘制，非调试路径和其他调用方不启用布局，验证调试绘制与相机状态相关测试通过
- [x] 2.2 补充 `myVision/test/test_debug_drawing.py` 或独立测试覆盖属性标签共享布局、重复运行确定性、边界和默认非调试输出不变，并运行相关测试及 `ruff check`、`ruff format --check` 通过

## Workflow follow-up

- 在评审和验证通过后归档该 change。
- 验证归档后规格同步结果。
