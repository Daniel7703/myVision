# Design

## Context

`.devrun/up.sh` 构建临时沙箱并绑定 `config`、`debug`、项目源码与模型文件。当前只绑定 `cpu_model.tflite`，未绑定 `cpu_audio_model.tflite`；`.devrun/models` 被忽略，fresh 环境没有该文件，导致 `AudioTfl` 初始化失败并周期重启。

## Goals / Non-Goals

**Goals:**

- 新开发环境一键启动即可拥有音频模型。
- 支持离线、代理或手动预置场景。
- 失败时明确中止或提示，不制造难以排查的 crash loop。

**Non-Goals:**

- 不把大模型文件提交进 git。
- 不更改生产镜像的模型获取流程。
- 不自动升级模型版本或调用在线推理服务。

## Decisions

1. 在启动脚本中增加模型准备函数，默认加载 Dockerfile 使用的 YamNet 来源，写入 `.devrun/models/cpu_audio_model.tflite`；支持环境变量覆盖 URL、缓存路径和校验值。
2. 使用临时文件下载、非零字节/格式校验后原子重命名，避免中断留下损坏模型。
3. 校验失败或网络错误时默认停止启动并打印手动放置路径；提供显式跳过选项供纯 UI 调试使用，但默认安全失败。
4. 复用现有 bind mount 逻辑，保持容器内路径 `/cpu_audio_model.tflite` 不变。

## Risks / Trade-offs

- 首次启动增加下载时间，可能受网络或代理影响；提供缓存与离线预置路径。
- 自动下载涉及外部依赖与供应链风险；使用已知固定 URL 与校验值，并允许覆盖 URL。
- 跳过选项可能让开发者误用；日志必须突出警告。

## Migration Plan

1. 更新 `.devrun/up.sh` 与文档，添加模型准备逻辑。
2. 在已有模型目录验证不重复下载，在空目录验证下载并与官方文件校验一致。
3. 回归启动服务并确认 audio_manager 日志正常。
