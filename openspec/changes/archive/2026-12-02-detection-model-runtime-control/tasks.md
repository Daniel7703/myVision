# Tasks

## 1. 后端进程生命周期基础

- [x] 1.1 为 `ObjectDetectProcess` 增加 `local_stop_event`、`ready_event`、`state` 和 `start: bool = True` 构造参数，验证 `myVision/test/test_detector_restart.py` 仍通过并新增 stopped 初始状态用例
- [x] 1.2 修改 `DetectorRunner` 和 `AsyncDetectorRunner`，让主循环、`_detect_worker`、`_result_worker` 同时检查全局与局部停止事件，验证单测覆盖两类 runner 的局部停止
- [x] 1.3 在同步和异步 runner 完成模型初始化、输出共享内存挂接后设置 `ready_event`，验证单测覆盖成功 ready 和初始化异常不 ready
- [x] 1.4 修改 `ObjectDetectProcess.stop()`，使用局部停止事件、共享 5 秒截止时间和强制 kill，验证停止耗时上限和多进程停止测试
- [x] 1.5 修改 `start_or_restart()` 和新增 `_spawn()`，启动前清空 local stop/ready 事件，停止后清零 `avg_inference_speed` 和 `detection_start`，验证重启后统计值从 0 开始

## 2. 生命周期管理器与相机暂停

- [x] 2.1 新增 `myVision/object_detection/lifecycle.py`，实现 `ModelLifecycleManager` 的按 scene 分组、状态机、幂等、冲突和 generation 机制，验证单测覆盖所有合法与非法状态转换
- [x] 2.2 实现 `stop_model()`：设置暂停、停止全部 detector、drain 队列、写入持久化、返回 affected cameras，验证多设备原子停止和队列清空测试
- [x] 2.3 实现 `start_model()`：清空队列、重建进程、等待全部 ready、成功恢复、失败回滚和 error 状态，验证成功、超时、进程退出和部分失败测试
- [x] 2.4 在 `FrigateApp` 创建 `model_paused` 共享字典，并传给 `CameraMaintainer`、`CameraTracker` 和 `process_frames`，验证相机进程能读取跨进程暂停状态
- [x] 2.5 在 `process_frames()` 增加模型暂停分支，复用空检测分支、保留运动检测、把 `detection_fps` 置 0，验证暂停时不再调用 `object_detector.detect()` 且恢复后重新检测
- [x] 2.6 在 `start_detectors()` 中创建管理器并初始化 running/stopped 状态，在 `start_camera_processor()` 前完成暂停字典初始化，验证启动顺序和状态一致性

## 3. 停止状态持久化

- [x] 3.1 新增 `ModelRuntimeStatePersistence`，实现 `.model_runtime_state.json` 的读取、写入、FileLock、原子替换和损坏文件容错，验证写入成功、并发锁和损坏 JSON 用例
- [x] 3.2 实现模型配置指纹：`model_dump(mode="json", exclude={"scene"})` 的稳定 JSON 哈希，验证路径、devices、输入参数变化会产生不同指纹
- [x] 3.3 在 `start_detectors()` 恢复 stopped 状态：只应用 scene 存在且指纹匹配的条目，创建 `ObjectDetectProcess(start=False)` 并设置相机暂停，验证重启恢复和 stale 条目清理
- [x] 3.4 在 Stop 成功时写入 stopped 条目，在 Start 开始时清除条目，持久化失败返回 `persisted: false`，验证停止、启动、失败和重启组合场景
- [x] 3.5 确认配置变更或 profile 切换导致指纹不匹配时旧停止状态失效，验证修改 path 或 devices 后重启会正常启动模型

## 4. watchdog、stats 与启动集成

