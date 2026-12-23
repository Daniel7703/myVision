# Design

## Context

当前 `FlowCounter` 位于 `myVision/track/flow_counter.py`，由 `myVision/track/object_processing.py` 在 `CameraState.update()` 之后调用，输入为当前 `camera_state.tracked_objects.values()` 和 `frame_time`。现有实现只计算锚点到无限直线的有符号垂直距离，用 `last_side` 单字段记录侧别，并在 `_prune(active_ids)` 中删除当前对象列表未出现的 ID。

现有对象生命周期有两个需要适配的事实：

- 跟踪器移除对象后，`CameraState.update()` 会为对象写入 `obj_data["end_time"]` 并触发 `end` 回调，但对象仍可能留在 `camera_state.tracked_objects` 中，直到事件结束流程调用 `CameraState.finished()`。因此不能把对象仍出现在 `tracked_objects` 中当作仍然活跃，也不能把事件结束当作轨迹结束。
- 普通漏帧与轨迹结束目前没有在 `FlowCounter` 层区分。新语义需要按 `frame_time` 保留状态，并在明确结束时立即清理。

本设计只修正 `FlowCounter` 的判定语义，不改变持久化、查询 API、WebSocket、MQTT 和调试叠加契约，详细目标见 `proposal.md`，行为契约见 `specs/flow-counting/spec.md`。

## Goals / Non-Goals

**Goals:**

- 将计数线判定改为有限线段，消除延长线误计。
- 用显式状态机实现连续确认、滞回、冷却和缺失超时。
- 以 `obj_data["end_time"]` 作为明确轨迹结束标记，立即清理计数状态。
- 保持现有配置默认防抖行为之外的计数数据结构、外部消息和数据库格式不变。

**Non-Goals:**

- 不解决遮挡后跟踪器分配新 ID 导致的 ReID 漏计。
- 不引入 PTZ 或相机运动补偿。
- 不引入 supervision 作为运行时或开发依赖，只借鉴其有限线段、连续确认和缺失保留语义。
- 不重算历史小时桶计数。

## Decisions

### 1. 使用有限线段投影

对每条计数线计算端点向量 `d = P2 - P1` 和长度平方 `len2`。对锚点 `P` 计算投影参数：

```text
t = dot(P - P1, d) / len2
```

`len2 == 0` 时忽略该线。`t < 0` 或 `t > 1` 时本次观测不参与判定，且不修改已确认侧别和待确认连续计数；`t` 恰好为 0 或 1 时视为在线段范围内。范围内的有符号垂直距离继续沿用现有叉积除以线长公式，从而保持滞回阈值含义不变。

选择保留单一锚点方式，不引入多 anchor 或 straddling。原因是当前配置模型和界面只表达单个锚点，扩展多 anchor 会改变配置 UI 和调试叠加契约，超出本次范围。

### 2. 状态机与配置字段

每条计数线新增两个配置字段：

- `min_consecutive_frames: int = 2`，必须为大于等于 1 的整数。
- `max_absent_seconds: float = 2.0`，必须为非负有限数值；0 表示普通漏帧后立即清理，仅明确结束清理仍单独处理。

`_LineState` 改为保存：

```text
confirmed_side   已确认侧别的符号或空值
pending_side     待确认侧别
pending_frames   待确认连续实际观测次数
last_count_time  上次计数时间
last_seen_time   最后观测时间
```

逐帧判定流程：

```text
收到对象观测
    |
    v
对象带 end_time? -- 是 --> 立即删除该 ID 在所有线上的状态，跳过判定
    | 否
    v
更新该线状态的 last_seen_time
    |
    v
锚点投影在线段 [0, 1] 内? -- 否 --> 忽略本次观测，状态不变
    | 是
    v
|side| > hysteresis * min(height, width)?
    | 否 --> 清空 pending，保留 confirmed_side
    | 是
    v
confirmed_side 为空? -- 是 --> 写入 confirmed_side，清空 pending，不计数
    | 否
    v
side 与 confirmed_side 同侧? -- 是 --> 清空 pending
    | 否
    v
累加 pending 连续计数
    |
    v
达到 min_consecutive_frames?
    | 否 --> 等待下一次实际观测
    | 是
    v
更新 confirmed_side，清空 pending
    |
    v
距离 last_count_time 是否达到 cooldown?
    | 否 --> 不计数
    | 是 --> 更新 last_count_time 并产生 FlowCrossing，时间为当前 frame_time
```

