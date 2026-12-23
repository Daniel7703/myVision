# Design

## Context

模板库位于 `myVision/activity_contexts.py`，`ACTIVITY_CONTEXTS` 是唯一注册表；选择字段 `activity_context` 与 `ActivityContextEnum` 定义在 `myVision/config/camera/review.py`；正文与关注点在 `myVision/data_processing/post/review_descriptions.py` 的 `run_analysis` 中解析。既有模板均为四段结构：Level 0 正常行为、Level 1 可疑行为、Level 2 严重威胁、Assessment Guidance 判定顺序。

## Goals / Non-Goals

**Goals:**

- 新增 `subway_station` 模板，正文与默认关注点贴合地铁站运营。
- 让该模板与既有模板走完全相同的选择、校验、解析路径。
- 文档与测试同步。

**Non-Goals:**

- 不改解析逻辑、不改字段定义、不新增配置项。
- 不改默认模板与其他模板的正文。
- 不做站点的地理围栏、班次表或多摄像头联动。

## Decisions

### 决策 1：只增加数据，不增加机制

复用现有 `ActivityContext` 结构与 `ACTIVITY_CONTEXTS` 注册表，只新增一个常量和一条字典项。

理由：机制已经由 `activity-context-profiles` 建立并验证，新增场景本质是数据。新增字段会扩大配置面，也会让启动期校验与合并逻辑多一条要维护的分支。

### 决策 2：正文保持四段式

与既有模板一样使用 Level 0 / Level 1 / Level 2 / Assessment Guidance 四段。

理由：模型对同一结构的稳定输入更容易产出稳定的分级结果，也便于跨场景比较。

### 决策 3：默认关注点取四类

轨道侵入、闭站滞留、遗留物、进入限制区域。

理由：这四类在地铁站有明确的安全含义，且不会被"人多"这种正常现象污染。其余风险（翻越闸机、破坏设备、肢体冲突）放在正文分级里描述，避免关注点列表过长而稀释召回。

### 决策 4：模板名用 `subway_station`

与文档中的英文用语一致，且比 `metro` 更具体，避免与城市名混淆。

## Risks / Trade-offs

- **[正常大客流被当异常]** → Level 0 明确写入正常客流、候车、上下车、携带行李通勤；只有行为异常才升级。
- **[站台边缘与轨道混淆]** → 站台边缘停留按 Level 1，进入轨道或隧道按 Level 2，两级分开描述。
- **[模板过长增加 token]** → 正文控制在 2000 字符上下，与 `retail`、`parking_lot` 同量级。
- **[默认关注点影响其他场景]** → 关注点绑定在该模板上，只有选择 `subway_station` 时才生效。

## Migration Plan

1. 新增 `SUBWAY_STATION_PROMPT` 常量与 `ACTIVITY_CONTEXTS["subway_station"]` 条目。
2. 在 `ActivityContextEnum` 增加成员。
3. 补测试并运行。
4. 更新文档模板清单表。
5. 重启后端，确认 `/api/config` 可选择该模板、启动无配置错误。

回滚：删除字典条目与枚举成员，把配置里的 `activity_context` 改回默认值。
