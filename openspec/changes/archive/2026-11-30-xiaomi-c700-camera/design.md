# Design

## Context

小米 C700 是米家生态的 P2P 摄像头，型号 `chuangmi.camera.81ac1`，默认编码 H.265 + OPUS，不使用标准 RTSP/ONVIF。米家 App 没有 RTSP 开关，因此不能按普通 IP 摄像头直接接入 Frigate。

本仓库固定使用 go2rtc 1.9.14。该版本原生支持 `xiaomi://` 源（1.9.13 引入，1.9.14 改进），可通过小米账号从云端获取密钥，再在局域网内建立 P2P 视频连接。C700 已在 go2rtc 的兼容列表中，协议为 `cs2`。

当前 Frigate 的 `go2rtc` 配置是透传的，但存在两个缺口：

- 小米账号 token 没有专门的脱敏规则，`GET /api/config` 会把 `go2rtc.xiaomi` 的 token 暴露给已登录用户。
- 开发链路只有一个受版本控制的 `.devrun/go2rtc.yaml`，WebUI 登录写入的 token 会污染工作区，且容易被误提交。

## Goals / Non-Goals

### Goals

- 在 `.devrun` 链路中接入 C700，支持米家账号登录、token 持久化和 Frigate 直播/录像。
- 保持生产配置方式一致：`config/config.yml` 的 `go2rtc:` 段可以携带 `xiaomi:` 和 `xiaomi://`。
- 确保 Xiaomi token 不出现在普通配置 API 响应和日志中。
- 记录 C700 的模型、版本、host 网络、H.265 和联网约束。

### Non-Goals

- 不实现米家账号登录 UI、验证码流程或云 API 代理。
- 不自动修改米家 App 设置，不刷机，不解绑设备。
- 不实现小米 P2P 协议本身，复用 go2rtc 1.9.14。
- 不承诺所有小米型号可用；只保证 C700 的已知路径。
- 不把 token 写入受版本控制的文件。

## Decisions

### Decision 1: 使用 go2rtc 原生 `xiaomi://` 源

C700 已被 go2rtc 官方兼容列表覆盖，协议 `cs2`，媒体 H.265/OPUS。相比 Micam/Miloco，原生源少一层容器和账号桥接，升级路径也更清晰。

配置示例：

```yaml
go2rtc:
  xiaomi:
    "<account_id>": "V1:***"
  streams:
    xiaomi_c700: "xiaomi://<account_id>:cn@192.168.1.13?did=<did>&model=chuangmi.camera.81ac1"
```

`subtype=hd` 可显式选择高清；默认 2。每次连接仍需访问小米云获取加密密钥，之后视频走局域网。

### Decision 2: 不在 Frigate 内实现米家登录

登录涉及账号密码、图形码、短信验证码和区域选择，放进 Frigate 后端会扩大攻击面，也会和 go2rtc 的 token 生命周期重复。首版只做配置透传和文档，登录由 go2rtc WebUI 完成。

### Decision 3: dev 使用双层 go2rtc 配置

go2rtc 支持多个 `-config` 参数，按顺序合并；`app.PatchConfig` 写入第一个配置文件。因此：

- `.devrun/go2rtc.local.yaml`：未跟踪，存放 `xiaomi:` token 和本地流。
- `.devrun/go2rtc.yaml`：受版本控制，保留现有测试流。
- `inner.sh` 以 `-config=.devrun/go2rtc.local.yaml -config=.devrun/go2rtc.yaml` 启动。

本地文件不存在时由 harness 创建空文件，并加入 `.devrun/.gitignore`。这样 WebUI 登录后 token 自动落到本地文件，`git status` 保持干净。

### Decision 4: 在配置 API 层脱敏

在 `myVision/api/app.py` 的 `_redact_go2rtc_credentials` 中增加 `xiaomi` 段处理：遍历账号映射，把每个 token 值替换为固定掩码。该函数已在 `GET /api/config` 中调用，覆盖所有已认证用户。管理员如需完整值，继续使用现有的 raw config 端点（仅管理员）。

不把 token 写入日志；配置解析和错误信息只输出账号 ID 或流名。

### Decision 5: Docker 生产必须使用 host 网络

go2rtc 通过小米云注册 P2P 地址。Frigate 默认 bridge 网络下，注册的是容器内网 IP，摄像头无法打洞，表现为 `read udp ... i/o timeout`。文档要求 Docker 部署使用 `network_mode: host`。本仓库 `.devrun` 的 go2rtc 直接在宿主机命名空间运行，不受影响。

### Decision 6: H.265 原生用于检测/录像，直播按需转 H.264

C700 默认 H.265。Frigate 的检测和录像可以处理 H.265，但浏览器 WebRTC 直播通常只支持 H.264。提供可选转码流：

```yaml
streams:
  xiaomi_c700_h264: "ffmpeg:xiaomi_c700#video=h264#hardware"
```

直播映射到该流，检测/录像仍用原始流，避免不必要的持续转码。

## Risks / Trade-offs

- **云依赖**：每次建立流都需要联网获取密钥；小米云不可达时无法开流。这是 go2rtc 源的限制，不是 Frigate 能绕过的。
- **P2P 稳定性**：社区报告 `cs2: pop buffer is full` 会导致画面损坏。建议只保留一个 go2rtc 连接，由它分发给 Frigate 和直播，避免多路独立拉流。
- **Token 生命周期**：token 可能过期，需要重新登录。文档要说明重新登录后再次写回配置。
- **H.265 兼容性**：不转码时部分浏览器无法直播；转码增加 CPU/GPU 开销。
- **安全**：token 等价于小米账号的摄像头访问凭据。除脱敏外，文档要提醒不要提交 `config.yml` 或本地覆盖文件。
- **型号差异**：C700 已知可用，其他型号可能使用 `tutk` 或不同 `subtype`，不在本次保证范围。

## Migration Plan

1. 升级/确认 go2rtc 为 1.9.14 或更新版本。
2. 在 `.devrun` 链路中添加本地覆盖层并启动。
3. 打开 `http://<host>:1984/`，Add > Xiaomi，登录并加载设备，复制 C700 的 `xiaomi://` 源。
4. 把 `xiaomi:` token 和流写入本地覆盖文件；生产环境写入 `config/config.yml`。
5. 重启 Frigate，使用 `ffprobe rtsp://127.0.0.1:8554/xiaomi_c700` 验证，再启用摄像头。
6. 若使用 Docker，改为 host 网络后重启。

## Open Questions

- 是否需要在后续版本中提供只读的“Xiaomi 账号状态”页面，显示 token 是否有效，而不暴露 token 本身。
- 是否要把本地覆盖层的创建逻辑做成通用机制，供其他需要登录的 go2rtc 源复用。
- C700 的 `subtype=hd` 在部分固件上是否对应 3；需要在目标设备上实测后写死推荐值。
