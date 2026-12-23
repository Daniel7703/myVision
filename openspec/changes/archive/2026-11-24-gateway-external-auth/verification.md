# Verification

验证时间：2026-11-24 18:30 ~ 18:40（CST），环境为本仓库的本地体验环境（用户命名空间内的 Frigate 0.19.0-d20d6dcf7 + 宿主机 Node 网关）。

## 环境

| 项 | 值 |
|----|-----|
| 内部端口 | 5000（`x-server-port: 5000`，等价 `networking.listen.internal`） |
| 对外端口 | 8971（`x-server-port: 8971`，等价 `networking.listen.external`） |
| 摄像头 | `demo`（`debug/demo.mp4`）、`cam2`（`debug/demo2.mp4`） |
| 自定义角色 | `camera_limited: [cam2]` |
| 账号 | `admin`、`viewer1`（viewer）、`camlimited`（camera_limited） |

## 结果

| 检查 | 结论 |
|------|------|
| 双端口同时监听 | `ss -ltnp` 看到 5000 与 8971 同进程两个 LISTEN 项 |
| 端口声明区分 | 网关日志：`[gateway:5000] ... /auth=202 user=anonymous role=admin`；`[gateway:8971] ... /auth=401 user=-` |
| 未登录访问受保护接口 | `GET /api/version`、`GET /api/config` → `401` + `location: /login` |
| 已登录访问 | 携带 `frigate_token` cookie 后 `/api/config`、`/api/stats`、`/api/profile` 均 `200` |
| 登录端点免鉴权 | `POST /api/login` 未登录也可达，返回 `200` 且 `set-cookie: frigate_token=...; HttpOnly; Max-Age=86400; Path=/; SameSite=lax` |
| 登出端点免鉴权 | `GET /api/logout` 未登录返回 `303` + `location: /login`（修复了按方法写死白名单时的 401 死锁） |
| 首登重置端点 | `GET /api/auth/first_time_login` 白名单命中，日志 `auth exempt` |
| 会话续期 | 登录后连续请求，子请求返回的 `Set-Cookie` 由网关回传浏览器，后续请求持续 200 |
| 前端入口 external | `localhost:5173` 干净 cookie 空间打开即跳 `/login`，中文登录页 |
| 前端入口 internal | `GATEWAY_AUTH_MODE=internal` 指向 5000，免登录，行为与改动前一致 |
| WebSocket | 登录后 `/ws` 升级通过；`myVision.log` 中 `Rejected cross-origin` 计数为 0 |

## 权限矩阵（均经 8971 + cookie）

| 接口 | admin | viewer1 | camlimited（仅 cam2） |
|------|-------|---------|----------------------|
| `/api/profile` | 200 `role=admin` | 200 `role=viewer` | 200 `role=camera_limited`, `allowed_cameras=["cam2"]` |
| `/api/stats` `/api/events` `/api/review` `/api/version` | 200 | 200 | 200（事件已按摄像头过滤） |
| `/api/users` `/api/config/raw` `/api/logs/frigate` | 200 | 403 | 403 |
| `/recordings/.../demo/*.mp4` | 200 | 200 | **403** |
| `/recordings/.../cam2/*.mp4` | 200 | 200 | 200 |
| `/api/events/<demo id>/clip.mp4`、`/snapshot.jpg` | 200 | 200 | **403** |
| `/api/events/<cam2 id>/clip.mp4`、`/snapshot.jpg` | 200 | 200 | 200 |
| `/live/mse/api/ws?src=demo` | 202 | 202 | **403** |
| `/live/mse/api/ws?src=cam2` | 202 | 202 | 202 |
| UI `/settings` | 全局配置、摄像头、用户等全部 tab | 仅「界面设置」「通知」 | 仅「界面设置」「通知」 |

## 观察与已知限制

- `/live/jsmpeg/<camera>` 在受限角色下仍被放行：该路径不经过 `deny_response_for_go2rtc_stream`（只覆盖 go2rtc 流代理请求），`media_auth.resolve_media_uri` 也只识别 `recordings`/`clips`/`exports`。属于后端既有行为，本次不改产品代码。
- `/vod/*` 仍由网关返回 501，因此摄像头级鉴权对 `/vod` 无法验证。**change `vod-hls-playback` 必须自行按 `remote-role` + `auth.roles` 拒绝受限角色对未授权摄像头回放的访问**，否则兼容层会成为绕过点。
- 后端重启后 `user_sessions` 清空，旧 cookie 会短暂 401，重新登录即可。
- 内网直连 1984（go2rtc API）不经过网关，仍无鉴权，属于本地体验环境已知暴露面。
