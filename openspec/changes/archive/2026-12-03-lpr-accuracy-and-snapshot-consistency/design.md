# Design: 车牌识别准确率与事件快照一致性

## Context

car1 的 LPR 使用车辆裁剪路径，因为 `objects.track` 只包含 `person`、`car`、`bicycle`、`motorcycle`，没有 `license_plate`。`myVision/data_processing/common/license_plate/mixin.py` 的 `lpr_process` 会取当前车辆框，把整帧转成 BGR，按运动掩码把非运动区域置黑，裁出车辆并放大一倍，再运行 YOLOv9 车牌检测，直接取置信度最高的车牌。这个流程没有验证车牌属于当前车辆，也没有拒绝贴边裁剪。

事件侧，`myVision/track/tracked_object.py` 的 `thumbnail_data` 由 `myVision/util/image.py` 的 `is_better_thumbnail` 选择。当前规则只看属性和车辆分数、面积，不看车牌是否可见。`to_dict()` 返回的 `recognized_license_plate` 来自最新的 `obj_data`，而 `myVision/events/maintainer.py` 只在字段非空时覆盖数据库，事件数据里没有车牌帧时间、车牌框、车牌裁剪图或冲突标记。结果是图片、车牌文本和车牌来源帧可以是三个不同的时间点。

现有 LPR 配置中 `format=None`、`min_plate_length=4`、`replace_rules=[]`、`known_plates={}`。`_get_cluster_rep` 按平均字符置信度选择代表，截断字符串字符少，平均置信度往往更高。`京L87802` 的完整版本置信度 0.9737，`京87802` 为 0.9992，`87802` 为 0.9988，截断版本因此稳定胜出。

car1 是 40.52 秒循环 MP4，跟踪事件可以跨循环和跨车辆，30.4 秒的事件里出现五辆车。这个测试源会放大问题，但不能解释全部现象：前景车停止或占满画面时，背景车牌仍会被车辆裁剪路径吸进来。本设计同时修复真实相机可复现的缺陷，并把循环视频的限制写进验证方案。

## Goals / Non-Goals

### Goals

- 让事件车牌来自当前车辆，而不是相邻车辆或背景车辆。
- 让完整车牌优先于截断车牌，避免 `京L87802` 变成 `87802`。
- 让事件车牌、车牌帧时间、车牌框和车牌裁剪图形成可核验的证据链。
- 让缩略图和快照优先展示车牌可见的帧，或者在车牌不可见时明确展示车牌裁剪图。
- 让格式校验、归一化、已知车牌和增强等级可配置、可回归测试。
- 保持现有 LPR、事件、快照和 API 的兼容性。

### Non-Goals

- 不训练或替换车牌检测、方向分类和 OCR 模型。
- 不把 `license_plate` 强制加入所有相机的 `objects.track`。
- 不改变事件生命周期、跟踪器关联算法或录像保留策略。
- 不实现循环视频的跟踪器自动重置。
- 不实现事件自动拆分。冲突事件只标记并保留已确认车牌。
- 不做数据库 schema 迁移。新增字段写入现有 `event.data` JSON。
- 不为历史事件重新生成缩略图、快照或车牌裁剪图。

## Decisions

### Decision 1: 在 OCR 结果进入校验、聚类和发布前统一归一化

新增纯函数 `normalize_plate_text(text: str) -> str`，放在 LPR mixin 可复用的模块中。处理顺序：

1. 使用 `unicodedata.normalize("NFKC", text)` 做全角转半角，兼容全角字母、数字和标点。
2. 拉丁字母转大写。
3. 删除分隔符和空白：`·`、`•`、`・`、`-`、`_`、空格、制表符、换行。
4. 保留中日韩字符、拉丁字母和数字，其他符号删除。
5. 返回空字符串时视为无效观测。

归一化只改变比较和发布文本，不覆盖原始 OCR 结果。每次观测同时保存 `raw_plate` 和 `normalized_plate`，调试日志和 `plate_variants` 使用原始文本，事件车牌使用归一化文本。

示例：