选择 `min_consecutive_frames` 按“实际观测帧”计数：缺失帧不增加计数，也不在一个缺失保留周期内重置待确认计数。滞回带内观测、回到已确认侧或端点范围外观测的处理按上述流程执行，其中端点范围外完全忽略，不打断已有待确认计数。

冷却检查仍放在侧别确认之后。若连续确认发生但处于冷却时间内，不产生通过，但仍更新 `confirmed_side` 并清空 `pending`，与当前实现“侧别状态先更新，再因冷却不计数”的可观察结果保持一致。冷却后的下一次反向确认可正常计数。

方向判定沿用当前规则：从负侧到正侧使用 `forward`，从正侧到负侧使用 `reverse`。

### 3. 缺失清理与明确结束清理

普通漏帧不再调用 `_prune(active_ids)` 立即删除。每个 `(line, object_id)` 状态保存 `last_seen_time`，在每次 `process()` 开始时以及处理完当前帧对象后，删除满足 `frame_time - last_seen_time >= max_absent_seconds` 的状态。使用 `frame_time` 而不是帧数，避免检测帧率或处理频率变化影响超时含义。

明确结束复用 `CameraState.update()` 已写入的 `obj_data["end_time"]`。`FlowCounter.process()` 遇到带 `end_time` 的对象时删除该 ID 在所有线上的状态且不参与判定。这样既能在跟踪器移除对象的同一处理周期内立即清理，也不会把 `camera_state.tracked_objects` 中等待事件结束的残留对象当作有效观测。`finished()` 后续移除对象不需要额外清理。

不考虑时间倒退时的复杂修复，沿用现有 `frame_time` 单调递增假设；若配置热更新重建 `FlowCounter`，现有实现仍会重置全部状态，本次不改变该生命周期。

### 4. 不引入 supervision 依赖

只借鉴有限线段、连续确认、缺失保留和端点外忽略的状态语义，不引入其 `LineZone` 类或 `numpy`/`Pillow` 之外的新依赖。现有 `FlowCounter` 的配置、持久化和发布链路保持不变，局部扩展状态机成本更低。

备选方案是直接安装 supervision 或照搬 `LineZone`，但这会引入不必要的依赖和坐标变换抽象，也无法直接满足 Frigate 的 `hysteresis`、`cooldown`、`forward`/`reverse` 配置和小时桶事件语义，因此不采用。

## Risks / Trade-offs

- [旧场景计数结果变化] 有限线段会减少端点外计数，连续确认会过滤单帧跳变并推迟计数时间，缺失保留会改变同 ID 短暂消失后的行为。缓解方式是在变更说明中明确这是 BREAKING 行为修正，历史小时桶不重算，只用测试锁定新契约。
- [快速目标漏计] 默认要求连续 2 次观测可能漏掉穿过画面后立即消失的快速目标。缓解方式是允许通过 `min_consecutive_frames=1` 恢复单帧确认，并在测试中覆盖该配置。
- [残留结束对象被重复判定] 结束对象可能留在 `camera_state.tracked_objects` 直到事件结束。缓解方式是以 `end_time` 为清理和跳过依据，并新增对应测试。
- [同 ID 缺失后跨越间隙计数] 超时内的状态保留可能让同一 ID 在缺失后跨越计数线时产生通过。缓解方式是限制保留窗口并保持明确结束立即清理；跨 ID 遮挡恢复仍属于 tracker / ReID 范围。
- [冷却与确认组合复杂] 冷却抑制计数时仍需更新已确认侧别。缓解方式是在状态机和单元测试中固定处理顺序，覆盖冷却内反向确认和冷却后再次跨越。
- [配置文案同步] 新增 Pydantic 字段需要生成配置翻译和类型定义。缓解方式是将生成器检查纳入任务，不在文档中手改生成产物。

## Migration Plan

- 无数据库结构变更，无历史数据迁移，已有 `FlowCount` 小时桶记录保持原值。
- 升级后新产生的流量计数立即使用新默认语义。
- 回滚到旧版本只需回退应用代码，数据格式不受影响；回滚后恢复旧的无限直线和立即清理行为。
- 配置字段均有默认值，现有配置文件无需修改即可加载；需要兼容旧单帧确认或立即清理的场景可显式配置 `min_consecutive_frames: 1` 或 `max_absent_seconds: 0`，但有限线段限制始终生效。
