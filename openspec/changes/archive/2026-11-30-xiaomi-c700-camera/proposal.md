# Proposal

## Why

小米 C700（`chuangmi.camera.81ac1`）没有米家 RTSP 开关，只提供 `miss`/`cs2` P2P 流。Frigate 自带的 go2rtc 1.9.14 已支持 `xiaomi://` 源，但本仓库缺少把小米账号凭据安全接入开发链路、配置说明和密钥脱敏；用户只能手工登录 go2rtc WebUI 再把 token 抄进配置，容易泄露，且重启后可能丢失。

## What Changes

- 在 `.devrun` 开发链路增加本地、未跟踪的 go2rtc 凭据覆盖层：启动时把它作为第一个 `-config`，把现有 `.devrun/go2rtc.yaml` 作为第二个；WebUI 登录小米账号产生的 token 自动写入本地覆盖层，不进入 Git。
- 补充 C700 接入文档：go2rtc WebUI 登录、设备源生成、`xiaomi://` 配置、Docker host 网络要求、H.265 直播转码、联网取密钥和单连接限制。
- 在 `GET /api/config` 的 go2rtc 凭据脱敏中覆盖 `xiaomi` 账号 token，避免非管理员读取。
- 增加配置透传和脱敏测试，并在示例配置中给出不含真实 token 的 C700 片段。
- **不做**：不新增米家账号登录 UI，不实现小米云 API 代理，不自动修改用户的米家设备设置。

## Capabilities

### New Capabilities

- `xiaomi-camera`: 通过 go2rtc 原生 `xiaomi://` 源接入小米 C700，并安全处理账号 token。

### Modified Capabilities

- `dev-harness`: 增加不进入版本库的 go2rtc 本地凭据覆盖层。

## Impact

- Backend: `myVision/api/app.py` 的 go2rtc 凭据脱敏逻辑；相关 HTTP 配置测试。
- Dev harness: `.devrun/up.sh`、`.devrun/inner.sh`、`.devrun/README.md`、`.devrun/.gitignore`；新增本地文件 `go2rtc.local.yaml`（不提交）。
- Docs: 新增 `docs/docs/configuration/xiaomi_camera.md` 和侧边栏条目。
- Config: `config/config.yml` 增加注释示例（占位符，不含真实 DID/token）。
- 部署：Docker 生产必须使用 host 网络，否则 P2P 打洞失败；开发链路不受影响。
- 依赖：go2rtc >= 1.9.14（仓库已固定 1.9.14）。
- 无数据库或 API 破坏性变更。
