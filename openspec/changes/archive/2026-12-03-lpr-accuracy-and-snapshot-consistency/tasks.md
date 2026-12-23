# Tasks

## 1. 车牌归一化与格式校验

- [x] 1.1 在 `myVision/data_processing/common/license_plate/` 新增可复用归一化函数，实现 NFKC 全角转半角、拉丁字母大写、删除 `·`、`•`、`・`、`-`、`_`、空格和换行，保留中文、字母和数字；验证：新增 `myVision/test/test_lpr_accuracy.py`，覆盖 `京K·S0537`、`京M·76967`、`京J·Z9445`、`ｊｚ９４４５` 和纯符号输入。
- [x] 1.2 在 `myVision/config/classification.py` 的 `CameraLicensePlateRecognitionConfig` 增加 `format: str | None`，相机配置优先于全局 `LicensePlateRecognitionConfig.format`；验证：配置解析测试覆盖仅全局、仅相机、两者同时设置和非法正则。
- [x] 1.3 在 `_process_license_plate` 和 `_passes_plate_filters` 中接入归一化与格式校验，确保 `replace_rules` 先执行、归一化后执行、`format` 最后执行；验证：单测覆盖 `replace_rules` 后仍能归一化分隔符，格式不匹配的候选不进入事件代表。
- [x] 1.4 配置了 `format` 且无候选通过时，事件车牌为空并记录 `plate_rejected_reason=format`，不得退化为截断字符串；验证：单测断言 `87802` 和 `JZ9445` 在中国标准格式下被拒绝，事件不产生车牌字段。
- [x] 1.5 在 `config/config.yml` 的示例或文档中给出中国车牌正则和 `min_plate_length: 7` 建议，说明军牌、使领馆牌、港澳牌需要放宽或关闭格式校验；验证：文档示例可直接粘贴并启动通过配置校验。

## 2. 聚类代表与事件内车牌锁定

- [x] 2.1 修改 `_get_cluster_rep`，对归一化文本聚类，按 `passes_format`、`known_plate_match`、`is_not_truncated`、`len(plate)`、`support_count`、`mean_confidence`、`mean_area`、`first_seen_time` 的排名键选择代表；验证：单测覆盖 1 个 `87802` 加 5 个 `京L87802` 必须选中 `京L87802`，1 个 `JZ9445` 加 4 个 `京JZ9445` 必须选中 `京JZ9445`。
- [x] 2.2 实现同簇截断检测，短字符串是更长候选的严格后缀、前缀或删除一个字符的变体时，`is_not_truncated` 为 False；验证：单测覆盖 `87802`、`京87802`、`JZ9445`、`京JZ9445`、`京K·S0537` 和 `京KS0537`。
- [x] 2.3 增加事件内 `plate_canonical`、`plate_canonical_support`、`plate_conflict` 和冲突车牌列表，稳定完整车牌达到 2 次支持后锁定，后续编辑距离大于 2 的车牌不参与代表选择；验证：单测模拟事件先看到 `京M76967` 两次、再看到 `京B06498` 两次，最终车牌保持 `京M76967` 且 `plate_conflict=True`。
- [x] 2.4 在调试模式下保存最多 8 个 `plate_variants`，包含原始文本、归一化文本、置信度和支持次数，生产模式不写入大对象；验证：单测断言变体上限、字段结构和关闭调试时为空。
- [x] 2.5 为聚类代表选择增加固定样本回归测试，覆盖完整车牌置信度更低、截断车牌置信度更高、两个不同完整车牌竞争、空候选和单候选；验证：`python3 -u -m unittest myVision.test.test_lpr_accuracy` 通过。

## 3. 车牌与车辆空间关联