| 原始 | 归一化 |
|---|---|
| `京K·S0537` | `京KS0537` |
| `京K S0537` | `京KS0537` |
| `京M·76967` | `京M76967` |
| `京J·Z9445` | `京JZ9445` |
| `ｊｚ９４４５` | `JZ9445` |
| `京L87802` | `京L87802` |

`replace_rules` 仍然在 OCR 文本合并后、归一化前执行，用于用户自定义替换。内置归一化不能依赖 `replace_rules`，因为配置规则无法可靠处理全角字符、大小写和所有分隔符。

### Decision 2: 格式校验在归一化之后执行，并支持相机级覆盖

`LicensePlateRecognitionConfig.format` 继续作为全局默认。`CameraLicensePlateRecognitionConfig` 新增 `format: str | None`，相机配置优先于全局配置。校验使用 `re.fullmatch`，输入是归一化文本。

中国标准车牌示例：

```text
^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][A-Z0-9]{5,6}$
```

这个正则覆盖普通蓝牌和新能源牌，不覆盖军牌、使领馆牌、港澳牌和特殊用途车牌。需要这些车牌时，用户应配置更宽的正则，或暂时不配置 `format`。

行为：

- 配置了 `format` 时，只有通过校验的候选可以成为事件车牌代表。没有任何候选通过时，事件车牌为空，记录 `plate_rejected_reason=format`，不得退化为截断字符串。
- 没有配置 `format` 时，保留现有兼容行为，但仍然执行完整度优先的聚类代表选择。
- `min_plate_length` 继续生效。建议中国车牌相机设置为 7。该值不是完整格式校验，不能替代 `format`。
- 格式校验不改变 `known_plates` 的匹配语义。`known_plates` 只用于 `sub_label` 和通知，是否用已知车牌文本替换显示文本见 Decision 3。

### Decision 3: 聚类代表按完整度和证据强度排序

修改 `_get_cluster_rep`：

1. 对每个观测使用归一化文本。
2. 使用 Jaro-Winkler 相似度聚类，阈值保持 0.85。归一化后，`87802` 和 `京L87802` 仍然在同一簇，`京K·S0537` 和 `京KS0537` 会合并为同一文本。
3. 计算每个候选的排名键：

```text
rank_key = (
  passes_format,          # 配置格式后必须为 True；未配置时统一为 True
  known_plate_match,      # 命中 known_plates 的字面量或正则
  is_not_truncated,       # 不是同簇内另一个候选的严格后缀或前缀
  len(normalized_plate),  # 完整长度优先
  support_count,          # 相同长度时支持次数多者优先
  mean_confidence,        # 字符平均置信度
  mean_area,              # 车牌像素面积
  first_seen_time,        # 确定性平局兜底
)
```

4. 先为每个簇选出最佳成员，再在所有簇的最佳成员之间按 `rank_key` 选择事件代表。簇大小只作为相同候选的 `support_count`，不能压过完整度。
5. 对同簇内存在包含关系的候选，短字符串的 `is_not_truncated` 为 False。例如 `87802` 是 `京L87802` 的严格后缀，`JZ9445` 是 `京JZ9445` 的严格后缀，`京87802` 是 `京L87802` 删除一个字符后的变体。实现可以用编辑距离和长度差判断，不要求字符完全连续。
6. 若配置了 `format` 且没有候选通过，返回空代表和原因，不发布车牌。
7. 若没有配置 `format`，至少要求代表不是同簇内更长候选的截断变体；只有在事件中从未出现更长候选时，才允许发布短字符串。

排序结果示例：

| 观测 | 置信度 | 支持次数 | 结果 |
|---|---:|---:|---|
| `87802` | 0.9988 | 1 | 不选，严格后缀 |
| `京87802` | 0.9992 | 4 | 不选，缺字符变体 |
| `京L87802` | 0.9737 | 5 | 选中，完整长度 |
| `JZ9445` | 0.9959 | 4 | 不选，严格后缀 |
| `京JZ9445` | 0.9989 | 7 | 选中，完整长度 |

### Decision 4: 事件内锁定已确认车牌，冲突只标记不静默覆盖

`_get_cluster_rep` 每次更新都会重新计算，长事件里后来的车辆可能让代表跳到另一辆车。新增事件内状态：

