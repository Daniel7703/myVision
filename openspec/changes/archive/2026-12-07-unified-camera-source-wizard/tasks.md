# Tasks

## 1. 本地视频探测音频元数据

- [x] 1.1 扩展 `myVision/api/local_video.py` 的 `probe_local_video()`，返回向后兼容的 `audio` 字段（`has_audio`、`codec`、`sample_rate`、`channel_layout`、`channels`），无音频时返回显式空状态；在 `myVision/test/test_local_video.py` 增加有音频、无音频和缺失音频字段的单元测试，运行 `python3 -u -m unittest myVision.test.test_local_video` 通过。
- [x] 1.2 更新 `myVision/test/http_api/test_http_local_video.py`，覆盖探测接口返回音频字段和无音频场景，运行 `python3 -u -m unittest myVision.test.http_api.test_http_local_video` 通过。

## 2. 间隙媒体与 concat 播放列表

- [x] 2.1 在本地视频模块实现视频/音频编码器映射和 5 秒黑色间隙生成辅助函数，使用 `request.app.frigate_config.ffmpeg.ffmpeg_path` 调用 FFmpeg，生成到临时目录并用 `ffprobe` 校验视频编码、时长、音频布局；为映射表、有音频/无音频参数和生成失败返回错误增加单元测试，运行 `python3 -u -m unittest myVision.test.test_local_video` 通过。
- [x] 2.2 实现 concat 播放列表写入与路径转义，正确处理空格、单引号、反斜杠和非 ASCII 字符，拒绝含换行或回车的文件名；增加覆盖这些情况的单元测试并验证生成的 `loop.ffconcat` 可被 FFmpeg 解析。
- [x] 2.3 实现 `/config/.local_video_loop/<camera>/` 的临时目录、原子安装和清理辅助函数，确保清理只操作托管目录且源视频路径只读；增加创建失败、部分写入和删除清理的单元测试。
- [x] 2.4 增加使用真实 FFmpeg 的集成测试：生成极小的带音频和不带音频源视频，调用间隙生成与播放列表，验证间隙为 5 秒、视频编码与源一致、音频为静音；测试在 FFmpeg 不可用时明确跳过，在可用时必须通过。

## 3. 本地视频创建、配置与删除集成

- [x] 3.1 更新 `build_camera_config()`，使 `path` 指向生成的 concat 播放列表，`input_args` 为 `-f concat -safe 0 -stream_loop -1 -re`，保留 detect/record 角色和检测尺寸/帧率计算；更新 `myVision/test/test_local_video.py` 断言并运行通过。
- [x] 3.2 调整 `POST /local_videos/cameras` 创建流程：名称冲突检查后依次探测、生成间隙、写入播放列表、写入摄像头配置；任一步失败清理生成物且不写入配置；创建响应增加向后兼容的 `loop_gap_seconds: 5`；在 HTTP 测试中覆盖成功、名称冲突、不支持的编码、生成失败和清理行为，运行 `python3 -u -m unittest myVision.test.http_api.test_http_local_video` 通过。
- [x] 3.3 在 `myVision/api/camera.py` 的删除流程中，于配置成功移除后检查被删摄像头的输入是否位于 `/config/.local_video_loop/`，尽力删除对应生成目录且不影响删除结果；增加删除本地视频摄像头清理生成物、源文件仍存在的测试并运行通过。

## 4. 本地视频前端与文档

- [x] 4.1 更新 `web/src/types/cameraWizard.ts` 及本地视频探测类型，加入可选音频元数据；在 `Step1NameCamera` 的本地视频来源面板和 `Step4Validation` 的确认页展示“每轮播放结束后停顿 5 秒”，不增加可编辑控件；运行 `cd web && npm run lint && npm run build` 通过。
- [x] 4.2 更新 `web/e2e/specs/camera-wizard-local-video.spec.ts`，断言 5 秒停顿提示存在、创建请求仍只调用本地视频创建接口；运行对应 Playwright 用例通过。
- [x] 4.3 更新 `docs/docs/configuration/local_video.md`，把生成配置示例改为 concat 播放列表和 5 秒间隙，说明源文件不变、生成目录、删除清理、已有摄像头需重新创建才能获得停顿；检查文档中的命令和 YAML 示例与实际实现一致。

## 5. 抽取手机摄像头面板

- [x] 5.1 从 `PhoneCameraDialog` 抽取无对话框外壳的 `PhoneCameraPanel` 和 `PhonePairingPanel`，保留列表、详情、创建、配对、重新配对、撤销、删除和确认弹窗逻辑；让原对话框暂时作为薄包装复用新面板，确保现有行为不回归。
- [x] 5.2 运行 `cd web && npm run lint && npm run build`，并运行现有 `web/e2e/specs/phone-camera.spec.ts` 确认抽取阶段行为不变。

## 6. 向导手机摄像头来源

- [x] 6.1 将 `CameraSourceType` 扩展为 `"network" | "local_video" | "phone"`，在 `Step1NameCamera` 增加手机来源单选项和面板；面板复用摄像头名称字段，列出已有手机摄像头的在线/离线、配对和最近发布状态，并提供重新配对、撤销和删除操作；运行 `cd web && npm run lint && npm run build` 通过。
- [x] 6.2 在 `Step4Validation` 增加手机来源摘要和创建入口，在 `CameraWizardDialog` 中实现手机来源第 1 步直达最后一步、保存时调用 `POST phone_camera`、成功后显示 `PhonePairingPanel` 并在完成后关闭和刷新配置；创建失败时停留在向导并保留名称。
- [x] 6.3 从 `CameraManagementView` 移除独立手机摄像头按钮、`showPhoneCamera` 状态、`PhoneCameraDialog` 导入和渲染，删除不再使用的对话框文件或改为仅导出面板；确认手机摄像头只能从添加摄像头向导进入，运行 `cd web && npm run lint && npm run build` 通过。
- [x] 6.4 在 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 增加手机来源、5 秒停顿、配对和错误提示文案；运行 `cd web && npm run i18n:extract && npm run i18n:extract:ci` 确认键同步，且组件中没有硬编码用户可见字符串。
- [x] 6.5 更新 `web/e2e/specs/phone-camera.spec.ts`，覆盖从添加摄像头向导进入手机来源、创建后显示配对码/链接、重新配对、撤销、删除，以及摄像头管理页不存在独立手机按钮；运行对应 Playwright 用例通过。

## 7. 集成验证

- [x] 7.1 运行后端相关测试组：`python3 -u -m unittest myVision.test.test_local_video myVision.test.http_api.test_http_local_video` 和涉及删除摄像头的测试，确认全部通过。
- [x] 7.2 运行前端完整校验：`cd web && npm run lint && npm run build`，并运行本地视频与手机摄像头 e2e 用例，确认无回归。
- [x] 7.3 运行 `openspec validate unified-camera-source-wizard --strict`，并手动检查本地视频摄像头 Live/检测/录制均能看到 5 秒停顿、手机摄像头创建和配对在向导内闭环。