- [x] 4.1 修改 `FrigateWatchdog`，只对 `running` detector 执行存活和卡死检查，验证 stopped/starting/stopping/error 不会触发 `restart_frigate()`
- [x] 4.2 修改 `get_detector_stats()`，增加 `state`，非 running 时 pid 为空、速度 0、detection_start 0，验证 stats 单测覆盖 running 和 stopped
- [x] 4.3 修改 `create_fastapi_app()` 接收 `model_lifecycle` 并设置 `app.model_lifecycle`，验证 app 装配测试和 `/config` 读取不受影响
- [x] 4.4 修改 `FrigateApp.stop()`，确保关闭时通过局部停止事件优雅停止所有 detector，验证 shutdown 不会等待全局 30 秒超时
- [x] 4.5 增加生命周期日志，记录 scene、状态转换和失败原因，验证日志不包含模型文件内容或敏感信息

## 5. 生命周期 API

- [x] 5.1 新增 `POST /models/{scene}/start` 和 `POST /models/{scene}/stop`，使用 `require_role(["admin"])`，验证非管理员返回 403
- [x] 5.2 实现 scene 存在性校验、404、转换中 409、同状态幂等和通用错误响应，验证 API 测试覆盖所有分支
- [x] 5.3 计算并返回 `affected_cameras`，Stop 返回 `persisted`，验证 default 模型、多相机和零相机场景
- [x] 5.4 将管理器接入 FastAPI app，验证 start 立即返回 starting、stop 同步返回 stopped
- [x] 5.5 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，并用 `python3 generate_api_auth_spec.py --check` 验证

## 6. 前端模型目录与确认弹窗

- [x] 6.1 扩展 `web/src/types/detectionModels.ts` 和 `web/src/api/detectionModels.ts`，增加运行时状态类型、start/stop 客户端和响应类型，验证类型检查
- [x] 6.2 修改 `detection-models/utils.ts`，让 `DetectionModelCatalogRow` 包含 `state`，聚合多 detector 状态，非 running 时不返回速度，验证状态聚合单测
- [x] 6.3 修改 `ModelCatalogTable.tsx`，为已配置模型增加 Start/Stop、过渡禁用、状态 badge 和速度不可用显示，验证各状态的渲染
- [x] 6.4 新增 `StopModelDialog.tsx`，列出受影响相机、说明暂停检测和建议重新分配，支持 default 模型提示，验证确认和取消行为
- [x] 6.5 修改 `DetectionModelsView.tsx`，接入 start/stop、Stop 确认、toast、`mutateStats()` 和过渡状态 2 秒轮询，验证成功、409、500 和启动失败路径
- [x] 6.6 在 `web/public/locales/en/views/settings.json` 和 `zh-CN/views/settings.json` 补全所有新文案，运行 `npm run i18n:extract:ci` 验证 locale 同步

## 7. 测试、文档与端到端验证

- [x] 7.1 增加后端生命周期单测：停止、启动、多设备、超时、回滚、幂等、冲突和相机暂停，验证目标测试全部通过
- [x] 7.2 增加持久化单测：指纹匹配、指纹不匹配、损坏文件、并发写入和 stale 清理，验证文件权限和原子性
- [x] 7.3 增加 watchdog、stats、API 权限和相机暂停分支测试，验证停止模型不会触发 Frigate 重启
- [x] 7.4 更新 `docs/docs/configuration/object_detectors.md`，说明 Start/Stop、相机暂停与恢复、跨重启持久化、配置变化失效和故障重试
- [x] 7.5 更新前端 E2E，覆盖 Start/Stop 按钮、Stop 确认弹窗、受影响相机列表、状态 badge 和 Advanced 视图不受影响
- [x] 7.6 运行后端 `uvx ruff format --check myVision/`、`uvx ruff check myVision/`、`python3 -u -m myVision.test` 和目标 mypy，验证全部通过
- [x] 7.7 运行前端 `npm run lint`、`npm run build`、`npm run i18n:extract:ci`，验证全部通过
- [x] 7.8 做人工冒烟：停止被多相机引用的 default 模型，确认相机暂停且无 5 秒推理等待；启动后确认恢复；在 stopped 状态重启 Frigate，确认仍停止；修改模型 path 后重启，确认旧停止状态失效

## Workflow follow-up

- 在项目 review 通过后归档该 change，并确认主 spec `openspec/specs/detection-model-manager/spec.md` 与 `docs/static/frigate-api.yaml` 已同步。
