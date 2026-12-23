# Tasks

## 1. 宿主来源判定与坐标工具

- [x] 1.1 在 `myVision/data_processing/common/target_candidates.py` 增加检测启用判定：人脸要求 `camera.detect.enabled`、`person` 在 `camera.objects.track` 且模型标签映射支持；车辆要求 `camera.detect.enabled`、至少一个 `lp_objects` 标签在 `camera.objects.track` 且模型标签映射支持；验证：`myVision/test/test_target_candidates.py` 覆盖启用、停用、标签缺失、模型不支持标签和两个类型分别判定
- [x] 1.2 在 `target_candidates.py` 增加宿主常量和纯工具函数：从 `config.all_attributes_map` 推导带 `license_plate` 属性的车辆标签，识别 `person` 与车辆宿主类型，解析 `Event.data.box` 和 `Event.data.path_data`，把相对宿主框按采样时刻插值为源图像素框 `[x1, y1, x2, y2]`，路径缺失或越界时回退到快照框并标记近似；验证：覆盖标签推导、`license_plate` 不作为车辆标签、`false_positive` 排除、路径插值、快照回退、画面裁剪和小于 2 像素宿主跳过
- [x] 1.3 在 `target_candidates.py` 实现宿主排序和上限：事件宿主按 `top_score` 降序、宿主面积降序、`start_time` 降序、事件 ID 升序；按需宿主按置信度降序、宿主面积降序、标签升序、检测序号升序；每帧每种宿主最多 6 个；验证：单测覆盖两种来源的排序稳定性、超过上限时保留前 6 个并返回截断标志
- [x] 1.4 在 `target_candidates.py` 实现源图面积到 detect 面积的换算函数，使用 `(detect_w / source_w) * (detect_h / source_h)`，供车牌候选和手动识别共用；验证：单测覆盖同尺寸、放大、缩小和非法尺寸回退，边界值与 `lpr.min_area` 比较结果正确
- [x] 1.5 运行 `python3 -u -m unittest myVision.test.test_target_candidates`；验证：新增和既有候选测试全部通过

## 2. 按需宿主检测

- [x] 2.1 在 `myVision/object_detection/` 增加按需检测 helper，复用 `ModelLifecycleManager` 管理的现有检测器进程和队列：生成唯一连接标识，创建独立输入和输出共享内存，订阅检测结果，提交请求，等待最多 3 秒，结束后释放订阅和共享内存；验证：`myVision/test/test_ondemand_detection.py` 用假队列和假订阅器覆盖提交、结果读取、超时、异常和清理，不遗留共享内存
- [x] 2.2 实现参考帧按需检测预处理：BGR 参考帧按最多 4 个重叠切块送入模型，按 `input_pixel_format` 转换颜色，缩放至模型输入尺寸；把归一化输出 `[y1, x1, y2, x2]` 映射回源图，按宿主标签和相机对象过滤器筛选，再做贪心 NMS；验证：单测覆盖单切块、四切块、重叠去重、坐标映射、标签过滤、对象过滤和 NMS 稳定顺序
- [x] 2.3 在 `myVision/api/media.py` 的目标候选端点接入按需检测：通过 `asyncio.to_thread` 调用同步 helper，按 `config.model_for_camera` 选择模型，模型 `running` 时执行、`starting` 时最多等待 2 秒、其他状态返回 `unavailable`；两个类型都需要回退时只执行一次联合标签检测；验证：HTTP 测试或 helper 测试覆盖 running、starting 超时、stopped、联合标签和单类型回退
- [x] 2.4 实现按需宿主复用和失败映射：参考帧宿主复用到同一请求其他采样帧，非参考帧标记 `approximate: true`；模型不可用、检测失败和 3 秒超时分别写入 `host_errors` 的 `unavailable`、`failed`、`timeout`，不返回部分候选；验证：单测断言参考帧与复用帧的 `approximate` 差异、三种错误值和超时后不返回宿主
- [x] 2.5 运行 `python3 -u -m unittest myVision.test.test_ondemand_detection myVision.test.test_target_candidates`；验证：按需检测和宿主工具测试全部通过

## 3. 目标候选 API 的宿主查询与响应