- [x] 3.1 在 `lpr_process` 中保留原始车辆框和原始帧坐标，车牌框从放大裁剪映射回原帧后再做校验；验证：单测构造 2 倍放大裁剪，断言映射误差小于 1 像素。
- [x] 3.2 实现本车锚点校验：车牌中心位于车辆下半部分、水平 15% 到 85% 范围、车牌宽高比例合理、至少 80% 面积在车辆框内；验证：单测覆盖车牌在车辆上方、左侧、右侧、车辆外和车辆底部贴边五种情况。
- [x] 3.3 多个候选通过锚点时，按到车辆底部中心锚点的距离排序，距离相同再比检测分数，不再直接取最高分；验证：单测构造背景车牌分数更高但距离更远，断言选择本车车牌。
- [x] 3.4 实现相邻车辆遮挡处理：能获得其他跟踪车辆框时，排除主要落在其他车辆框内的车牌候选；拿不到其他车辆框时，至少执行本车锚点校验；验证：单测覆盖相邻车辆框重叠和只有本车框两种情况。
- [x] 3.5 实现贴边拒绝和上下文重裁：检测框扩大 12%，贴边时用原图车辆框左右各 20%、上下各 15% 的上下文重裁并重跑检测，仍贴边则拒绝；验证：单测用左侧切掉的车牌样本断言第一次 `edge_clipped`，重裁后得到完整车牌。
- [x] 3.6 修改运动掩码：车辆框内部保留原始 BGR 像素，框外应用掩码，框内运动比例只用于是否运行 LPR；验证：单测断言车辆框内像素未被置黑，低运动比例时跳过并记录 `motion_ratio_in_box`。
- [x] 3.7 在 `lpr_process` 中记录 `car_box`、`plate_box`、`anchor_distance`、`rejected_reason` 和 `motion_ratio_in_box`；验证：单测或集成测试断言拒绝原因覆盖 `outside_vehicle`、`edge_clipped`、`too_small` 和 `motion`。

## 4. 事件车牌证据

- [x] 4.1 在 `myVision/track/tracked_object.py` 增加 `plate_evidence` 字典，包含 `recognized_license_plate`、`recognized_license_plate_score`、`plate_frame_time`、`plate_box`、`plate_conflict`、`plate_variants` 和 `plate_crop`；验证：单测断言字段完整性和默认空值。
- [x] 4.2 修改 `TrackedObject.to_dict()`，事件车牌从 `plate_evidence` 返回，不再直接使用最新的 `obj_data["recognized_license_plate"]`；验证：单测模拟 `obj_data` 和 `plate_evidence` 车牌不同，断言 `to_dict()` 返回 `plate_evidence` 的值。
- [x] 4.3 修改 `myVision/events/maintainer.py` 的 `handle_object_detection`，完整证据一次性写入 `event.data`，缺失帧时间或车牌框时拒绝写入并记录警告；验证：单测覆盖完整证据、部分证据和空证据三种更新。
- [x] 4.4 计算 `plate_source`：`abs(plate_frame_time - snapshot_frame_time) <= 0.5` 为 `snapshot`，否则为 `best_observation`；验证：单测覆盖同帧、相差 0.2 秒、相差 0.5 秒和相差 2 秒。
- [x] 4.5 选择最佳车牌观测作为 `plate_frame_time` 和 `plate_box` 来源，优先完整、未贴边、高置信度和大面积观测；验证：单测覆盖多个观测排序和贴边观测排除。
- [x] 4.6 在 `myVision/util/object.py` 或合适的公共模块新增 `normalize_box`，在事件写入、缩略图选择和快照渲染前排序并限制坐标；验证：单测覆盖 `y2 < y1`、`x2 < x1`、坐标越界和宽高小于 1 像素。
- [x] 4.7 为证据持久化增加回归测试，使用 `t30ta9` 和 `h7kulp` 的字段构造反向框和跨帧车牌，断言写入后框有效且车牌帧时间、车牌框、分数来自同一观测；验证：`python3 -u -m unittest myVision.test.test_event_snapshot_consistency` 通过。

## 5. 缩略图和快照选帧

- [x] 5.1 扩展 `myVision/util/image.py` 的 `is_better_thumbnail`，接收当前帧和新帧的车牌观测信息，实现“无车牌帧不得替换有车牌帧”的规则；验证：单测覆盖当前有车牌新帧无车牌、当前无车牌新帧有车牌、两帧都有车牌和两帧都无车牌。
- [x] 5.2 保留车辆可用性例外：当前车牌帧贴边、严重裁切或面积低于最小快照面积时，允许替换为面积大于 1.5 倍的无车牌帧，但车牌证据和车牌裁剪图仍然保留；验证：单测覆盖例外触发和不触发两种情况。
- [x] 5.3 更新 `myVision/track/tracked_object.py` 的 `thumbnail_data`，保存选中帧的车牌观测和 `plate_evidence`，缩略图和 clean snapshot 继续使用同一帧；验证：单测断言 `get_thumbnail` 和 `get_clean_webp` 使用相同 `frame_time`。
- [x] 5.4 修改 `myVision/util/image.py` 的 `get_snapshot_bytes` 和 `myVision/api/media.py` 的快照路径，在裁剪和画框前清洗历史反向框；验证：API 测试用 `y2 < y1` 的事件请求快照，返回 200 且图像尺寸有效。
- [x] 5.5 增加快照选帧集成测试，模拟车辆靠近、车牌先可见后移出画面，断言缩略图和快照选择车牌可见帧，或按例外规则替换后仍能通过车牌裁剪图核验；验证：测试输出包含 `snapshot_frame_time`、`plate_frame_time` 和 `plate_source`。

