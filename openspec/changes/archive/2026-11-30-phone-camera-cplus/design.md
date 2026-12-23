# Design

## Context

参见 `proposal.md` 的 Why。当前 Frigate 已具备以下基础：

- 摄像头输入支持任意 FFmpeg 可读 URL，go2rtc 随镜像打包，`go2rtc.streams` 会写入 `/dev/shm/go2rtc.yaml`。
- 现有 Add Camera 向导可以创建 go2rtc stream、`preset-rtsp-restream` 输入和 `live.streams` 映射。
- nginx 已代理 `/api/go2rtc/webrtc` 到 go2rtc 的 WHIP 端点，只允许 POST。
- 当前发布鉴权只检查 `src`，不检查 `dst`；受限角色没有 `src` 时会 403，所以实际上只有 admin 或 full-access 能发布。
- nginx 的 `/` location 不要求登录，直接服务构建后的静态文件；`web/public/` 会由 Vite 复制到构建根目录。
- 鸿蒙 Next 普通应用没有后台相机权限，长时任务类型中没有 camera；`CAMERA_BACKGROUND` 是 system_core 权限。
- 浏览器 `getUserMedia`、WebRTC 和 WHIP 可以完成前台发布，不需要鸿蒙原生 WebRTC。

2026-11-30 已用本地 Chromium 完成 Web-only 链路验证，详见 `spike.md`：

- `getUserMedia` 获取视频轨成功。
- 向临时 go2rtc 发布 WHIP，返回 201，ICE 状态为 `connected`。
- go2rtc answer 选择 H.264。
- go2rtc 出现 producer，RTSP restream 可被 ffprobe 读取为 H.264。

本设计只解决前台亮屏场景，不尝试绕过任何平台的后台相机限制。

## Goals / Non-Goals

**Goals:**

- 让管理员在 Frigate UI 中创建、配对、查看和撤销手机摄像头。
- 让手机浏览器在前台通过 WHIP 把 H.264 视频发布到 go2rtc。
- 让 Frigate 通过 go2rtc restream 对手机流执行 detect 和 record。
- 用 scoped token 限制手机只能发布到指定 stream，不接触管理员凭据。
- 明确前台亮屏限制，并在管理员页面和手机发布页持续提示。

**Non-Goals:**

- 不支持锁屏、切后台、PiP 伪装后台或 7x24 无人值守。
- 不实现 iOS、Android 或鸿蒙 Next 原生客户端。
- 不实现公网 TURN、云 RTC 中转或 AppGallery 正式分发。
- 不改变现有 RTSP/ONVIF 摄像头的配置行为。
- 不实现双向音频对讲，音频仅作为可选单向输入。

## Decisions

### 1. 复用现有 `/api/go2rtc/webrtc` 代理，增加 scoped token 分支

手机浏览器通过现有的：

```text
POST /api/go2rtc/webrtc?dst=<camera>
Content-Type: application/sdp
X-Phone-Camera-Token: <device-token>
```

发布 SDP offer。nginx 继续只允许 POST，go2rtc 负责 WHIP 会话和媒体端口。

在 `myVision/api/auth.py` 中增加一个早于普通 JWT 流程的分支，仅当请求满足以下条件时才放行：

- 路径是 `/api/go2rtc/webrtc`。
- 存在 `dst` 查询参数，且只指向一个已配对的手机摄像头。
- `X-Phone-Camera-Token` 是有效签名、未过期、scope 为 `phone_publish` 的 token。
- token 中的 `camera` 与 `dst` 完全一致。
- token 中的 `ver` 与当前摄像头发布版本一致。

该分支不设置 admin 角色，不进入 `require_role` 检查，也不复用普通用户 JWT。校验通过后直接返回 202，让 nginx 代理到 go2rtc。

**备选方案**：新增 `/api/phone_camera/{name}/whip` 专用代理端点。它隔离性更好，但要重复实现 SDP 转发、状态码和 `Location` 头处理，且与现有 go2rtc 代理形成两条信令路径。当前选择复用现有路径，减少协议分叉。

### 2. 配对码换取设备 token，二维码不直接携带长期凭据

配对流程：

```text
管理员创建 phone camera
        |
        v
生成一次性 pairing code（10 分钟有效，服务端只存 hash）
        |
        v
UI 展示二维码 / 链接（指向 /phone-camera.html?code=...）
        |
        v
手机浏览器打开链接或手动输入 code
        |
        v
POST /api/phone_camera/pair
        |
        v
返回 device token（7 天有效，scope=phone_publish）
        |
        v
发布页保存 token，并从地址栏移除 code
```

配对码单次使用，过期或使用后立即失效。设备 token 是使用现有 JWT secret 签名的 JWT，claims 至少包含：

```json
{
  "sub": "phone:<camera>",
  "scope": "phone_publish",
  "camera": "<camera>",
  "ver": 1,
  "exp": 1730000000,
  "iat": 1730000000
}
```

设备 token 只用于 WHIP 发布，不用于登录 UI，不作为普通用户 session。

配对接口由 nginx 公开，因为手机首次配对时还没有任何 Frigate 登录态。安全边界依赖一次性 code、短过期、服务端 hash、单次使用和限流，不能依赖 JWT。

