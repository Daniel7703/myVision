# Tasks

## 1. 目录扫描与来源校验

- [x] 1.1 新增 `myVision/util/local_video_directory.py`，实现文件名自然排序和媒体根目录第一层扫描，跳过隐藏项、符号链接、子目录、不受支持扩展名、空文件和不可读文件；新增 `myVision/test/test_local_video_directory.py`，覆盖数字排序、大小写、稳定排序和条目过滤。验证：`python3 -u -m unittest myVision.test.test_local_video_directory`
- [x] 1.2 扩展 `myVision/api/local_video.py` 的路径校验，接受第一层普通子目录并拒绝符号链接、隐藏目录、嵌套目录和直接选择的子目录文件；在 `myVision/test/test_local_video.py` 增加对应单元测试。验证：`python3 -u -m unittest myVision.test.test_local_video`
- [x] 1.3 扩展 `GET /api/local_videos`，返回 `directories`（名称、路径、可播放文件数量），保持 `videos` 和其他字段兼容；在 `myVision/test/http_api/test_http_local_video.py` 增加目录列表、空目录过滤、符号链接过滤和权限测试。验证：`python3 -u -m unittest myVision.test.http_api.test_http_local_video`
- [x] 1.4 更新 `docs/docs/configuration/local_video.md` 的来源范围和安全边界，说明只允许媒体根目录第一层子目录及其第一层文件；核对文档描述与 `GET /api/local_videos` 实际字段一致。

## 2. 目录探测与统一转码

- [x] 2.1 实现目录探测：按自然顺序探测每个文件，返回文件清单、每个文件的音视频元数据、参考分辨率与帧率以及总时长；文件不可读、探测失败或无视频流时返回失败文件名。补充 `myVision/test/test_local_video.py` 和 `myVision/test/http_api/test_http_local_video.py` 的目录探测测试。验证：`python3 -u -m unittest myVision.test.test_local_video myVision.test.http_api.test_http_local_video`
- [x] 2.2 实现统一转码：以第一个文件为参考确定 1080p/30fps 上限内的目标参数，使用 H.264、yuv420p、AAC 48 kHz 双声道和 MKV 中间容器，为无音频文件补静音，并用 ffprobe 校验所有中间文件参数一致。新增转码单元或集成测试，覆盖不同分辨率、不同编码、无音频和转码失败清理。验证：对应测试通过，且生成的中间文件 ffprobe 参数完全一致。
- [x] 2.3 实现目录来源的 5 秒黑色静音间隙媒体，参数与中间文件一致，并生成包含来源目录、目标参数和文件指纹的 `manifest.json`。测试覆盖间隙时长、静音音频、参数一致和部分生成失败清理。验证：`python3 -u -m unittest myVision.test.test_local_video`
- [x] 2.4 在文档中补充目录来源的统一转码、画质与磁盘占用、5 秒间隔和首次创建耗时说明；核对文档中的编码参数与实现一致。

## 3. 播放列表与创建接口

- [x] 3.1 在 `myVision/util/local_video_loop.py` 增加多条目播放列表写入和通用重复次数计算，按“文件、间隙、文件、间隙”顺序生成，周期时长为所有文件时长加每个文件 5 秒；在 `myVision/test/test_local_video_loop.py` 覆盖顺序、最后一个文件后的间隙、7 天覆盖和上限。验证：`python3 -u -m unittest myVision.test.test_local_video_loop`
- [x] 3.2 扩展 `POST /api/local_videos/cameras` 支持目录来源，生成管理目录、中间文件、间隙、清单和播放列表后写入摄像头配置；响应增加 `source_type` 和 `file_count`。在 `myVision/test/test_local_video.py` 和 HTTP 测试中覆盖创建成功、配置写入失败、重复名称和生成物清理。验证：`python3 -u -m unittest myVision.test.test_local_video myVision.test.http_api.test_http_local_video`
- [x] 3.3 保持单文件创建、探测和响应字段兼容，增加回归测试确认单文件仍直接引用源文件且不写清单。验证：现有 `myVision.test.test_local_video` 与 `myVision.test.http_api.test_http_local_video` 全部通过。
- [x] 3.4 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，再用 `python3 generate_api_auth_spec.py --check` 确认无差异。

