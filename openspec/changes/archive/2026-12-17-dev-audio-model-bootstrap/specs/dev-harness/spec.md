# Spec Delta

## ADDED Requirements

### Requirement: 开发环境音频模型自动准备与挂载

本地开发 harness SHALL 在启动 Frigate 前确保官方音频分类模型存在于宿主模型目录，并将其挂载到沙箱内 `/cpu_audio_model.tflite`。模型缺失时系统 MUST 尝试从受信任来源下载并校验，或使用用户预置的本地模型；准备失败时 MUST 输出明确错误和解决指引，且 MUST NOT 静默启动一个缺失音频模型的进程。

#### Scenario: 首次启动且无本地模型

- **WHEN** 开发者首次运行 `.devrun/up.sh` 且 `.devrun/models/cpu_audio_model.tflite` 不存在
- **THEN** 启动脚本 MUST 尝试下载官方 YamNet 模型到本地缓存目录
- **AND** 下载成功后 MUST 将该文件挂载到沙箱 `/cpu_audio_model.tflite`
- **AND** 日志 MUST 显示模型准备结果

#### Scenario: 本地已有模型

- **WHEN** 开发者已预置有效的本地音频模型文件
- **THEN** 启动脚本 MUST 复用该文件而无需再次下载
- **AND** MUST 校验格式或校验值后再挂载

#### Scenario: 下载或校验失败

- **WHEN** 网络不可用或下载文件校验失败
- **THEN** 启动脚本 MUST 返回非零状态并输出可读错误
- **AND** MUST 告知用户如何手动放置本地模型或离线配置

### Requirement: 缺失音频模型的可诊断运行状态

开发环境启动后，若音频模型仍不可用，系统 MUST 在日志或健康检查中提供清晰状态，MUST 避免 audio_manager 无提示地重复崩溃。文档 MUST 说明如何验证音频检测与实时转录是否真正启动。

#### Scenario: 启动后验证音频模型加载

- **WHEN** 开发者按文档启动开发服务
- **THEN** 日志 MUST 能确认音频处理器和音频 maintainer 已启动
- **AND** 文档 MUST 提供检查命令或接口用于确认模型已加载
