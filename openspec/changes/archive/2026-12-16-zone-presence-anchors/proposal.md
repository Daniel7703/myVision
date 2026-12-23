# Proposal

## Why

当前区域成员判定固定使用目标框底边中点与多边形做点在多边形内测试。对于远处小目标、目标下半部分被遮挡、只露出上半身或尾部进入画面的场景，底边中点可能落在区域外，导致本应在区域内的目标无法触发区域事件、停留计时或调试占用显示；用户也无法为不同区域选择更合适的锚点。supervision 的 `PolygonZone` 支持可配置触发锚点以及“任一/全部锚点”判定，这一思路适合补足当前区域语义。

## What Changes

- 为区域配置新增 `anchors` 列表和 `require_all_anchors` 开关：锚点可从 `bottom_center`、`center`、`top_center`、`bottom_left`、`bottom_right`、`top_left`、`top_right` 中选择，默认仍为单个 `bottom_center`。
- 当 `require_all_anchors` 为 `false` 时，任一所选锚点位于区域多边形内即视为区域内；为 `true` 时，所有所选锚点都必须位于区域内。
- 默认配置保持与现状完全一致：未配置新字段或配置为空时使用 `bottom_center` 且使用“任一锚点”语义。
- 区域成员判定结果继续驱动现有 `current_zones`、`entered_zones`、loitering、speed zone、区域过滤、事件/审查区域字段和调试占用显示，不新增独立计数字段。
- 配置界面与配置生成翻译、文档同步展示并校验新字段；非法锚点名称、空锚点列表、重复锚点和错误类型在配置加载阶段拒绝。
- 不引入监督组件的运行期依赖，不改变区域多边形坐标语义、过滤条件、惯性帧数、`loitering_time` 计算方式或 PTZ/相机运动补偿。

## Capabilities

### New Capabilities

- `zone-presence`: 区域成员判定使用的目标锚点选择、任一/全部锚点语义及默认兼容行为。

### Modified Capabilities

无。

## Impact

- 配置模型：`myVision/config/camera/zone.py`，配置校验测试。
- 跟踪对象：`myVision/track/tracked_object.py` 的锚点坐标计算与区域成员判定。
- 前端配置表单：区域字段组件、`web/src/types/frigateConfig.ts`、中英文设置文案及生成的配置翻译。
- 文档：`docs/docs/configuration/zones.md`。
- 不修改数据库结构、公开 API 路径、事件 JSON 顶层字段或 WebSocket 主题。
