# Proposal

## Why

当前本地视频摄像头只能选择媒体根目录第一层的单个视频文件。当用户有一组按顺序录制的片段时，只能手动制作拼接文件，无法在添加摄像头时直接指定目录并循环播放。允许目录作为来源，可以按文件名顺序依次播放目录内的视频，并在每个视频之间保留 5 秒间隔，适合演示、开发和可复现的测试场景。

## What Changes

- 添加本地视频摄像头时，允许选择媒体根目录的第一层子目录作为来源，同时保留选择单个文件的现有方式。
- 目录内受支持的视频文件按文件名自然升序播放：不区分大小写，连续数字按数值比较。
- 每个视频文件之间插入 5 秒黑场静音间隔；最后一个文件结束后同样停顿 5 秒，再从第一个文件重新开始。
- 由于目录内视频的编码、分辨率、帧率或音频参数可能不一致，创建时为每个视频生成统一参数的中间文件，再生成有限长度的 concat 循环播放列表。源视频文件不被修改、移动、复制或删除。
- 每次 Frigate 启动时重新扫描来源目录并重建播放列表，使新增或删除的视频文件在重启后生效；未变化的文件复用已有中间文件，避免重复转码。
- 本地视频列表 API 增加可用的第一层子目录；探测和创建接口同时接受文件路径或目录路径，现有单文件请求的行为保持不变。
- 添加摄像头向导增加文件与目录两种选择，显示目录内文件数量和播放顺序，并说明统一转码、5 秒间隔和需要重启才能生效。
- 保留现有安全边界：只允许媒体根目录第一层子目录及其第一层普通视频文件，拒绝隐藏文件、符号链接、子目录、路径穿越和不可读文件。
- 更新本地视频文档和中英文界面文案。

## Capabilities

### New Capabilities

无。

### Modified Capabilities

- `local-video-camera-source`: 扩展来源范围以支持第一层子目录，增加目录探测与创建、文件名自然排序、统一转码、视频间 5 秒间隔、启动时重建、向导与文档行为。

## Impact

- 后端：`myVision/api/local_video.py`、`myVision/util/local_video_loop.py`、`myVision/util/config.py`，以及启动配置加载与清理流程。
- API：`GET /api/local_videos` 增加目录列表；`POST /api/local_videos/probe` 和 `POST /api/local_videos/cameras` 接受目录路径；单文件请求保持兼容。
- 前端：`web/src/components/settings/wizard/Step1NameCamera.tsx`、`Step4Validation.tsx`、`CameraWizardDialog.tsx`、`web/src/api/localVideos.ts`、`web/src/types/cameraWizard.ts`，以及中英文语言文件。
- 生成物：在 `/config/.local_video_loop/<camera>/` 下保存中间文件、5 秒间隔媒体、播放列表和重建元数据；删除摄像头或创建失败时清理这些生成物。
- 文档：`docs/docs/configuration/local_video.md`。
- 测试：本地视频后端单元测试、HTTP API 测试、启动重建测试和摄像头向导端到端测试。
