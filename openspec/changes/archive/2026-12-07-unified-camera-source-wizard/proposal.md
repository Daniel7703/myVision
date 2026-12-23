# Proposal

## Why

摄像头管理页目前同时提供“添加新摄像头”和“添加手机摄像头”两个入口，手机摄像头的创建、配对、重配和删除都放在独立弹窗中，与普通摄像头的添加流程割裂。用户希望把手机摄像头作为“添加新摄像头”中的第三种来源，并在这个向导内完成全部管理，减少入口和理解成本。

本地视频摄像头当前由 `-stream_loop -1` 无缝循环播放，循环边界不可见，同一场景会连续重复，难以判断视频是否重新开始。用户希望在每一轮播放之间停顿 5 秒，同时保持源文件不被复制、移动或转码。

## What Changes

- 将“添加手机摄像头”入口合并进“添加新摄像头”向导，手机摄像头成为与网络摄像头、本地视频并列的第三种来源。
- 移除摄像头管理页顶部的独立手机摄像头按钮和 `PhoneCameraDialog` 弹窗入口。
- 在向导的手机摄像头来源面板中提供：
  - 新建手机摄像头并直接进入配对信息展示；
  - 查看已有手机摄像头状态；
  - 重新配对、撤销配对和删除已有手机摄像头。
- 手机摄像头创建成功后，在向导内展示配对码、配对链接、有效期、复制和打开配对页操作，不再跳出到独立弹窗。
- 本地视频摄像头改为每轮播放结束后插入 5 秒停顿：
  - 为源视频生成同编码格式的 5 秒黑场间隙片段；
  - 为摄像头生成引用源文件和间隙片段的 concat 播放列表；
  - 摄像头输入使用 concat 播放列表循环，源文件保持不变；
  - 源文件含音频时，间隙片段包含匹配编码的静音音轨。
- 扩展本地视频探测响应，返回音频流信息，供间隙片段生成和向导展示使用。
- 更新本地视频文档、配置示例、英文和中文界面文案、类型定义及端到端测试。
- **BREAKING**: 手机摄像头不再从摄像头管理页的独立入口进入；已有手机摄像头统一在“添加新摄像头”向导的手机摄像头来源中管理。

## Capabilities

### New Capabilities

<!-- 本次不新增 capability，复用已有 capability 路径。 -->

### Modified Capabilities

- `local-video-camera-source`: 循环播放配置从无缝 `-stream_loop -1` 改为每轮之间停顿 5 秒；探测结果增加音频信息；向导说明、生成配置、生命周期与测试随之调整，但仍不复制、移动或转码源文件。
- `phone-camera`: 手机摄像头的创建、配对、重配、撤销和删除全部并入“添加新摄像头”向导；移除独立手机摄像头弹窗入口，配对信息在向导内展示。

## Impact

- 后端：`myVision/api/local_video.py` 的探测、间隙片段生成、播放列表生成和摄像头配置；`myVision/test/test_local_video.py`、`myVision/test/http_api/test_http_local_video.py`；本地视频文档。
- 前端：`web/src/views/settings/CameraManagementView.tsx`、`web/src/components/settings/CameraWizardDialog.tsx`、`web/src/components/settings/wizard/Step1NameCamera.tsx`、`web/src/components/settings/wizard/Step4Validation.tsx`；`PhoneCameraDialog` 重构为向导内面板；`web/src/types/cameraWizard.ts`、`web/src/types/phoneCamera.ts`；`web/public/locales/{en,zh-CN}/views/settings.json`。
- 测试：`web/e2e/specs/phone-camera.spec.ts`、`web/e2e/specs/camera-wizard-local-video.spec.ts`，以及本地视频单元和 HTTP 测试。
- API：`POST /api/local_videos/probe` 和 `POST /api/local_videos/cameras` 的响应增加音频和循环停顿相关字段，保持向后兼容；手机摄像头 API 不变。
- 存储：新增 `/config/.local_video_loop/` 下的生成间隙片段和播放列表；不修改 `/media/frigate` 中的源视频。无数据库迁移。