- `plate_canonical`：当前确认的事件车牌。
- `plate_canonical_support`：该车牌的观测次数。
- `plate_canonical_first_seen`：首次观测时间。
- `plate_conflict`：是否出现过强冲突车牌。
- `plate_conflict_plates`：最多 5 个冲突车牌及次数，调试用。

锁定条件：

- 某个候选通过格式校验，且支持次数达到 2，或它是当前事件唯一完整候选，则设为 `plate_canonical`。
- 锁定后，后续观测只有与 `plate_canonical` 的编辑距离小于等于 2，或归一化后相同，才进入该事件的车牌候选集。
- 与 `plate_canonical` 编辑距离大于 2 的车牌不参与代表选择。连续出现 2 次时设置 `plate_conflict=True`，记录冲突车牌，并停止接受新的冲突车牌进入候选集。
- 如果还没有 `plate_canonical`，不同车牌可以继续竞争；一旦出现完整且格式有效的车牌，优先锁定它。
- 事件结束时输出最终 `plate_canonical`。如果冲突存在，事件车牌保持已确认值，不因为最后几帧看到另一辆车而改变。

这个策略把“错误覆盖”转换为“明确标记冲突”。事件自动拆分不在本期范围。

### Decision 5: 车牌必须与当前车辆空间关联

对基于车辆裁剪的 LPR，在 `lpr_process` 中保留原始车辆框，车牌检测在放大裁剪上执行，映射回原帧后做以下校验。设车辆框为 `[x1, y1, x2, y2]`，宽高为 `w`、`h`，车牌中心为 `(pcx, pcy)`，车牌框宽高为 `pw`、`ph`。

必须满足：

- 车牌中心水平位置：`x1 + 0.15 * w <= pcx <= x2 - 0.15 * w`。
- 车牌中心垂直位置：`pcy >= y1 + 0.5 * h`，且 `pcy <= y2`。如果车辆框底部贴着画面底部，允许 `pcy <= y2 + 0.15 * h`。
- 车牌宽度合理：`0.05 * w <= pw <= 0.5 * w`。
- 车牌高度合理：`0.02 * h <= ph <= 0.3 * h`。
- 车牌框至少 80% 面积落在车辆框内。
- 车牌框不得主要落在另一个已跟踪车辆框内。实现时优先使用当前进程可获得的跟踪车辆框；拿不到其他车辆框时，至少执行上面的本车锚点校验。

多个候选通过时，不再直接取最高分，而是计算：

```text
anchor_x = (x1 + x2) / 2
anchor_y = y1 + 0.8 * h
distance = sqrt(((pcx - anchor_x) / w)^2 + ((pcy - anchor_y) / h)^2)
rank = (distance, -detection_score)
```

选择 `distance` 最小的候选。距离相同再比检测分数。这样背景车车牌即使在裁剪里更清晰，只要偏离本车底部中心就会被压低。

专用 LPR 相机没有车辆框，不执行本车锚点校验，但仍执行格式、贴边和面积校验。

如果当前车辆车牌不可见，返回“未识别”，不得挂上背景车牌。错误车牌对用户信任的伤害大于“未识别”。

### Decision 6: 拒绝贴边车牌并从原图上下文重裁

`_detect_license_plate` 当前只把框扩大 5%。改为：

1. 检测框先扩大 12%，最多扩到裁剪边界。
2. 如果扩大后的框仍然触碰裁剪边缘，或检测框原始边缘距离裁剪边缘小于 2 像素，判定为 `edge_clipped`。
3. 对 `edge_clipped` 的候选，使用原始帧和车辆框重新裁剪一个更大的上下文区域，区域至少包含车辆框左右各 20% 和上下各 15% 的边距，再运行一次车牌检测。
4. 重裁后仍然贴边，或车牌框宽度小于 `min_area` 对应尺寸，则拒绝该次观测。
5. 对通过校验的车牌，最终裁剪额外扩大 10% 到 15%，保留车牌边框和少量车身上下文。

这样 `87802` 这类左侧被切掉的车牌不会以高置信度进入聚类。贴边拒绝只影响单次观测，不阻止车辆在后续帧被正确识别。

### Decision 7: 运动掩码不得破坏车辆框内部像素

