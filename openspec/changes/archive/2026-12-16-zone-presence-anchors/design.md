# Design

## Context

区域配置位于 `myVision/config/camera/zone.py` 的 `ZoneConfig`，当前没有锚点字段。`myVision/track/tracked_object.py` 在每次更新时计算目标框底边中点 `(centroid[0], box[3])`，并对每个启用且对象标签匹配的区域调用 `cv2.pointPolygonTest(zone.contour, bottom_center, False) >= 0` 判断成员身份。判定结果驱动 `zone_score`、`current_zones`、`entered_zones`、loitering、speed zone、区域过滤和调试区域占用显示。

前端区域编辑界面位于 `web/src/components/settings/ZoneEditPane.tsx`，区域表单位于 `web/src/types/canvas.ts`，配置类型位于 `web/src/types/frigateConfig.ts`。配置翻译脚本根据 Pydantic 字段生成英文配置文案，中文配置文案需要同步维护。

## Goals / Non-Goals

### Goals

- 允许区域选择多个目标锚点并选择任一或全部锚点满足即视为在区域内。
- 保持未配置新字段时的行为与当前底边中点判定完全一致。
- 让配置校验、前端编辑、翻译和文档同步可用。

### Non-Goals

- 不新增独立区域计数、区域停留时长字段或事件顶层字段。
- 不实现遮挡保留、最大缺失时间、跨 ID 跟踪或相机运动补偿。
- 不修改区域多边形坐标归一化、区域轮廓栅格化、inertia、loitering_time 或速度估算公式。
- 不增加新的 Python 或前端依赖。

## Decisions

### D1: 配置模型

`ZoneConfig` 新增：

- `anchors: list[Literal[...]]`，允许值为 `bottom_center`、`center`、`top_center`、`bottom_left`、`bottom_right`、`top_left`、`top_right`，默认 `["bottom_center"]`。
- `require_all_anchors: bool = False`。

Pydantic 校验拒绝空列表、重复锚点、未知锚点名、非列表结构和非字符串元素。旧配置未提供字段时使用默认值，序列化和配置重载保持稳定。字段添加简明英文 title 和 description 供配置翻译脚本生成标签。

### D2: 锚点坐标

从检测框 `[x1, y1, x2, y2]` 计算：

- `bottom_center = ((x1 + x2) / 2, y2)`，与现有 `centroid[0], box[3]` 等价。
- `center = ((x1 + x2) / 2, (y1 + y2) / 2)`。
- `top_center = ((x1 + x2) / 2, y1)`。
- `bottom_left = (x1, y2)`，`bottom_right = (x2, y2)`。
- `top_left = (x1, y1)`，`top_right = (x2, y1)`。

锚点坐标与坐标比较使用浮点值，不额外取整，避免改变现有边界点判定。

### D3: 区域成员判定

对每个区域先取得所选锚点坐标列表，逐个使用 `cv2.pointPolygonTest(contour, point, False) >= 0` 得到是否位于多边形内或边界上：

- `require_all_anchors` 为假时取任一结果为真即可。
- `require_all_anchors` 为真时要求全部结果为真。

只计算一次判定结果并传给原有区域流程，不改变 `zone_score` 累加、惯性阈值、进入区域记录、离开时递减和 loitering 判断逻辑。默认锚点列表中只有一个底边中点，因此默认结果与原逻辑一致。

### D4: 前端与翻译

`ZoneEditPane.tsx` 的区域表单和 zod 校验新增 `anchors` 默认值与 `require_all_anchors` 默认值；表单渲染锚点多选控件以及“需要全部锚点”开关，非法空选择在前端提示并由后端再次校验。`canvas.ts` 的 `Polygon` 与 `ZoneFormValuesType`、`frigateConfig.ts` 的 zone 类型新增字段。`views/settings` 的中英文文案新增锚点标题、说明、选项标签和错误提示。运行 `python3 generate_config_translations.py` 生成英文配置翻译，并手工同步中文配置翻译中的 zone 字段说明。

### D5: 文档与测试

`docs/docs/configuration/zones.md` 增加锚点枚举、默认行为、任一/全部语义、配置示例和对现有区域功能影响的说明。后端测试覆盖默认值、每个锚点坐标、任一/全部判定、边界包含、非法配置和 `TrackedObject` 区域状态兼容；前端执行 TypeScript 类型检查和 lint。

## Risks / Trade-offs

- 多锚点或全部锚点条件会让区域进入更保守或更宽松，用户需要明确理解语义；默认值保持旧行为，文档和界面说明需清楚。
- 多个锚点逐点调用 `pointPolygonTest` 增加少量 CPU 开销，区域和目标数量有限，且不影响主检测路径的整体复杂度。
- 现有前端没有区域字段的单元测试基础设施，主要通过类型检查、lint 和手工表单检查验证；后端配置与判定逻辑由单元测试覆盖。

## Migration Plan

- 配置模型向后兼容，旧配置无需修改；配置写回时如包含新字段则按新 schema 持久化。
- 后端首先落地配置字段与校验，再修改 `TrackedObject` 并补测试，随后更新前端、生成翻译和文档。
- 无数据库迁移；回滚代码后旧配置仍可读取，新字段会被旧模型拒绝，因此回滚前应移除新字段。
