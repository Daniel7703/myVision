# Tasks

## 1. 配置模型与处理器注册

- [x] 1.1 在 `myVision/config/camera/review.py` 新增 `FastTriageConfig`，包含 `enabled`、`enabled_in_config`、`required_zones`、`cooldown` 和 `notify`，实现默认值、0 到 3600 的范围约束以及单字符串到列表的归一化；验证：配置单元测试覆盖默认值、字符串输入和非法值
- [x] 1.2 在 `GenAIReviewConfig` 增加 `fast_triage` 嵌套字段并导出新模型，保证全局配置和相机覆盖都能解析；验证：加载包含全局默认值和相机覆盖值的配置后，字段值符合预期
- [x] 1.3 更新 `myVision/embeddings/maintainer.py` 的 `_sync_genai_processors()`，在完整摘要关闭但快速研判启用时也创建 `ReviewDescriptionProcessor`，并避免重复创建；验证：处理器同步测试覆盖仅快速研判启用、完整摘要启用和两者都关闭
- [x] 1.4 新增配置测试，覆盖 `required_zones` 的空列表、单字符串、列表、空字符串拒绝，`cooldown` 的边界以及 `notify` 默认关闭；验证：新增测试文件全部通过
- [x] 1.5 在 `docs/docs/configuration/genai/review_summaries.md` 增加 `review.genai.fast_triage` 字段说明和默认值，链接到后续使用说明；验证：字段名、默认值和配置键与 Pydantic 模型一致

## 2. Review 人物状态

- [x] 2.1 在 `myVision/review/maintainer.py` 的 `PendingReviewSegment` 增加 `person_count` 和 `person_zones`，在 `update_frame()` 中从 active objects 计算并去重排序；验证：人物数量、人物区域和空对象列表的单元测试通过
- [x] 2.2 把 `person_count` 和 `person_zones` 加入 `get_data()`，并确认分类状态更新使用 `objects=[]` 时保留上一帧人物状态；验证：Review 数据序列化和分类状态更新测试通过
- [x] 2.3 新增 Review 人物状态测试，覆盖单人、多人、多个区域、对象离开和分类状态更新；验证：新增测试文件和现有 `myVision/test/test_review_flow.py` 通过

## 3. GenAI 输出契约与超时

- [x] 3.1 新增 `FastBehaviorFinding` 和 `FastTriageOutput` Pydantic 模型，限制三类行为必须出现、置信度在 0 到 1、依据和摘要非空，并禁止额外字段；验证：模型校验测试覆盖合法 JSON、缺字段、越界置信度和额外字段
- [x] 3.2 在 `myVision/genai/prompts.py` 新增快速研判 prompt 和严格 JSON response format，明确只根据可见证据、输出“可能发生，需要人工复核”、不得写已确认或身份判断；验证：prompt 和 schema 单元测试断言三类行为、时间顺序和文案约束
- [x] 3.3 在 `myVision/genai/__init__.py` 新增 `generate_fast_behavior_triage()`，调用 descriptions 模型并用严格模型解析，解析失败整体失败，不使用 `model_construct` 软保留；验证：客户端测试覆盖成功解析、空响应、非法 JSON 和矛盾输出
- [x] 3.4 给 `_send()` 增加可选 `timeout` 参数，并更新 OpenAI、llama.cpp、Ollama、Gemini provider，使支持 per-request 超时的实现应用该值，默认 `None` 保持现有行为；验证：provider 测试确认默认调用不变且快速调用传入超时
- [x] 3.5 新增 GenAI 测试，覆盖 prompt 输出、schema 校验、超时参数传递和失败响应，不修改现有完整摘要测试；验证：`myVision/test/test_genai_prompts.py`、`myVision/test/test_genai_providers.py` 及新增测试通过

## 4. 触发、帧读取与协调