**备选方案**：二维码直接放长期 token。实现更简单，但二维码泄露后可直接推流，撤销只能靠版本号，风险更高。选择一次性配对码。

### 3. 发布版本号存 JSON 状态文件，不新增数据库表

新增 `/config/.phone_camera_state.json`，保存：

```json
{
  "cameras": {
    "phone": {
      "version": 1,
      "pairing_code_hash": "...",
      "pairing_expires_at": 1730000000,
      "pairing_used": false,
      "last_publish_at": 1730000000
    }
  }
}
```

- 撤销时把 `version` 加一，旧设备 token 立即失效。
- 重新配对时生成新 code，旧 code 失效。
- 删除摄像头时移除对应条目。
- 写入使用进程内锁加临时文件 `os.replace`，避免半写文件。
- 文件不存在时按空状态处理。

**备选方案**：在 SQLite 新增 token 表。撤销和审计更规整，但需要迁移，且本功能状态量很小。当前选择 JSON 状态文件；如果后续需要多设备审计或大规模部署，再迁移到数据库。

### 4. 使用 Frigate 托管的独立 Web 发布页

新增 `web/public/phone-camera.html`，按需附带同目录的静态 JS/CSS。它是独立静态页，不进入 React 路由，也不经过 `ProtectedRoute`。

原因：

- nginx 的 `location /` 不要求登录，静态页可直接访问。
- Vite 会把 `web/public/` 复制到构建根目录。
- 手机不需要登录 Frigate UI，也不需要安装 App。
- 不受 React 路由和鉴权重定向影响。

发布页流程：

1. 从查询参数读取 `code`，或让用户手动输入配对码。
2. 调用 `POST /api/phone_camera/pair` 换取 device token。
3. 将 token 存入 `localStorage`，key 使用 `phone_camera_token:<camera>`，并立即从地址栏移除 code。
4. 调用 `navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false })`。
5. 创建 `RTCPeerConnection`，添加视频轨，优先把 H.264 放入 codec preferences。
6. 创建 offer，等待 ICE gathering 完成或 4 秒超时。
7. `POST /api/go2rtc/webrtc?dst=<camera>`，带 `Content-Type: application/sdp` 和 `X-Phone-Camera-Token`。
8. 应用 SDP answer，显示连接状态、分辨率和码率。
9. 页面隐藏、失去焦点或用户停止时关闭 `RTCPeerConnection` 并停止所有轨道。

页面使用相对 API 路径，例如 `fetch("api/phone_camera/pair")`，以兼容 Frigate 的 `/BASE_PATH/` 部署。

**回退方案**：如果目标浏览器不支持 `getUserMedia`、WebRTC、WHIP 或 H.264，回退到方案 A，即手机安装 RTSP/MJPEG 服务端 App，由 Frigate 直接拉流。不回到鸿蒙原生 App。

### 5. 前台采集和屏幕常亮是产品约束，不做后台绕过

浏览器页面进入后台、失去焦点或锁屏后，摄像头轨道会被暂停或回收。Wake Lock 只能降低自动熄屏概率，不能实现后台采集。

因此：

- 发布页只在前台且用户可见时采集。
- 监听 `visibilitychange` 和 `pagehide`，页面隐藏时立即停止轨道并关闭 PeerConnection。
- 推流时请求 `navigator.wakeLock.request("screen")`；不支持或失败时显示明确提示，要求用户手动保持屏幕常亮。
- 回到前台后显示连接已中断，要求用户再次点击开始，不自动恢复。
- UI 和文档明确说明不支持锁屏、后台和 7x24。
- 不采用 PiP、悬浮窗或伪造长时任务类型来承诺后台能力。

### 6. go2rtc 使用空 stream 加 RTSP restream

创建手机摄像头时写入：

```yaml
go2rtc:
  streams:
    phone:

cameras:
  phone:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/phone
          input_args: preset-rtsp-restream
          roles:
            - detect
            - record
    live:
      streams:
        Stream 1: phone
```

空 stream 必须写成 `phone:`（null），不能写 `phone: []`。Frigate 的 `create_config.py` 会保留 null，但会把空列表过滤掉。

spike 1.1 已确认 go2rtc 1.9.14 不支持无 `src` 的运行时创建：

- `PUT /api/streams/<name>` 返回 404。
- `PUT /api/streams?name=<name>` 无 `src` 返回 200，但不会创建 stream。

因此第一版采用配置写入加 go2rtc 重启。创建时写入 `phone:`，保存配置并重启 go2rtc；删除时移除配置并重启。后续如果有可靠的占位源方案，再评估运行时创建。

### 7. H.264 作为最低兼容编码，音频可选

- 视频最低要求 H.264，分辨率默认 1280x720，帧率默认 10 fps。
- 发布页优先使用 `RTCRtpTransceiver.setCodecPreferences` 选择 H.264，并检查最终 SDP。
- 如果只能协商 VP8 或 VP9，拒绝开始发布。VP8/VP9 不适合当前 RTSP restream 和 MP4 录像链路。
- 音频默认关闭；开启时只支持 go2rtc 和 Frigate 都能消费的编码。
- WHIP 协商失败时，页面显示编码不支持，不建立半成品流。
- 不把 MJPEG 作为 C+ 的发布格式；MJPEG 只属于方案 A 的直连输入。