当前流程在整帧上执行 `rgb[motion.rasterized_mask == 0] = [0, 0, 0]`，可能把车辆和车牌置黑。改为：

- 计算运动掩码后，只在车辆框外部应用掩码，车辆框内部保留原始 BGR 像素。
- 用车辆框内运动像素比例判断是否运行 LPR。比例低于阈值时可以跳过，但不能通过置黑框内像素来“过滤”。
- 对专用 LPR 全帧路径，保留现有掩码逻辑，但车牌检测区域必须来自原始帧，不能用被掩码破坏的像素做 OCR。
- 记录 `motion_ratio_in_box` 和是否跳过的原因，便于诊断“车辆在动但车牌被掩码涂黑”的问题。

### Decision 8: 事件车牌证据必须原子持久化

新增事件数据字段，全部可选，写入 `Event.data`：

| 字段 | 类型 | 说明 |
|---|---|---|
| `recognized_license_plate` | string | 归一化后的最终车牌 |
| `recognized_license_plate_score` | float | 最终车牌的平均字符置信度 |
| `plate_frame_time` | float | 最终车牌最佳观测的绝对帧时间 |
| `plate_box` | [float, float, float, float] | 归一化到 0 到 1 的车牌框 |
| `plate_source` | string | `snapshot` 或 `best_observation` |
| `plate_conflict` | bool | 事件内是否出现过强冲突车牌 |
| `plate_variants` | list | 调试模式下最多 8 个 `{plate, score, count}` |
| `plate_crop` | string | 车牌裁剪图相对文件名，没有时为 null |

`myVision/track/tracked_object.py` 维护单一的 `plate_evidence` 字典，包含上述字段。LPR 更新时整体替换 `plate_evidence`，不允许只更新车牌文本。`to_dict()` 从 `plate_evidence` 返回事件车牌，不再从最新的 `obj_data["recognized_license_plate"]` 直接取值。

`myVision/events/maintainer.py` 在写入事件时：

- 如果 `plate_evidence` 完整，一次性写入全部字段。
- 如果 `plate_evidence` 为空，不覆盖已有完整证据。
- 如果只有文本没有帧时间或框，视为不完整，拒绝写入并记录警告。
- `plate_source` 在写入时计算：`abs(plate_frame_time - snapshot_frame_time) <= 0.5` 时为 `snapshot`，否则为 `best_observation`。5 fps 下一帧间隔 0.2 秒，0.5 秒能覆盖一帧抖动。
- 事件结束时写入最终 `plate_crop` 文件，数据库只保存相对文件名。

旧事件没有这些字段时，事件详情按原行为显示，不显示车牌裁剪图和时间。

### Decision 9: 缩略图和快照优先选择车牌可见的帧

扩展 `is_better_thumbnail` 的输入，让 `current_thumb` 和 `new_obj` 都携带 `plate_evidence` 或至少 `has_plate_observation`、`plate_score`、`plate_box`。规则按优先级执行：

1. 如果当前帧没有车牌观测，新帧有有效车牌观测，选择新帧。例外：新帧在画面边缘且当前帧不在边缘，或新帧车辆面积小于当前帧的 50% 且当前帧车辆完整可见。
2. 如果当前帧有车牌观测，新帧没有车牌观测，保持当前帧。只有当当前帧车辆贴边、严重裁切或面积低于最小快照面积，且新帧车辆面积大于当前帧 1.5 倍时，才允许替换。替换后车牌证据仍然保留，事件详情显示车牌裁剪图和识别时间。
3. 如果两帧都有车牌观测，沿用现有规则：属性更好、分数高 0.05、面积大 10% 时更新。
4. 如果两帧都没有车牌观测，保持现有分数和面积规则。
5. 事件没有车牌时，不引入额外偏好。

`thumbnail_data` 继续保存选中帧的 `frame_time`、`box`、`area`、`score`、`attributes` 和该帧的车牌观测。`write_thumbnail_to_disk` 和 `write_snapshot_to_disk` 继续使用同一个 `thumbnail_data`，保证缩略图和 clean snapshot 是同一帧。

如果最终事件车牌来自另一帧，`plate_evidence` 单独记录 `plate_frame_time` 和 `plate_box`，不能修改 `snapshot_frame_time` 来伪装一致。