- [x] 4.1 实现快速研判触发 helper，按 `person_count`、`person_zones`、`required_zones` 和两人条件判断，默认关闭和区域为空的行为符合规格；验证：测试覆盖区域命中、区域不命中、两人、无人物和关闭状态
- [x] 4.2 实现独立的 preview 帧读取 helper，只扫描 `CACHE_DIR/preview_frames` 中 Review 开始时间之后的帧，按时间排序并取最近 4 到 6 张，不调用录像抽帧；验证：测试覆盖 0 张、3 张、4 张、6 张和多于 6 张
- [x] 4.3 在 `ReviewDescriptionProcessor` 增加快速研判状态和锁，包括 in-flight、seen、last start、review token 和最多 2 个 worker 的线程池；验证：并发测试证明同一相机不会启动第二个请求，同一 Review 只保留一个结果
- [x] 4.4 实现后台协调流程：最多等待 4 秒收集帧，帧不足写 `skipped`，模型调用受 12 秒总预算和 `min(8.0, 剩余预算)` 约束，超时写 `timeout` 并丢弃迟到结果；验证：测试使用可控时钟或 mock 覆盖等待、成功、超时和迟到丢弃
- [x] 4.5 在 `process_data()` 的现有 early return 之前接入快速研判，独立判断快速配置和 descriptions 模型；无模型写 `unavailable`，模型异常写 `failed`，不阻塞 `end` 的完整摘要；验证：测试覆盖 `genai.enabled` 关闭、模型缺失、快速失败和完整摘要仍启动
- [x] 4.6 新增触发和帧读取测试，覆盖区域限制、两人近似、等待窗口不足、没有 preview 帧、非法文件名和 recordings 不可用；验证：新增测试全部通过，且没有调用 `get_recording_frames()`
- [x] 4.7 新增协调流程测试，覆盖冷却窗口、失败后重试、同一 Review 重复 update、非法模型输出和 `needs_review` 后端计算；验证：新增测试全部通过

## 5. 结果存储与跨进程同步

- [x] 5.1 在 `myVision/comms/` 增加快速研判的 review 数据 topic 和常量，复用现有 `ReviewDataPublisher`/`ReviewDataSubscriber` 生命周期；验证：topic 名称和订阅初始化测试通过
- [x] 5.2 在 `myVision/comms/dispatcher.py` 增加 `UPDATE_REVIEW_FAST_TRIAGE` 处理，读取最新 Review 并只合并 `data.fast_triage`，保留 `metadata`、对象、区域和其他字段；验证：测试构造带完整摘要和区域的 Review，合并后所有原字段保持不变
- [x] 5.3 让快速研判更新通过 `reviews` 发布 `type: "fast_triage"`，包含 `before` 和 `after`，并保证 Review 结束后到达的结果不会重新打开 Review；验证：dispatcher 测试断言消息类型、数据内容和结束时间不变
- [x] 5.4 在 `myVision/review/maintainer.py` 订阅快速研判 topic，对 active segment 设置字段并重发一次普通 update，使后续整块 upsert 不丢字段；验证：模拟 dispatcher 写入后 maintainer 再更新，最终 `fast_triage` 仍存在
- [x] 5.5 在 `ReviewDescriptionProcessor` 接入结果写入：发送 `UPDATE_REVIEW_FAST_TRIAGE` 并通过 `ReviewDataPublisher("fast_triage")` 通知 maintainer，失败状态也按同样路径保存；验证：测试断言两种通道都收到同一结果，失败状态不包含部分 `behaviors`
- [x] 5.6 新增存储与同步测试，覆盖 active Review、已结束 Review、并发完整摘要更新、连续普通 update 和重复快速结果；验证：新增测试全部通过

## 6. 通知

- [x] 6.1 在 `myVision/comms/webpush.py` 增加 `fast_triage` 分支，只在相机开启 `notify`、severity 为 alert、状态 success 且 `needs_review` 为真时发送，链接到 `/review?id=<id>`；验证：WebPush 测试覆盖所有条件组合
- [x] 6.2 增加每个 Review 一次的通知去重，并把 `fast_triage` 纳入 `ended` 判定，复用现有通知开关、冷却和 watchlist 跳过逻辑；验证：重复广播同一结果只产生一条通知，冷却和 watchlist 测试通过
- [x] 6.3 为通知标题、正文和状态文案增加“Possible ... needs review”表达，不出现 confirmed 或已确认措辞；验证：通知内容测试断言包含可能性和复核提示，不包含确认性文案

## 7. 前端展示

