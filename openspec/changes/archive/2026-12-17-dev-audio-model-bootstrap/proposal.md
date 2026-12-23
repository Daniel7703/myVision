# Proposal

## Why

开发环境缺少 `/cpu_audio_model.tflite` 时，`myVision.audio_manager` 与 `audio_detector` 会周期性崩溃，实时字幕与音频事件检测都无法工作。当前 `.devrun/models` 被 git 忽略，`.devrun/up.sh` 只在模型存在时条件挂载，新环境或模型缺失时没有自动准备和明确失败提示。Docker 镜像已有官方 YamNet 下载步骤，开发脚本缺少同样保障。

## What Changes

- 在本地开发启动脚本中自动检测并准备官方音频分类模型，支持本地缓存、下载、校验与失败提示。
- 当模型缺失且无法准备时，启动流程必须给出可操作错误并避免静默留下不断崩溃的 audio_manager 进程。
- 将音频模型路径、下载来源与校验信息纳入文档和环境说明，支持离线环境预置模型。
- 增加开发脚本与沙箱挂载的测试或可验证检查。

## Capabilities

### Modified Capabilities

- `dev-harness`: 扩展本地开发环境模型准备与启动校验，确保音频检测模型可用或明确失败。

## Impact

- 开发脚本：`.devrun/up.sh`、可选模型准备脚本、`.devrun/README.md`。
- 文档与测试：本地开发说明、模型校验脚本测试或 shell 检查。
- 不影响生产 Docker 镜像已有下载逻辑，但应复用相同的模型来源与路径约定。
