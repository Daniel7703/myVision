# Design

## Context

Frigate 0.19 的检测链路是：检测器输出框 → tracker 维护 `TrackedObject` → `myVision/track/object_processing.py` 在摄像头进程内逐帧更新目标状态 → 通过队列把事件变化送到主进程，写入 `Event`、`Timeline` 等表。

现有可用于统计的数据都有口径问题：

- `Event` 表按 tracked object 记录，一个目标一条事件，适合“发生了多少次事件”，不适合“通过了多少人/车”。
- `Timeline` 只在状态变化时写行（`visible`、`entered_zone`、`stationary`、`attribute`、`gone`），每行带当时的相对坐标框。它不是连续轨迹，若计数线与区域边界不重合，跨越瞬间可能没有对应行。
- MQTT 的 `frigate/<camera>/<object>` 与 `frigate/<zone>/<object>` 只表示当前/活跃数量，不累计也不分方向。
- 区域 `distances` 与 `velocity_angle` 只提供测速和瞬时方向角，没有累计流量。
- `Recordings.objects` 是每段录像内的对象数，粒度粗且与通过次数无关。

因此计数必须在逐帧更新路径上实时判定，并以独立的聚合表存储结果。

前端已有可复用的可视化基础：`react-apexcharts` 用于时间序列图，`konva` 与 `web/src/components/settings/PolygonCanvas.tsx` 用于在摄像头画面上绘制区域，配置表单位于 `web/src/components/config-form/section-configs/`。

## Goals / Non-Goals

**Goals:**

- 按摄像头配置多条计数线，每条线支持正向/反向命名与标签过滤。
- 基于逐帧目标几何中心做跨线判定，输出带方向的通过计数。
- 以小时桶持久化聚合计数，提供按时间范围查询的 API。
- 通过 WebSocket 与 MQTT 提供实时累计值和最新通过事件。
- 提供前端流量统计页面与计数线编辑界面。
- 判定具备方向迟滞与冷却，避免目标在线上抖动造成重复计数。
- 默认关闭，不影响现有部署。

**Non-Goals:**

- 不做人脸级或 ReID 级的“独立人数”去重，跨摄像头不合并。
- 不从历史录像或历史 `Timeline` 回溯补算启用前的数据。
- 不做人群密度、排队长度、停留时长分布等衍生指标。
- 不做偷窃、打架等行为识别，那是独立的能力方向。
- 不替换或修改 `Event`、`Timeline`、区域语义。

## Decisions

### 1. 在摄像头进程逐帧判定，而不是从 Timeline 事后推导

在 `myVision/track/object_processing.py` 的目标更新回调中调用新的 `FlowCounter`，输入为相对坐标框、标签、目标 ID 和帧时间。

理由：逐帧数据完整，能覆盖任意位置的计数线；`Timeline` 只在状态变化时落行，跨线瞬间不保证有记录。备选方案“把计数线当成细长区域，用 `entered_zone` 推导”被否决：区域进入是面积包含判定，不是线段穿越，方向也不可靠。

计数线使用相对坐标（0-1），与分辨率解耦；锚点默认取框底边中点（更适合人和车接触地面），可配置为几何中心。

### 2. 跨线判定使用有符号距离 + 迟滞带 + 冷却

对线段 `P1 -> P2`，点 `P` 的有符号侧值定义为叉积 `cross(P2 - P1, P - P1)`。每个 `(line, object_id)` 保存上一次的侧值与最后一次计数时间：

- 侧值仅在绝对值超过 `hysteresis`（相对画面短边的比例）时才更新；
- 当侧值从正变负或从负变正，且距上次计数超过 `cooldown` 秒，计一次通过；
- 方向由侧值变化的方向决定，映射到该线配置的正向/反向名称；
- 目标 ID 结束（`gone`）时清理状态，避免状态表无限增长。

理由：纯符号翻转会在目标沿线上抖动时反复计数；迟滞带要求目标真正离开线附近，冷却时间兜住快速折返。备选方案“只要求连续 N 帧在新一侧”仍会在缓慢抖动下误计，因此采用几何迟滞。

### 3. 摄像头进程只发消息，主进程统一写库

`FlowCounter` 产生的计数通过新增的队列消息送到主进程，由 `FlowCountWriter` 线程按 `(camera, line, direction, label, hour)` 在内存累加，周期性批量 upsert 到新表。

理由：数据库写集中在主进程，避免每个摄像头进程直接写 SQLite 造成锁竞争；批量 upsert 比逐条插入更适合高流量场景。备选方案“摄像头进程直接写库”被否决。

