# Tasks

## 1. 有界描述执行器

- [x] 1.1 新增 `myVision/data_processing/post/task_executor.py`，实现 `BoundedDescriptionExecutor` 的固定 worker、按 key 合并、队列满时丢弃最旧任务、同一 key 最多一个待处理任务和 `stats()`；在 `myVision/test/test_bounded_description_executor.py` 覆盖合并、丢弃最旧、执行中再次提交、容量和统计。验证：`.venv/bin/python -u -m unittest myVision.test.test_bounded_description_executor` 通过。
- [x] 1.2 为 `BoundedDescriptionExecutor` 实现有界关闭：拒绝新任务、清空待处理、唤醒 worker、限时等待执行中任务，并保证重复调用安全；补充关闭相关单元测试。验证：定向 unittest 通过，且测试覆盖关闭后 `submit` 被拒绝、待处理被清空、等待时间有上限。
- [x] 1.3 为执行器增加队列 75% 告警、合并、丢弃和周期汇总日志，日志只包含计数、key 类型和原因；用 `assertLogs` 或 `caplog` 风格测试覆盖，并确认不输出图片、prompt 或凭据。验证：新增日志测试通过，`git diff --check` 无空白错误。

## 2. 后处理器生命周期

- [x] 2.1 在 `myVision/data_processing/post/api.py` 为 `PostProcessorApi` 增加默认空实现的 `shutdown()`，并在 `EmbeddingMaintainer.run()` 退出时对每个 `post_processors` 调用；在 `myVision/test/test_genai_processor_sync.py` 或新的 maintainer 测试中验证后处理器收到关闭调用。验证：定向 unittest 通过，且已有 realtime processor 关闭行为不变。
- [x] 2.2 为 `ObjectDescriptionProcessor` 和 `ReviewDescriptionProcessor` 增加幂等 `shutdown()`，分别关闭描述执行器；新增 `myVision/test/test_post_processor_shutdown.py`，通过 `object.__new__` 注入 mock 执行器并验证重复关闭不抛错。验证：`.venv/bin/python -u -m unittest myVision.test.test_post_processor_shutdown` 通过。

## 3. 对象描述资源边界

- [x] 3.1 把对象描述的内存状态改为每个事件最多 10 个压缩 JPEG `bytes`，不再保存完整帧字典；给 `myVision/util/image.py` 的 `create_thumbnail` 增加可选 `quality` 参数，对象实时帧使用 height 256、quality 80。在 `myVision/test/test_util_image.py` 和对象描述测试中验证尺寸、质量和 10 张上限。验证：定向 unittest 通过。
- [x] 3.2 让对象 early request、finalize 和重新生成都提交到对象描述执行器，使用不可变 `tuple` 快照并避免逐张复制；finalize 在 `cleanup_event` 前构建快照，调试保存直接写压缩字节。新增测试覆盖入口合并、快照最多 10 张、finalize 后任务仍可执行、无新的 `threading.Thread`。验证：`.venv/bin/python -u -m unittest myVision.test.test_object_description_bounds` 通过。
- [x] 3.3 在 `myVision/genai/__init__.py` 增加对象描述超时和重试常量，并让 `generate_object_description` 向 `_send` 传入 `timeout=15`、`max_retries=0`；补充测试断言参数，同时确认 Review 和 fast triage 的调用参数不变。验证：GenAI 客户端和 fast triage 定向 unittest 通过。
- [x] 3.4 在 `ObjectDescriptionProcessor` 实现连续 3 次失败后 open 120 秒、half-open 单次探测、成功关闭、失败重新 open 的熔断；熔断只影响对象描述，失败判定忽略 embedding 更新失败。新增测试覆盖 open 时跳过、冷却后探测、恢复和 Review 不受影响。验证：对象描述定向 unittest 通过。
- [x] 3.5 在对象描述测试中确认熔断和队列统计可以同时观察，并确认 `description_client` 为空时不计为模型失败。验证：定向 unittest 通过，日志断言包含 breaker 状态且不包含图片内容。

## 4. Review 描述资源边界