- [x] 3.1 在 `myVision/api/media.py` 的目标候选端点中只为已启用检测的类型执行一次 `Event` 查询，时间范围覆盖全部采样帧，包含 `end_time` 为空的事件，排除 `false_positive`；查询失败时记录日志，并为该类型写入 `host_errors: "failed"`，不按无宿主处理；验证：HTTP 测试覆盖人脸启用、车辆启用、两者启用时的一次查询、空 `end_time`、误检事件排除、查询异常降级为 `host_errors`
- [x] 3.2 在 `myVision/api/media.py` 为每个采样帧解析宿主来源和宿主框：已启用类型使用事件宿主，已启用但无事件时写入 `no_host_types` 且不触发回退；未启用类型使用参考帧按需宿主；同时计算帧级 `hosts`、`host_sources`、`host_errors`、`no_host_types`、`hosts_truncated`，顶层 `no_host_types` 取参考帧值；验证：HTTP 测试断言事件宿主、按需宿主、`host_sources`、`host_errors`、无宿主、截断标志和顶层字段
- [x] 3.3 扩展 `myVision/embeddings/__init__.py` 的 `EmbeddingsContext.detect_targets` 和帧请求结构，把相机名、源图尺寸、detect 尺寸、宿主列表和宿主来源传入 embeddings 进程，保持现有类型、窗口和超时参数行为不变；验证：单测或集成测试断言请求负载包含宿主、来源和尺寸字段，旧调用缺少宿主时仍可运行
- [x] 3.4 在 `myVision/embeddings/maintainer.py` 的 `_detect_targets` 和 `_candidate_payload` 中接收宿主数据，输出候选级 `host`（含 `source`、可空 `event_id`、`approximate`）和 `verification`，帧级 `hosts`、`host_sources`、`host_errors`、`no_host_types`、`hosts_truncated`、`detection_errors`，并保留现有候选字段；验证：`myVision/test/test_embeddings_target_detection.py` 覆盖事件宿主、按需宿主、空事件标识、新增字段、旧字段兼容和空候选响应
- [x] 3.5 扩展 `myVision/test/http_api/test_http_media.py` 的目标候选测试，覆盖事件宿主、按需宿主回退、已启用但无事件不回退、按需检测不可用、宿主截断、检测失败和参考帧顶层字段；验证：`python3 -u -m unittest myVision.test.http_api.test_http_media` 通过
- [x] 3.6 如候选响应模型或端点签名发生变化，运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`；验证：`python3 generate_api_auth_spec.py --check` 通过

## 4. 宿主内人脸与车牌候选检测

- [x] 4.1 在 `myVision/embeddings/maintainer.py` 对每个人物宿主裁剪运行 `detect_faces`，把检测框和关键点按裁剪偏移映射回源图，只保留中心点在宿主内且至少 80% 面积在宿主内的结果，并从源图构建带 `host` 和 `verification: "host_gated"` 的人脸候选；验证：单测覆盖事件宿主和按需宿主、宿主内人脸保留、宿主外人脸丢弃、跨界人脸面积门槛、关键点坐标映射
- [x] 4.2 对每个车辆宿主复用 `_detect_plate_candidates_for_car`，传入源图、当前车辆宿主、同帧其他车辆宿主和源图尺寸，处理 `rejected_reason` 后继续下一个宿主；通过空间关联后再按换算后的面积检查 `lpr.min_area`，从源图构建带宿主信息的车牌候选；验证：单测覆盖车辆内合法车牌、宿主外车牌丢弃、空间关联拒绝、邻车车牌排除、贴边重试和最小面积拒绝
- [x] 4.3 在 `_detect_targets` 实现无宿主、按需宿主失败、人脸或车牌检测器不可用、宿主裁剪检测异常四种状态的区分：无宿主写入 `no_host_types`，按需宿主失败写入 `host_errors`，检测器缺失写入 `unavailable_types`，宿主裁剪异常写入 `detection_errors`；验证：单测断言四种状态互不混淆，异常不会中断其他宿主
- [x] 4.4 实现每帧 2000ms 宿主检测预算，处理每个宿主前用 `time.monotonic()` 检查，超预算时停止并记录剩余宿主数量，保留已生成候选；验证：单测用可控时钟断言预算内完成、超预算截断、候选与截断状态一致
- [x] 4.5 运行 `python3 -u -m unittest myVision.test.test_embeddings_target_detection myVision.test.test_target_candidates myVision.test.test_ondemand_detection`；验证：宿主门控、按需宿主和坐标映射测试全部通过

## 5. 手动车牌裁剪过滤

- [x] 5.1 修改 `myVision/data_processing/real_time/license_plate.py` 的 `_recognize_plate_crop`，使用 `_process_license_plate` 返回的 `(plates, confidences, areas)` 逐个校验，先调用 `_get_plate_filter_reason` 处理格式和长度，再按可选源图尺寸换算面积并比较 `lpr.min_area`，返回第一个通过的候选；验证：单测覆盖合法车牌、`format` 拒绝、`length` 拒绝、`too_small` 拒绝、多候选跳过失败项和 `no_detection`
- [x] 5.2 在手动识别结果中增加 `reason`、`verification: "manual_unverified"`、`area`、`min_area`、`area_approximate`，缺少源图尺寸时使用裁剪面积并标记近似，同时保持原始 OCR 文本只出现在现有调试日志；验证：单测断言响应字段、拒绝原因优先级和近似标记
- [x] 5.3 在 `myVision/api/classification.py` 的 `POST /lpr/recognize_plate` 增加可选查询参数 `source_width`、`source_height`，非正数或超大值忽略并记录警告，透传到 embeddings 请求；验证：HTTP 测试覆盖合法尺寸、缺省尺寸、非法尺寸和旧客户端请求
- [x] 5.4 扩展 `myVision/api/defs/response/classification_response.py` 的手动车牌响应模型并更新 `docs/static/frigate-api.yaml`；验证：`python3 generate_api_auth_spec.py --check` 通过
- [x] 5.5 更新 `docs/docs/configuration/license_plate_recognition.md`，说明手动车牌识别会应用格式、长度和最小面积过滤，缺少源图尺寸时为近似面积判定；验证：文档示例与当前默认值和接口参数一致
- [x] 5.6 运行 `python3 -u -m unittest myVision.test.http_api.test_http_tracked_targets` 及相关手动 LPR 单测；验证：新增和既有手动车牌测试全部通过

## 6. 前端宿主来源与手动兜底

- [x] 6.1 扩展 `web/src/types/trackedTarget.ts` 的候选、帧和响应类型，加入 `host.source`、`host_sources`、`host_errors`、`hosts`、`no_host_types`、`hosts_truncated`、`detection_errors`，保持旧字段可选兼容；验证：`npm run build` 的 TypeScript 检查通过
- [x] 6.2 修改 `web/src/views/recording/RecordingView.tsx`，从当前活动采样帧读取候选、宿主、宿主来源、无宿主类型和检测错误，避免切换帧后使用上一帧状态，并把源图宽高和候选宿主传入确认对话框；验证：E2E 或组件测试覆盖切换采样帧后候选和宿主同步更新
- [x] 6.3 修改 `web/src/components/overlay/TargetSelectionLayer.tsx`，为候选显示宿主类型、标签、事件 ID 和按需检测来源，宿主框近似时显示近似标记，候选不显示为已识别身份；验证：E2E 断言事件宿主、按需宿主、近似标记可见
- [x] 6.4 在 `TargetSelectionLayer` 区分无宿主、按需人/车检测失败和人脸/车牌检测失败：当前帧 `no_host_types` 显示“未检测到人物”或“未检测到车辆”，`host_errors` 显示“人/车检测失败”，`detection_errors` 或 `unavailable_types` 显示“人脸/车牌检测失败”，按严重程度决定优先级，所有情况都保留手动框选；验证：E2E 覆盖无宿主、按需检测失败、人脸/车牌检测失败、多状态优先级和手动兜底
- [x] 6.5 修改 `web/src/components/trackedTargets/TargetCaptureDialog.tsx`，接收 `sourceWidth`、`sourceHeight` 和可选 `candidateHost`，车牌识别请求带上源图尺寸，候选来源显示“车辆宿主已确认”，手动框选显示“未验证车辆宿主”；验证：E2E 断言车牌请求参数、两种验证文案和手动目标仍可创建
- [x] 6.6 在 `web/public/locales/en/views/trackedTargets.json` 增加宿主、宿主来源、无宿主、人/车检测失败、人脸/车牌检测失败、近似框、手动未验证和拒绝原因文案，并运行 `npm run i18n:extract`；验证：`npm run i18n:extract:ci` 通过
- [x] 6.7 更新 `web/e2e/specs/target-selection.spec.ts` 的候选响应 mock 和断言，覆盖事件宿主、按需宿主、无宿主、按需检测失败、人脸/车牌检测失败、旧响应兼容和车牌识别参数；验证：`npx playwright test --config e2e/playwright.config.ts e2e/specs/target-selection.spec.ts` 通过
- [x] 6.8 更新 `docs/docs/usage/tracked-targets.md`，说明宿主来源取决于相机目标检测配置、未启用时按需检测人物或车辆、已启用但无事件不回退、无宿主和检测失败时使用手动框选、手动车牌结果标记为未验证宿主；验证：文档步骤与界面文案一致

## 7. 集成验证

- [x] 7.1 运行 `ruff format --check myVision/`、`ruff check myVision/` 和 `python3 -u -m mypy --config-file myVision/mypy.ini myVision`；验证：全部通过
- [x] 7.2 运行 `python3 -u -m myVision.test`；验证：后端全量测试通过，记录组数和耗时
- [x] 7.3 运行 `npm run lint`、`npm run build`、`npm run i18n:extract:ci` 和 `npm run e2e:build && npm run e2e`；验证：前端检查、构建和 E2E 全部通过
- [x] 7.4 运行 `python3 generate_api_auth_spec.py --check` 和 `npx --no-install openspec validate target-candidate-semantic-gating --type change --strict`；验证：OpenAPI 与 OpenSpec 校验均通过
- [x] 7.5 在本地开发栈分别用启用和停用人物/车辆检测的相机录像走通暂停、事件宿主展示、按需宿主展示、车牌候选识别、已启用但无事件不回退、按需检测失败、无宿主手动框选和检测失败回退；验证：记录宿主来源、宿主标签、候选数量、拒绝原因、按需检测耗时和端到端耗时，页面无控制台错误

## Workflow follow-up

- 实现和验证完成前不要归档本变更。
- 归档前等待用户明确请求，并先与待归档的 `face-plate-target-accuracy` 对齐“所有候选”指通过宿主门控的候选这一措辞。
