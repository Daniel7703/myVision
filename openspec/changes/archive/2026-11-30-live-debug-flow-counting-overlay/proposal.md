## Why

流量统计已经支持配置计数线、按方向持久化计数，并在独立的流量页面展示图表，但实时监控的调试界面只能查看边界框、区域、画面变动和行动轨迹。调整计数线位置或核对某个方向的计数时，用户必须在调试界面与流量页面之间来回切换，无法直接确认计数线是否落在预期位置、当前小时是否真的产生了对应的跨越。

## What Changes

- 在实时监控调试界面的选项面板中新增「流量统计」开关，按摄像头记忆开关状态，默认关闭。
- 开启后，调试画面叠加显示该摄像头所有启用的计数线、线名以及正向方向箭头，样式与配置界面的画线编辑器保持一致。
- 在调试画面下方显示当前小时各计数线、各方向的计数，数据按固定间隔刷新；没有计数线或流量统计未启用时显示明确的空状态。
- 为最新帧接口与 MJPEG 调试流增加 `flow` 查询参数，用于控制是否绘制计数线叠加；不改变现有调试参数的行为。
- 补充中英文界面文案，并保持计数、存储、事件、核查和现有调试功能不变。

## Capabilities

### New Capabilities

- `live-debug-flow-overlay`: 实时监控调试界面中的流量统计开关、计数线与方向叠加，以及当前小时分类计数的展示规则。

### Modified Capabilities

<!-- 无。现有 flow-counting 的配置、计数、持久化与查询行为不变。 -->

## Impact

- 前端：`web/src/views/settings/ObjectSettingsView.tsx`、调试界面选项与计数面板、`components/camera` 与 `views/settings` 中英文文案。
- 后端：`myVision/camera/state.py` 的调试帧绘制、`myVision/api/media.py` 的最新帧与 MJPEG 接口、`myVision/api/defs/query/media_query_parameters.py`。
- 接口：最新帧与 MJPEG 调试流新增可选 `flow` 参数，需要重新生成 `docs/static/frigate-api.yaml`。
- 数据：只读取现有 `FlowCount` 聚合结果，不新增表、不改变计数写入逻辑。
- 测试：调试帧绘制、查询参数、计数面板取数与空状态的前后端测试。