## 6. 车牌裁剪图与 API

- [x] 6.1 在 `myVision/util/file.py` 增加 `get_event_plate_path`、`get_event_plate_bytes` 和 `delete_event_plate`，路径为 `CLIPS_DIR/{camera}-{event_id}-plate.webp`；验证：单测覆盖存在、不存在、删除成功和删除失败。
- [x] 6.2 在事件结束时从最佳车牌观测写入 `{camera}-{event_id}-plate.webp`，使用原始裁剪、无叠加框、无时间戳、`snapshots.quality` 质量；验证：单测断言文件名、图像内容和无车牌事件不写文件。
- [x] 6.3 在 `myVision/api/media.py` 新增 `GET /api/events/{event_id}/plate.jpg`，支持 `height` 和 `quality`，权限与事件快照一致，没有文件返回 404；验证：API 测试覆盖 200、403、404、无效事件和参数边界。
- [x] 6.4 在 `myVision/api/event.py` 的 `delete_single_event` 和 `myVision/events/cleanup.py` 的过期、删除路径同步清理车牌裁剪图；验证：单测断言删除事件后文件不存在，清理失败只记录警告不阻止数据库删除。
- [x] 6.5 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，不得手工编辑生成文件；验证：`python3 generate_api_auth_spec.py --check` 通过。
- [x] 6.6 增加车牌裁剪图接口和清理的回归测试，覆盖旧事件无车牌文件、事件有车牌但文件缺失、事件删除和批量过期；验证：`python3 -u -m unittest myVision.test.test_event_snapshot_consistency` 通过。

## 7. 前端事件详情

- [x] 7.1 在 `web/src/components/overlay/detail/TrackingDetails.tsx` 的车牌行显示归一化车牌、分数和车牌裁剪图，图片通过 `api/events/{event_id}/plate.jpg` 获取；验证：E2E 断言车牌文本、分数、图片请求和放大交互。
- [x] 7.2 当 `plate_source=best_observation` 或 `plate_frame_time` 与 `snapshot_frame_time` 相差超过 0.5 秒时，显示“车牌识别于 HH:MM:SS”，不得让用户误以为车牌来自当前快照；验证：E2E 用跨帧证据断言时间提示出现。
- [x] 7.3 当 `plate_conflict=true` 时显示冲突提示，说明事件内出现过多辆车牌，并保留已确认车牌；验证：E2E 断言冲突标记、提示文案和车牌文本不跳变。
- [x] 7.4 旧事件没有 `plate_frame_time`、`plate_box` 或 `plate_crop` 时保持现有展示，不显示空图片、破图或多余时间；验证：E2E 用旧事件夹具断言不出现新增区块。
- [x] 7.5 在 `web/public/locales/en/views/events.json` 和 `web/public/locales/zh-CN/views/events.json` 增加文案，使用 `views/events` 命名空间；验证：`npm run i18n:extract` 后 `npm run i18n:extract:ci` 通过，`npm run lint` 通过。
- [x] 7.6 增加事件详情 E2E，覆盖有车牌裁剪图、有车牌但无图、跨帧车牌、冲突车牌和旧事件五种状态；验证：`cd web && npx playwright test --config e2e/playwright.config.ts --grep="plate evidence"` 通过。

## 8. 配置、文档与诊断

