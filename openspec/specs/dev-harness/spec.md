# dev-harness Specification

## Purpose
规定无 root 本地运行环境的迷你根文件系统、端口与鉴权模式、摄像头设备绑定、进程生命周期监督以及 go2rtc 本地配置覆盖层的行为。

## Requirements
### Requirement: 无 root 本地运行环境

本地开发环境 SHALL 在普通用户可用的用户命名空间和 chroot 中运行 Frigate，不要求 Docker 或宿主机 root 权限，也不得修改宿主机系统目录。

#### Scenario: 启动后端

- **WHEN** 开发者执行 `.devrun/up.sh`
- **THEN** 脚本创建临时迷你根文件系统，绑定 `/usr`、`/etc`、`/var`、`/home`、仓库 `config/`、`debug/` 和仓库根目录
- **AND** Frigate 在该环境中启动，仓库外的系统目录保持只读或不被修改

#### Scenario: 缺少摄像头设备

- **WHEN** `WEBCAM_DEV` 指向的设备不存在
- **THEN** 启动过程打印告警，`demo` 与 `cam2` 仍可启动
- **AND** 缺少设备不会阻止 Frigate 后端启动

### Requirement: 端口与鉴权模式

开发环境 SHALL 同时提供内部与对外网关端口，并允许前端通过环境变量选择代理目标，切换模式不需要重启后端。

#### Scenario: 内部端口免登录

- **WHEN** 前端以 `GATEWAY_AUTH_MODE=internal` 启动
- **THEN** 前端请求代理到内部端口，请求以内部身份放行

#### Scenario: 对外端口强制鉴权

- **WHEN** 前端以默认的 `external` 模式启动
- **THEN** 前端请求代理到对外端口，未登录请求返回 401 并跳转登录页

### Requirement: 摄像头来源与设备绑定

开发环境 SHALL 提供 `demo`、`cam2` 和 `webcam` 三路摄像头来源，并按设备节点选择彩色或红外输入参数。

#### Scenario: 文件摄像头循环播放

- **WHEN** 开发环境启动
- **THEN** `demo` 从 `/media/frigate/demo.mp4` 循环取流
- **AND** `cam2` 从 `/media/frigate/demo2.mp4` 循环取流

#### Scenario: 切换电脑摄像头

- **WHEN** 开发者通过 `WEBCAM_DEV` 指定彩色或红外设备
- **THEN** 该设备被绑定为沙箱内的 `/dev/video0`
- **AND** 输入参数按设备类型写入 `.devrun/webcam-args`，由 go2rtc 统一转为 h264

### Requirement: 生命周期与进程监督

开发环境 SHALL 在退出时清理临时命名空间，并 SHALL 支持进程退出后自动重启。

#### Scenario: 后端退出后自动重启

- **WHEN** Frigate 进程退出且监督脚本正在运行
- **THEN** 监督脚本在配置的延迟后重新启动后端
- **AND** 每次启动的输出写入 `.devrun/logs`

#### Scenario: 停止开发环境

- **WHEN** 开发者停止 `up.sh` 或监督脚本
- **THEN** 临时根文件系统和命名空间被清理
- **AND** 相关端口不再监听

### Requirement: go2rtc 本地配置覆盖层

The dev harness SHALL start go2rtc with an untracked local configuration file before the tracked `.devrun/go2rtc.yaml`, so that credentials written by the go2rtc WebUI persist locally and remain outside Git.

#### Scenario: 本地文件不存在

- **WHEN** 开发者启动 `.devrun` 链路且本地覆盖文件不存在
- **THEN** harness SHALL 创建空的本地覆盖文件
- **AND** 该文件 SHALL 被 `.gitignore` 忽略

#### Scenario: WebUI 登录后 token 持久化

- **WHEN** 开发者通过 `http://<host>:1984/` 完成小米账号登录
- **THEN** go2rtc 写入的 `xiaomi:` token SHALL 保存在本地覆盖文件中
- **AND** 受版本控制的 `.devrun/go2rtc.yaml` SHALL 保持不变

#### Scenario: 两层配置合并

- **WHEN** go2rtc 同时加载本地覆盖文件和基础配置
- **THEN** 基础配置中的测试流 SHALL 仍然可用
- **AND** 本地覆盖文件中的 `xiaomi:` 账号和流 SHALL 可用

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
