# Tasks

## 1. 后端配置生成与创建流程

- [x] 1.1 修改 `myVision/api/local_video.py` 的 `build_camera_config`，去掉 `go2rtc_source` 参数和返回的 `go2rtc` 段，只返回 `cameras.<name>`；保留循环 ffmpeg 输入、`detect`/`record` 角色、探测分辨率和帧率、`live.streams`。验证：`test_builds_looping_camera_config_without_go2rtc` 断言返回配置不含 `go2rtc`，且 `live.streams` 为 `{"Stream 1": name}`
- [x] 1.2 删除 `LocalVideoGo2rtcSource`、`prepare_go2rtc_source`、`remove_created_alias`、`is_safe_go2rtc_path`、`_UNSAFE_GO2RTC_PATH_CHARS`、`_go2rtc_streams` 及不再使用的 imports，并全仓搜索确认没有残留调用。验证：`rg "LocalVideoGo2rtcSource|prepare_go2rtc_source|remove_created_alias|is_safe_go2rtc_path|_go2rtc_streams" myVision web` 无结果，`ruff check myVision/api/local_video.py` 通过
- [x] 1.3 修改 `create_local_video_camera`：删除 go2rtc 流重名检查、别名创建/清理和 `camera_api.go2rtc_add_stream` 调用；保留摄像头名称校验、摄像头重名 409、路径/探测错误和 `apply_config_set` 写入；响应改为 `{success, name, path, restart_required, message}`。验证：`test_creates_camera_and_persists_config_without_go2rtc` 断言写入的 `config_data` 只含 `cameras`，响应无 `preview_ready`/`warning`
- [x] 1.4 更新 `myVision/test/test_local_video.py`：删除别名、go2rtc 源、preview 警告相关用例；新增配置生成不写 go2rtc、创建成功不调用 go2rtc、配置写入失败返回错误且不留下别名目录的用例。验证：`python3 -u -m unittest myVision.test.test_local_video` 通过
- [x] 1.5 更新 `myVision/test/http_api/test_http_local_video.py`：移除 `LocalVideoGo2rtcSource` 和 `go2rtc_add_stream` 的 mock/断言；新增管理员创建成功时响应无 `preview_ready`、`config_data` 不含 `go2rtc`、未调用 go2rtc 接口的用例；保留鉴权和错误路径测试。验证：`python3 -u -m unittest myVision.test.http_api.test_http_local_video` 通过
- [x] 1.6 增加配置加载回归测试：用本地视频生成的摄像头配置加载 `FrigateConfig`，在 `go2rtc.streams` 不含该名称时断言加载成功、`live.streams` 保留、摄像头出现在 `config.cameras`。验证：新增用例在 `myVision/test/test_local_video.py` 或 `myVision/test/test_config.py` 中通过
- [x] 1.7 更新 `myVision/api/local_video.py` 的路由 summary/description，删除“创建同名 go2rtc 流用于实时预览”的表述，改为“只创建循环摄像头，Live 在无同名 go2rtc 流时使用内置 jsmpeg”。验证：`rg -n "go2rtc stream|same-name go2rtc|live preview" myVision/api/local_video.py` 无过时描述

## 2. 前端向导与本地化

- [x] 2.1 修改 `web/src/types/cameraWizard.ts` 的 `LocalVideoCreateResponse`，移除 `preview_ready` 和 `warning`。验证：`npx tsc --noEmit` 通过
- [x] 2.2 修改 `web/src/components/settings/CameraWizardDialog.tsx` 的本地视频保存分支，删除 `response.preview_ready === false` 的警告逻辑；成功后只显示 `localSuccess` 并关闭/刷新。验证：`npm run lint` 通过，代码中不再引用 `previewWarning`
- [x] 2.3 更新 `web/public/locales/en/views/settings.json` 和 `web/public/locales/zh-CN/views/settings.json`：删除 `cameraWizard.save.previewWarning`；把 `localVideoRestartNotice` 改为“保存后重启 Frigate；Live 预览使用内置 jsmpeg，不创建 go2rtc 流”。验证：`npm run i18n:extract:ci` 通过，en/zh-CN 均无 `previewWarning`
- [x] 2.4 更新 `web/e2e/specs/camera-wizard-local-video.spec.ts`：移除 `preview_ready` mock 和预览警告场景；断言保存只发送 `POST /api/local_videos/cameras`，不发送 `PUT /api/config/set` 或 go2rtc 流请求，成功提示可见且无警告。验证：`npx playwright test --config e2e/playwright.config.ts e2e/specs/camera-wizard-local-video.spec.ts` 通过

## 3. 文档与 API 契约

- [x] 3.1 改写 `docs/docs/configuration/local_video.md`：说明向导只写摄像头配置、不创建或修改 go2rtc 流；无同名 go2rtc 流时 Live 使用内置 jsmpeg；已有同名流由用户管理且不被修改；删除 go2rtc 示例和 `preview_ready` 说明。验证：`rg -n "go2rtc|preview_ready" docs/docs/configuration/local_video.md` 仅保留“不创建/不修改、可使用用户已有流”的必要说明
- [x] 3.2 运行 `python3 generate_api_auth_spec.py` 更新 `docs/static/frigate-api.yaml`，确认本地视频创建接口的描述和响应不再包含 go2rtc/preview 字段。验证：`python3 generate_api_auth_spec.py --check` 通过，且生成文件 diff 只涉及本地视频接口

## 4. 集成验证

- [x] 4.1 运行后端定向测试与静态检查：`python3 -u -m unittest myVision.test.test_local_video myVision.test.http_api.test_http_local_video`、`ruff format --check myVision/`、`ruff check myVision/`、`python3 -u -m mypy --config-file myVision/mypy.ini myVision`。验证：全部命令通过
- [x] 4.2 运行前端检查：`npm run lint`、`npm run build`、`npm run i18n:extract:ci`（在 `web/` 下）。验证：全部命令通过
- [x] 4.3 验证不改动运行时配置：确认 `config/config.yml` 的 mtime 和内容未变，测试中生成的 `config_data` 不含 `go2rtc`。验证：`stat -c '%y' config/config.yml` 与变更前一致，相关测试断言通过
- [x] 4.4 运行 `openspec validate local-video-without-go2rtc --strict`。验证：输出 `Change 'local-video-without-go2rtc' is valid`

## Workflow follow-up

- 在项目审查要求满足后归档该变更。
- 归档后运行 `openspec validate --specs` 验证主规格。