- [x] 8.1 更新 `myVision/config/classification.py` 的字段标题和描述，说明 `format` 在归一化后执行、相机级覆盖全局、`min_plate_length` 不替代格式校验；验证：配置编辑器生成的中文和英文文案更新，`python3 generate_config_translations.py` 后 `web/public/locales/en/config/cameras.json` 与源模型一致。
- [x] 8.2 在 LPR 文档中增加中国车牌正则、`min_plate_length: 7`、`known_plates` 字面量和正则示例，以及军牌、使领馆牌、港澳牌的放宽方法；验证：文档中的 YAML 和正则可复制执行并通过配置校验。
- [x] 8.3 实现 `known_plates` 字面量匹配后的车牌规范化，正则匹配只设置 `sub_label` 不改写文本；验证：单测覆盖字面量距离 1、正则匹配、多个已知车牌和 `match_distance=0`。
- [x] 8.4 编写 `enhancement` 白天和夜间 A/B 文档，给出 0、3、5、8 的对比步骤、样本要求、指标和回滚方法；验证：文档命令可执行，明确 car1 白天建议先测 0 到 3。
- [x] 8.5 扩展 `debug_save_plates`，同时保存原始裁剪 `_raw` 和增强后 OCR 输入 `_ocr`，日志记录原始文本、归一化文本、拒绝原因和聚类选择原因；验证：调试样本目录出现两类文件，日志包含 `selected_plate` 和 `selection_reason`。
- [x] 8.6 更新 LPR 配置文档和准确率诊断说明，解释空间锚点、贴边拒绝、事件锁定和车牌裁剪图字段；验证：文档链接、字段名和 API 路径与实际实现一致。

## 9. 基准与集成验证

- [x] 9.1 用 `debug/car1.mp4` 生成单次播放的 40.52 秒基准片段，不使用 `-stream_loop -1`，标注 8 个真实车牌、可见时间范围、车辆框和车牌框；验证：基准清单覆盖 `京GPL768`、`京BF1144`、`京M76967`、`京B06498`、`京L87802`、`京J27373`、`京KS0537`、`京JZ9445`。
- [x] 9.2 运行修改前基线，记录完全正确率、字符错误率、车牌与车辆关联正确率、快照车牌可见率、每车牌变体数、事件时长和反向框数量；验证：基线数字与当前数据库统计一致，约 91% 完全正确、`京L87802` 12.5%、`京JZ9445` 67%、57% 事件超过 15 秒、17 个反向框。
- [x] 9.3 运行修改后基准，目标为字符变体低于 1%、存在完整裁剪图时完整车牌正确率接近 100%、背景车牌误挂为 0、事件快照车牌可见或提供车牌裁剪图、新增反向框为 0；验证：输出逐车牌对比表和失败样本清单。
- [x] 9.4 用 car1 白天和 car-night 夜间单次播放片段各跑一轮（本地录像，非实时 RTSP），覆盖车辆停止、车流密集、车牌局部遮挡/反光、逆光和夜间运动模糊；验证：记录 detect 分辨率、车牌像素宽度、enhancement 等级、命中率和误挂数量，结果见 `benchmark/car-night/`。
  - 夜间结果：852x480 @5fps，enhancement 8，真实车牌命中 2/3，事件车牌 2/2 完全正确，误挂 0；未命中为黄色出租车 `浙JDT1337` 的短可见窗口/事件合并。
- [x] 9.5 运行后端检查：`ruff format --check myVision/`、`ruff check myVision/`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision`；验证：全部通过。
- [x] 9.6 运行后端测试：`python3 -u -m myVision.test`；验证：全部通过，新增 LPR 和事件一致性测试包含在分组中。
- [x] 9.7 运行前端检查：`cd web && npm run lint && npm run i18n:extract:ci && npm run e2e:build`；验证：全部通过。
- [x] 9.8 运行前端 E2E：`cd web && npm run e2e`；验证：桌面和移动全部通过，旧事件兼容用例通过。
- [x] 9.9 复查 `git diff`，确认只包含 LPR、事件证据、快照选帧、车牌接口、前端展示、配置、文档和测试，不包含工作区其他改动；验证：变更文件清单与 proposal 的 Impact 一致。

## Workflow follow-up

- 实现完成后运行 `npx --no-install openspec validate "lpr-accuracy-and-snapshot-consistency" --type change` 确认变更仍合法。
- 按项目评审要求完成代码评审后再归档该变更。
- car1 循环视频只用于 UI 和回归演示，最终准确率验收使用单次播放片段或真实相机。