## 4. 启动重建与清理

- [x] 4.1 实现清单读取、校验和指纹复用：启动重建时只接受媒体根目录第一层普通目录，未变化文件复用中间文件，新增或变化文件重新转码，删除不再引用的旧中间文件。新增测试覆盖新增、删除、修改、清单越界和旧中间文件清理。验证：`python3 -u -m unittest myVision.test.test_local_video_directory`
- [x] 4.2 在 `FrigateApp.start()` 的摄像头进程启动前调用目录来源重建，单个摄像头失败时记录错误并继续其他摄像头；目录缺失、为空或不可读时保留旧播放列表。新增启动重建测试，覆盖成功、失败隔离和旧列表保留。验证：`python3 -u -m unittest myVision.test.test_local_video myVision.test.test_local_video_directory`
- [x] 4.3 确认删除摄像头和创建失败时只清理 `/config/.local_video_loop/<camera>/` 下的清单、中间文件、间隙和播放列表，不触碰来源目录；补充清理范围测试。验证：`python3 -u -m unittest myVision.test.test_local_video`
- [x] 4.4 在文档中补充启动时重建、运行中不监听目录、重启后生效和失败时保留旧列表的行为；核对文档与启动日志一致。

## 5. 前端向导

- [x] 5.1 扩展 `web/src/types/cameraWizard.ts` 和 `web/src/api/localVideos.ts` 的类型，加入目录列表、目录探测响应和来源类型字段，保持现有文件类型兼容。验证：`npm run lint` 无类型相关错误。
- [x] 5.2 在 `web/src/components/settings/wizard/Step1NameCamera.tsx` 增加“单个文件 / 目录”切换、目录列表、目录探测、顺序与数量展示、失败提示和空状态；文件模式保持现有行为。验证：手动运行向导或通过 e2e 检查目录选择和探测流程。
- [x] 5.3 更新 `web/src/components/settings/wizard/Step4Validation.tsx` 和 `web/src/components/settings/CameraWizardDialog.tsx`，目录来源显示目录名与文件数量，提交仍只调用 `POST /local_videos/cameras`，不额外写入配置或 go2rtc。验证：e2e 断言创建请求体中的目录路径和接口调用次数。
- [x] 5.4 在 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json` 增加目录来源文案，运行 `npm run i18n:extract` 并确认 `npm run i18n:extract:ci` 通过。
- [x] 5.5 扩展 `web/e2e/specs/camera-wizard-local-video.spec.ts`，覆盖目录列表、文件顺序、创建请求、无配置写入和无 go2rtc 写入；保留现有单文件用例。验证：`npx playwright test --config e2e/playwright.config.ts e2e/specs/camera-wizard-local-video.spec.ts`
- [x] 5.6 更新文档中的添加摄像头向导说明，描述文件与目录两种来源、顺序展示和 5 秒间隔提示；核对文档中的界面文案与语言文件一致。

## 6. 集成验证

- [x] 6.1 运行后端完整验证：`python3 -u -m myVision.test`、`ruff format --check myVision/`、`ruff check myVision/`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision`，确认全部通过。
- [x] 6.2 运行前端验证：在 `web/` 下执行 `npm run lint`、`npm run build`，并运行摄像头向导 e2e，确认全部通过。
- [x] 6.3 运行 `python3 generate_api_auth_spec.py --check` 和 `npm run i18n:extract:ci`，确认 OpenAPI 与语言文件同步。
- [x] 6.4 使用包含至少 3 个不同参数视频的临时目录做一次真实冒烟测试：创建摄像头、确认播放列表顺序与文件间 5 秒间隙、重启后新增和删除文件生效、删除摄像头后源目录不变。

## Workflow follow-up

- 在项目评审要求满足后归档本变更。
- 归档后确认 `openspec/specs/local-video-camera-source/spec.md` 已合并全部目录来源需求。