### 8. nginx 需要公开配对入口并转发手机 token

当前 `/api/` 统一走 `auth_request`，且 `auth_location.conf` 设置 `proxy_pass_request_headers off`，只转发少量请求头。Web-only 方案需要两处配套改动：

1. 为 `POST /api/phone_camera/pair` 增加嵌套 location，设置 `auth_request off`，并配置 `limit_req`。配对接口本身校验一次性 code，不依赖 Frigate 登录态。
2. 在 `auth_location.conf` 增加：

```nginx
proxy_set_header X-Phone-Camera-Token $http_x_phone_camera_token;
```

否则 FastAPI 的 `/auth` 看不到手机 token，发布请求会一直被当作未认证。

`/api/go2rtc/webrtc` 继续保持 POST-only，不新增 PATCH 或 DELETE 代理。发布页关闭 PeerConnection 即可让 go2rtc 清理会话。

## Validation

2026-11-30 本地 Chromium 验证结果：

| 项目 | 结果 |
| --- | --- |
| `getUserMedia` | 成功获取假摄像头视频轨 |
| WHIP POST | 201，返回 SDP answer 和 `Location` |
| ICE | `connected` |
| codec | answer 只保留 H.264 payload 102/108 |
| go2rtc producer | 出现，接收 43 个包 |
| RTSP restream | ffprobe 读到 H.264 视频流 |

这不是目标鸿蒙浏览器的最终结论。目标设备仍需验证 H.264 编码能力、Wake Lock、自签名证书和页面隐藏行为。

## Risks / Trade-offs

| 风险 | 缓解 |
| --- | --- |
| 目标鸿蒙浏览器不支持 WHIP、H.264 或 Wake Lock | 先做目标浏览器 spike；失败则回退到方案 A 的手机 RTSP App，不做原生 App |
| 浏览器切后台或锁屏后继续采集 | 产品上明确只支持前台；监听 `visibilitychange` 立即停止轨道；文档和 UI 重复提示 |
| 公开配对接口被滥用或枚举 | 一次性 code、10 分钟过期、服务端只存 hash、单次使用、限流和统一错误码 |
| 设备 token 被 XSS 或本地存储泄露 | token 仅有 `phone_publish` scope；页面不加载第三方脚本；token 7 天过期；支持撤销 |
| 在 `/auth` 中增加 token 分支引入安全回归 | 严格限制路径、`dst`、scope、camera 和 ver；增加拒绝路径测试；只接受签名 token |
| 自签名证书导致手机浏览器拒绝摄像头 | 生产环境使用受信任证书；自签名只用于测试；不静默降级 HTTP |
| JSON 状态文件并发写或损坏 | 进程内锁、临时文件原子替换、启动时容错读取；必要时后续迁移 SQLite |
| go2rtc 运行时不接受空 stream 创建 | 已确认失败；第一版使用配置写入加 go2rtc 重启 |
| 8555 TCP/UDP 被防火墙或 NAT 阻断 | 明确错误提示；同 LAN 优先；TURN/VPN 作为后续独立变更 |
| 手机发热、耗电、Wi-Fi 不稳定 | 默认 720p/10fps；显示码率和连接状态；断线重连；文档说明前台亮屏和充电要求 |
| 多手机摄像头互相干扰 | 每个摄像头独立 stream、token 和状态；测试两路并发 |
| 静态发布页公开可访问 | 页面不包含管理员数据；配对依赖一次性 code；发布依赖 scoped token；不暴露状态文件 |

## Migration Plan

1. 后端先上线状态文件、配对 API、token 校验分支和测试，不改现有摄像头行为。
2. nginx 增加公开配对 location，并在 `auth_location.conf` 转发 `X-Phone-Camera-Token`。
3. 前端上线 Phone Camera 入口、管理员配对页和 `web/public/phone-camera.html` 发布页，入口默认只对 admin 可见。
4. 在目标鸿蒙浏览器上完成 Web-only spike，验证 H.264、WHIP、Wake Lock 和 TLS。
5. 部署后创建一台测试手机摄像头，验证配对、WHIP、restream、detect、record、撤销和重连。
6. 回滚时删除手机摄像头和状态文件条目，移除前端入口、发布页、nginx 例外和后端分支；现有 RTSP/ONVIF 摄像头不受影响。

不涉及数据库 schema 迁移，也不新增鸿蒙客户端工程。

## Open Questions

- 目标鸿蒙设备的浏览器版本和机型，决定 H.264、WHIP、Wake Lock 的具体能力。
- 生产环境使用受信任证书还是自签名证书；如果继续自签名，需要验证目标浏览器的证书例外流程。
- 设备 token 是否默认持久化 7 天，还是每次打开发布页重新配对。
- 首版是否需要音频，还是只做视频。
- 是否需要跨公网访问；如果需要，TURN/VPN 应作为后续变更，不混入首版。