### Decision 10: 保存最佳车牌裁剪图并提供事件接口

事件结束时，从 `plate_evidence` 对应的最佳观测保存车牌裁剪图：

```text
CLIPS_DIR/{camera}-{event_id}-plate.webp
```

要求：

- 使用未叠加框、未加时间戳的原始车牌裁剪，质量使用 `snapshots.quality`。
- 如果最佳观测不可用，回退到事件中分数最高且未贴边的车牌裁剪。
- 没有车牌或没有可用裁剪时不写文件，`plate_crop` 为 null。
- 新增 `get_event_plate_path(event)`、`get_event_plate_bytes(event)` 和 `delete_event_plate(event)`，路径规则集中在 `myVision/util/file.py`。
- 新增 `GET /api/events/{event_id}/plate.jpg`，支持 `height` 和 `quality` 参数，权限与事件快照一致。没有文件时返回 404，前端隐藏图片，不显示破图。
- 删除事件、事件过期和录像清理时同步删除 `-plate.webp`。启动清理可以扫描孤儿文件，但必须只删除符合 `{camera}-{event_id}-plate.webp` 且事件不存在的文件。
- 车牌裁剪图不得被当作事件快照返回。缩略图接口和快照接口的语义不变。

前端事件详情显示：

- 车牌文本、分数和归一化后的车牌。
- 车牌裁剪图，点击可放大。
- `plate_source=best_observation` 或 `plate_frame_time` 与 `snapshot_frame_time` 相差超过 0.5 秒时，显示“车牌识别于 HH:MM:SS”。
- `plate_conflict=true` 时显示冲突提示，说明事件内出现过多辆车牌。
- 没有车牌裁剪图时只显示文本和时间，不显示空白图片区域。

### Decision 11: 统一修复非法框并让渲染容错

新增 `normalize_box(box, width, height)`：

1. 将坐标限制在 `[0, width]` 和 `[0, height]`。
2. 如果 `x2 < x1`，交换 `x1` 和 `x2`。
3. 如果 `y2 < y1`，交换 `y1` 和 `y2`。
4. 如果交换后宽或高小于 1 像素，返回 None，事件不写入该框。
5. 转换为相对坐标后再限制到 0 到 1。

应用位置：

- `myVision/events/maintainer.py` 写入 `box` 和 `plate_box` 前。
- `myVision/track/tracked_object.py` 选择缩略图和计算区域前。
- `myVision/util/image.py` 的 `get_snapshot_bytes` 在裁剪和画框前再次清洗，容忍历史反向框。
- `myVision/api/media.py` 的快照接口在读取旧事件时清洗框，避免历史数据导致 500。

历史 17 个反向框不批量改写，避免在变更中做不可逆的数据修复；渲染层容错后旧事件仍可正常查看。

### Decision 12: 配置、增强等级和已知车牌

新增或调整配置：

- `CameraLicensePlateRecognitionConfig.format`：相机级格式正则，覆盖全局 `lpr.format`。
- `lpr.min_plate_length`：中国车牌相机建议 7，默认值保持 4 以兼容其他地区。
- `lpr.known_plates`：建议为用户常出现的车辆配置字面量车牌，例如：

```yaml
lpr:
  known_plates:
    family_car:
      - 京L87802
      - 京JZ9445
```

`known_plates` 的匹配规则保持现有行为：正则使用 `^plate$`，字面量使用 Levenshtein 距离小于等于 `match_distance`。字面量匹配成功时，事件车牌可以规范化为配置中的字面量；正则匹配成功时只设置 `sub_label`，不改写车牌文本，因为正则没有唯一规范文本。

`enhancement`：

- 白天建议 0 到 3，夜间建议 5 到 8。car1 是白天视频，当前继承全局 8，建议做 0、3、5、8 的 A/B 对比后再定。
- 增强等级按相机配置，不按全局一刀切。
- 调试保存同时输出原始裁剪和增强后的 OCR 输入，文件名后缀分别为 `_raw` 和 `_ocr`，便于判断是成像问题还是增强过度。

car1 的循环视频建议：