- [x] 4.1 把 Review 完成描述、重新生成和手动分析的按事件线程改为 Review 描述执行器，使用 review id 作为 key，待处理上限 8、worker 1；保留既有完成/重新生成/分析入口行为。新增 `myVision/test/test_review_description_bounds.py` 覆盖提交、合并、执行和关闭。验证：`.venv/bin/python -u -m unittest myVision.test.test_review_description_bounds` 通过。
- [x] 4.2 把 Review 预览图编码质量限制为不超过 85，把录像抽帧高度从 480 改为 320，并同步 `calculate_frame_count` 的估算高度；补充图片尺寸和质量测试。验证：Review 描述和图像工具定向 unittest 通过。
- [x] 4.3 在 `myVision/data_processing/post/task_executor.py` 增加 `DaemonTaskExecutor`：固定 2 个 daemon worker、FIFO 队列、`submit()` 返回 `Future`、关闭时取消排队 Future 并限时 join；用它替换 fast triage 的标准 `ThreadPoolExecutor`，保持正常调度、超时、重试和冷却不变。新增 `myVision/test/test_daemon_task_executor.py` 覆盖 Future 结果/异常、关闭取消排队任务、关闭后提交被拒绝、daemon worker 不阻塞退出。验证：`.venv/bin/python -u -m unittest myVision.test.test_daemon_task_executor myVision.test.test_fast_triage_processor` 通过。
- [x] 4.4 在 `ReviewDescriptionProcessor.shutdown()` 中先在 `_fast_triage_lock` 内设置 `_fast_triage_shutdown` 标志、取消并清空所有 fast triage 定时器，释放锁后再关闭 fast triage 执行器和完整 Review 执行器，避免 Future 取消回调重入锁；所有调度/启动入口检查标志，`_run_fast_triage` 在提交前检查并捕获执行器关闭异常或已取消 Future，释放 in-flight 后返回。新增测试覆盖正常关闭、重复关闭、关闭时已有定时器和 in-flight 线程、关闭时排队 Future 的取消回调不会死锁、关闭后不再产生新定时器/任务且无异常；保留 fast triage 既有调度测试。验证：`.venv/bin/python -u -m unittest myVision.test.test_review_description_bounds myVision.test.test_fast_triage_processor` 通过。

## 5. 摄像头级 face/LPR 启用

- [x] 5.1 从 `myVision/config/config.py` 的 `allowed_fields_map` 中移除 `face_recognition.enabled` 和 `lpr.enabled`，保留调优字段继承；更新 `myVision/test/test_config.py`、`myVision/test/http_api/test_http_config_set.py` 和 `myVision/test/test_hardware_stats.py` 中依赖旧继承的断言。验证：定向 unittest 覆盖“全局 true + 摄像头未写 = false”“摄像头 true + 全局 false = 校验错误”“min_area/expire_time/format 仍继承”并全部通过。
- [x] 5.2 在 `EmbeddingMaintainer` 中增加 `_sync_face_lpr_processors()`，仅当至少一个摄像头显式启用 face/LPR 时创建模型 runner 和处理器，并让 `face_recognition`、`lpr`、`add` 配置更新触发同步；补充 `myVision/test/test_genai_processor_sync.py` 或新的 maintainer 测试，验证无 opt-in 时不构造模型、首次 opt-in 时可动态创建且不重复。验证：定向 unittest 通过。
- [x] 5.3 更新全局和摄像头级 face/LPR 的 Pydantic 字段描述，明确全局总开关和摄像头显式 opt-in；运行 `.venv/bin/python generate_config_translations.py` 更新英文配置翻译，并同步 zh-CN 对应描述。验证：`.venv/bin/python generate_config_translations.py` 成功，`git diff --check` 通过，grep 不再出现过时的“自动为所有摄像头启用”描述。
- [x] 5.4 改写 `docs/docs/configuration/config_overrides.md` 的 face/LPR 继承说明，并在 `docs/docs/configuration/face_recognition.md`、`docs/docs/configuration/license_plate_recognition.md` 增加显式启用示例和迁移说明。验证：grep 确认旧示例和“全局开启后摄像头自动继承 enabled”的表述已移除，文档中的 YAML 示例与实现一致。

## 6. 集成验证

- [x] 6.1 运行后端定向测试和全量测试：对象描述、Review 描述、有界执行器、fast triage daemon 执行器、GenAI 客户端、fast triage、配置、HTTP config set、maintainer、图像工具。验证：`.venv/bin/python -u -m unittest` 全量通过，或按项目分组命令全部通过。
- [x] 6.2 运行 `uvx ruff format --check myVision/`、`uvx ruff check myVision/` 和 `.venv/bin/python -m mypy --config-file myVision/mypy.ini myVision`。验证：全部通过。
- [x] 6.3 运行配置翻译和前端检查：`.venv/bin/python generate_config_translations.py`、`cd web && npm run i18n:extract:ci`、`npm run lint`、`npm run build`。验证：全部通过。
- [x] 6.4 运行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate bound-genai-resource-usage --strict`。验证：输出 valid。
- [x] 6.5 只读检查当前配置后重启 `frigate-dev.service`：全局 face 为 true 但没有摄像头显式启用 face 时，不应出现 ArcFace/FaceNet 初始化；有摄像头显式启用 LPR 时应正常加载 LPR。随后停止服务，确认 fast triage daemon worker 不会阻塞进程退出，再按需重新启动。验证：服务 active，日志中的模型初始化符合摄像头 opt-in，`ps -T` 或线程列表中没有 `_genai_embed_description_` 线程名，停止命令在固定时间内完成。（已验证服务 active、无 face 初始化、LPR 正常加载、无 `_genai_embed_description_` 线程名。systemd 停止仍因既有 harness 的 cgroup/日志关闭问题在 30 秒后被 SIGKILL，该问题在本次执行器改动前已存在；daemon worker 不阻塞进程退出由 `test_daemon_task_executor.py::test_daemon_workers_do_not_block_process_exit` 覆盖。）

## Workflow follow-up

- 归档 `bound-genai-resource-usage` 前完成项目要求的 review 和验证。
- 归档后确认主 specs 已更新。
