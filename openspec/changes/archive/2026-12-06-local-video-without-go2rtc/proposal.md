# Proposal

## Why

当前“添加本地视频”向导在创建摄像头时，会把同名 go2rtc 流写入 Frigate 配置并调用运行中的 go2rtc。对于已经自行管理 go2rtc 流的部署，这会重复定义或覆盖流；对于不需要 go2rtc 的部署，这会产生多余的失败路径，并在 Live 预览未能即时更新时显示误导性的“预览未就绪”警告。用户需要本地视频摄像头只负责检测和录像，不修改 go2rtc。

## What Changes

- **BREAKING** 创建本地视频摄像头时不再写入 `go2rtc.streams`，不再调用运行中的 go2rtc 创建、更新或删除流，也不再为不安全文件名生成 go2rtc 符号链接别名。
- 摄像头配置只包含 `cameras.<name>` 条目，保留循环播放 ffmpeg 输入、detect/record 角色、探测得到的检测分辨率和帧率，以及 `live.streams` 映射。
- Live 预览在没有同名 go2rtc 流时使用 Frigate 内置 jsmpeg 播放器；如果部署中已存在同名 go2rtc 流，系统不修改该流，前端可以继续使用它。
- 创建接口响应移除 `preview_ready` 和 `warning` 字段；前端移除预览未就绪警告，只保留“创建成功、需要重启”的提示。
- 更新本地视频文档、API 文档、英文和简体中文文案、后端单元测试、HTTP 测试和端到端测试。
- 不清理或删除已经存在的 go2rtc 流；现有本地视频摄像头配置保持可用。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `local-video-camera-source`: 修改“循环播放摄像头配置”“本地视频实时预览”“添加摄像头向导集成”“本地视频生命周期与限制”四个 requirement，移除创建 go2rtc 流的要求，改为只写摄像头配置并使用内置 jsmpeg 回退。

## Impact

- 后端：`myVision/api/local_video.py` 删除 go2rtc 流创建、别名和响应字段；`myVision/api/auth.py`、路由注册和配置写入接口不变。
- 前端：`web/src/components/settings/CameraWizardDialog.tsx`、`web/src/types/cameraWizard.ts` 和本地视频保存流程；网络摄像头流程不变。
- 文档：`docs/docs/configuration/local_video.md`、`docs/static/frigate-api.yaml`（由生成脚本更新）。
- 测试：`myVision/test/test_local_video.py`、`myVision/test/http_api/test_http_local_video.py`、`web/e2e/specs/camera-wizard-local-video.spec.ts`。
- 国际化：`web/public/locales/en/views/settings.json`、`web/public/locales/zh-CN/views/settings.json`。
- 兼容性：现有含 go2rtc 流的本地视频摄像头不受影响；不新增数据库迁移；不修改 `config/config.yml`。