- 准确率基准使用单次播放的 40.52 秒片段，不使用 `-stream_loop -1`。
- UI 和回归演示可以继续使用循环源。
- 本变更不实现循环点重置跟踪器。真实相机验收优先于循环视频。

### Decision 13: 诊断和基准指标

新增日志字段：

- `raw_plate`、`normalized_plate`、`plate_score`。
- `plate_box`、`car_box`、`anchor_distance`。
- `rejected_reason`：`format`、`edge_clipped`、`outside_vehicle`、`too_small`、`motion`、`no_detection`。
- `cluster_members`、`selected_plate`、`selection_reason`。
- `plate_conflict` 和冲突车牌。
- `motion_ratio_in_box`。

基准数据：

- car1 单次播放片段，8 个真实车牌及时间点：`京GPL768`、`京BF1144`、`京M76967`、`京B06498`、`京L87802`、`京J27373`、`京KS0537`、`京JZ9445`。
- 每个车牌标注可见时间范围、车辆框和车牌框。
- 基线指标：约 91% 完全正确，约 9% 字符变体，`京L87802` 完全正确率 12.5%，`京JZ9445` 完全正确率 67%，57% 事件超过 15 秒，17 个反向框。
- 目标指标：字符变体低于 1%；存在完整裁剪图时完整车牌正确率接近 100%；背景车牌误挂为 0；事件快照车牌可见或提供车牌裁剪图；新增事件反向框为 0。

## Risks / Trade-offs

- 空间锚点过严会拒绝车牌位置较高的车辆或特殊车型。默认阈值先覆盖常见轿车和 SUV，日志记录拒绝原因，后续按真实相机校准。
- 格式正则过严会拒绝军牌、使领馆牌和港澳牌。`format` 是可选配置，文档提供放宽示例。
- 完整度优先可能让一次错误多读一个字符的候选击败多次截断候选。格式校验、已知车牌和事件内锁定共同降低风险；没有格式时仍保留最短长度保护。
- 事件内锁定可能让事件保留较早车辆的车牌，后续车辆只标记冲突。这比静默覆盖更可解释；事件拆分留给后续变更。
- 车牌裁剪图增加磁盘占用。每张为小尺寸 WebP，按事件保留，随事件删除；可用现有清理任务回收。
- 快照优先车牌帧可能牺牲车辆面积。规则允许在车辆贴边或面积过小时替换，并始终保留车牌裁剪图。
- 旧事件没有新字段，无法显示车牌裁剪图。前端按可选字段处理，不做批量重建。
- car1 循环视频的跨车事件仍然存在。本期只修复 LPR 和证据链，不用循环视频作为最终准确率验收。

## Migration Plan

- 先部署后端 LPR、事件字段和车牌裁剪图接口，再部署前端。旧前端忽略新增字段，不受影响。
- 配置新增相机级 `format`，默认值为 None，不改变现有相机行为。
- 事件数据只增加可选 JSON 字段，不需要数据库迁移。
- 车牌裁剪图按事件增量生成，旧事件没有文件时接口返回 404。
- 删除和过期路径增加车牌裁剪图清理，失败只记录警告，不阻止事件删除。
- 回滚时可以停止写入新字段和车牌裁剪图，旧字段仍然有效；已写入的 JSON 字段和文件可以保留，不影响旧代码。
- 验证顺序：
  - 单元测试：归一化、格式、聚类、空间锚点、贴边、快照选帧、证据原子更新、框修复。
  - API 测试：车牌裁剪图权限、404、删除清理。
  - 集成测试：car1 单次播放片段和真实相机白天、夜间片段。
  - 前端 E2E：车牌裁剪图、识别时间、冲突提示、旧事件兼容。

## Open Questions

- 空间锚点的垂直阈值是否需要按车型或相机角度配置？v1 使用固定阈值和日志校准，不新增配置项。
- 事件冲突达到多少次时应该自动拆分事件？本期只标记，拆分需要单独设计跟踪器关联和事件生命周期。
- 车牌裁剪图是否需要进入语义搜索或导出？本期只用于事件详情核验。
- 是否需要为相机级 `format` 提供预设，例如 `cn-standard`？v1 使用正则字符串，文档提供中国车牌示例。
