# Proposal

## Why

本地体验环境（`.devrun/gateway.mjs`）在鉴权子请求里把 `x-server-port` 写死为 `5000`，而后端把 `5000`（`networking.listen.internal`）视为可信内部端口，直接返回 `remote-user: anonymous` / `remote-role: admin`。结果是 JWT 从未被校验，登录页、角色、摄像头级权限这些产品能力在本机完全无法体验。

## What Changes

- 网关增加对外监听端口 `8971`，该口的鉴权子请求发送 `x-server-port: 8971`，从而走后端真实的 JWT 校验分支
- 保留 `5000` 作为内部端口（免鉴权），继续服务 go2rtc 代理、导出、`/vod` 内部拉流等不受浏览器登录态约束的调用
- 对 `/api/login`、`/api/logout`、`/api/auth/first_time_login` 跳过鉴权子请求，与 nginx 的 `auth_request off` 保持一致
- 前端 dev server 的代理目标改为 `8971`，使浏览器侧流量经过真实鉴权
- 记录两种模式的切换方式（`GATEWAY_AUTH_MODE` 或等价开关），便于在"免登录调试"和"真实鉴权体验"之间切换

## Capabilities

### New Capabilities

- `dev-harness/authentication`: 本地体验网关的鉴权行为，包括对外端口强制 JWT、内部端口免鉴权、免鉴权路径白名单，以及回调给后端的身份头（`remote-user`/`remote-role`）

### Modified Capabilities

（无。项目当前没有已建立的 spec。）

## Impact

- `.devrun/gateway.mjs`：双端口监听、`x-server-port` 取值来源、免鉴权白名单、`Location` 与 `Set-Cookie` 透传
- `web/vite.config.ts`（或 `web/.env` 的 `PROXY_HOST`）：dev 代理目标端口
- `config/config.yml`：确认未显式覆盖 `networking.listen`，沿用默认 `5000`/`8971`
- 不修改 `myVision/` 与 `web/src/` 的产品代码，本 change 只影响本地体验环境的接入层
- 验证依赖已有 admin 账号（`config/myVision.db` 中已创建），并需要覆盖：未登录跳转、错误密码、viewer 角色、per-camera 权限