- [x] 7.1 在 `web/src/types/review.ts` 增加 `FastTriageStatus`、`FastBehaviorFinding`、`FastTriageResult` 和 `ReviewData.fast_triage`；验证：TypeScript 编译通过
- [x] 7.2 新增 `FastTriageChip` 和详情对话框，展示 success、timeout、failed、unavailable、skipped 状态，成功时展示三类行为、置信度和依据，并明确“可能发生，需要人工复核”；验证：组件测试覆盖各状态和长文本
- [x] 7.3 在 `ReviewCard.tsx` 和 `timeline/DetailStream.tsx` 接入快速研判入口，与现有 `GenAISummaryChip` 分开渲染，不影响 `PreviewThumbnailPlayer` 的 `potential_threat_level` 语义；验证：组件测试和现有 Review 展示测试通过
- [x] 7.4 为快速研判展示添加 `views/review` 英文文案，并运行 i18n 提取；验证：`npm run i18n:extract` 后文案键存在，`npm run i18n:extract:ci` 通过
- [x] 7.5 新增 E2E 覆盖成功且需要复核、成功但无行为、超时、失败、不可用和跳过状态，并断言不显示已确认身份或改变 severity；验证：目标 E2E spec 在 desktop 项目通过

## 8. 配置界面

- [x] 8.1 在 `web/src/components/config-form/section-configs/review.ts` 增加 `genai.fast_triage` 的字段顺序、隐藏字段、字段文档和 no-descriptions 警告；验证：配置表单渲染测试和 lint 通过
- [x] 8.2 扩展 `CameraReviewClassification.tsx`，在相机级增加快速研判区域选择，选项来自 `cameraConfig.zones`，关闭限制或清空时写入空列表；验证：组件测试覆盖选择、取消和空列表
- [x] 8.3 为配置字段和自定义组件添加 i18n 文案，运行 `python3 generate_config_translations.py` 和 `npm run i18n:extract`，不手改生成的配置 JSON；验证：生成文件包含新字段，`npm run i18n:extract:ci` 通过
- [x] 8.4 新增配置 E2E，覆盖默认关闭、空区域、冷却越界、无 descriptions 模型警告、通知说明和保存；验证：配置 E2E spec 通过，保存后的值与表单一致

## 9. 文档

- [x] 9.1 在 `docs/docs/configuration/genai/review_summaries.md` 增加快速行为研判章节，说明触发条件、4 到 6 张 preview 帧、12 秒预算、状态、通知条件和默认关闭；验证：字段与行为和 specs/design 一致
- [x] 9.2 在 `docs/docs/configuration/review.md` 和 `docs/docs/configuration/notifications.md` 补充快速研判配置入口、提醒不创建新告警以及仅 alert 且需要复核时通知；验证：文档中的配置键和默认值与代码一致
- [x] 9.3 增加限制与成本说明，明确 180p/1fps 的限制、两人条件不包含距离、结果只代表可能性、需要人工复核以及保留完整摘要；验证：文档明确写出这些边界
- [x] 9.4 在 `docs/` 执行文档构建（必要时先安装依赖），确认新增页面和链接可构建；验证：`npm run build` 通过，无断链或 MDX 错误

## 10. 集成验证

- [x] 10.1 运行后端全量测试 `python3 -u -m myVision.test`；验证：所有测试组通过并记录组数和耗时
- [x] 10.2 在 `web/` 运行 `npm run lint`、`npm run build` 和 `npm run i18n:extract:ci`；验证：三项全部通过
- [x] 10.3 运行 `npm run e2e:build && npm run e2e`；验证：Playwright desktop 和 mobile 全部通过，或所有跳过项都有明确原因
- [x] 10.4 运行 `python3 generate_api_auth_spec.py --check`、`npx --no-install openspec validate genai-behavior-fast-triage --type change --strict` 和 `git diff --check`；验证：全部通过
- [x] 10.5 在本地开发栈用现有 descriptions 模型启用一个相机，验证早期触发、预览帧、成功或超时状态、通知条件、severity 不变以及完整摘要仍生成；验证：记录相机、状态、耗时、通知结果和控制台错误，必要时用 mock 补充成功样本

## Workflow follow-up

- 实现和验证完成后先审查变更，再决定是否归档。
- 归档后确认主规格同步，并运行 `openspec validate --specs`。