### 4. 新增独立的聚合表

新增 `FlowCount` 模型：

```text
id            主键（camera/line/direction/label/bucket 的稳定哈希）
camera        摄像头 ID，索引
line          计数线名称
direction     方向名称
label         目标标签
bucket_start  小时桶起点（UTC 整点）
count         该小时通过次数
```

唯一索引 `(camera, line, direction, label, bucket_start)`，写入使用 `INSERT ... ON CONFLICT DO UPDATE count = count + excluded.count`。查询时按请求时区把小时桶换算成本地时间再聚合到天。

理由：只存聚合结果，数据量与通过次数无关；小时粒度同时满足“按小时曲线”和“按天汇总”。备选方案“每个通过事件存一行”会让表随流量线性膨胀。

### 5. API 同时提供配置线与统计结果

- `GET /api/flow/lines`：返回所有已启用摄像头的计数线定义（名称、坐标、方向名、标签、锚点），供界面叠加与筛选。
- `GET /api/flow/summary`：参数 `camera`、`line`、`direction`、`label`、`start`、`end`、`bucket=hour|day`；返回总量、按方向拆分和时间序列。

鉴权沿用现有模式：`allow_any_authenticated()` 加 `get_allowed_cameras_for_filter`，非管理员只能查询自己有权访问的摄像头。新增端点后必须运行 `python3 generate_api_auth_spec.py`。

### 6. 实时推送走既有广播通道

- WebSocket 主题 `flow_counting`，载荷为 `{camera, line, direction, label, bucket_start, count, total, timestamp}`。
- MQTT 主题 `frigate/<camera>/flow/<line>/<direction>`，保留消息为累计值。

必须在 `myVision/comms/ws.py` 的出站分类器中显式登记 `flow_counting` 为按摄像头限权主题，否则该主题会被 fail-closed 丢弃。

### 7. 前端使用 apexcharts 与现有 Konva 画布

- 新页面路由 `/flow`，复用 Explore 页的摄像头/时间范围选择器风格，图表用 `react-apexcharts` 的面积图/柱状图，方向拆分用堆叠柱。
- 计数线编辑复用 `PolygonCanvas` 的坐标拾取能力，新增两点线段模式；与区域编辑一样，坐标保存为相对值。
- 所有文案走 i18n，新增 `views/flow` 命名空间，补充 `en` 与 `zh-CN`。

### 8. 清理与保留

`myVision/events/cleanup.py` 增加按保留天数删除 `FlowCount` 旧行，默认与录像保留期一致，可单独配置。

## Risks / Trade-offs

- [遮挡或 ID 切换导致同一目标被计两次] → 接受为 known limitation；文档明确口径为“tracked object 通过次数”，并提供冷却时间降低短时重复。
- [目标沿计数线平行移动时误判] → 迟滞带按画面短边比例设置，默认值偏保守；文档建议计数线与主要运动方向近似垂直。
- [低帧率或跳帧时跨线瞬间未被采样] → 逐帧判定已是最优；跨线判定用侧值符号而非精确交点，跳帧仍能识别两侧变化。
- [高流量场景写入压力] → 主进程内存累加 + 批量 upsert；每小时每线每方向每标签最多一行。
- [计数线坐标随分辨率变化] → 全部使用相对坐标，与检测分辨率解耦。
- [WS 主题被 fail-closed 丢弃] → 在分类器中显式登记并加测试。
- [默认关闭导致用户以为无数据] → 配置界面给出“未配置计数线”空状态提示，文档说明需要显式启用。

## Migration Plan

1. 新增数据库表与索引，启动时自动建表；旧版本回滚时该表被忽略，不影响既有功能。
2. 新增配置段 `flow_counting`，默认 `enabled: false` 且无计数线，加载旧配置行为不变。
3. 分阶段合并：先落地配置模型与跨线判定单测，再落地存储与 API，最后落地前端与实时推送。
4. 若需回滚，关闭 `flow_counting.enabled` 即可停止计数；表可保留待后续使用。

## Open Questions

- 计数线是否需要支持折线或多段线，还是只支持单条直线？首版按单条直线设计。
- 是否需要“方向标签”默认值（如 `in`/`out`），还是强制用户命名？首版提供 `in`/`out` 默认值并允许覆盖。
- 实时推送频率：每次通过都推，还是按秒聚合后推？首版按秒节流后推送累计增量。
