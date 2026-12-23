# Spike 记录

日期：2026-11-30

范围：`phone-camera-cplus` 的 1.1、1.2 本地 Chromium 验证，1.3、1.5 目标鸿蒙真机验证，以及 1.4。

## 环境

- go2rtc：`1.9.14 (b5948cf) linux/amd64`。
- 现有实例：`127.0.0.1:1984`，RTSP 监听 `8554`，WebRTC 监听 `8555`，用于验证 1.1 和 1.4 的现有行为。
- 临时实例：`127.0.0.1:11984`，RTSP 监听 `18554`，WebRTC 监听 `18555`，用于 1.2 的 Web-only WHIP 验证，不影响现有流。
- Python 测试环境：仓库 `.venv`。
- 浏览器测试：Playwright Chromium，路径 `/home/peng/.cache/ms-playwright/chromium-1255/chrome-linux64/chrome`。

## 1.1 空 stream 运行时创建

### 请求

```bash
curl -i -X PUT http://127.0.0.1:1984/api/streams/phone_spike_1_1
curl -i -X PUT 'http://127.0.0.1:1984/api/streams?name=phone_spike_1_1'
curl -s http://127.0.0.1:1984/api/streams
```

### 结果

- `PUT /api/streams/phone_spike_1_1` 返回 `404 page not found`，该路径不存在。
- `PUT /api/streams?name=phone_spike_1_1` 返回 `200`，响应体只包含现有 streams，没有新增项。
- `GET /api/streams` 中不存在 `phone_spike_1_1`，值为 `False` 或 `None`。
- 结论：go2rtc 1.9.14 不会在缺少 `src` 时创建空 stream。`PUT /api/streams?name=<name>` 的空 `src` 请求虽然返回 200，但不会产生 stream。

### 回退方案

第一版创建手机摄像头时，不依赖 go2rtc 的运行时空 stream 创建。采用配置写入加重启的方式：

1. 在 Frigate 配置中写入 `go2rtc.streams.<name>: null`。
2. 写入 camera 的 restream 输入，路径为 `rtsp://127.0.0.1:8554/<name>`，`input_args` 为 `preset-rtsp-restream`。
3. 保存配置并重启 go2rtc，使空 stream 生效。
4. 后续如果有可靠的占位源方案，再评估运行时创建。

注意：空 stream 必须写成 `phone:`（null），不能写成 `phone: []`。Frigate 的 `create_config.py` 会保留 null，但会过滤空列表。

相关代码事实：

- `myVision/api/camera.py` 的 `PUT /go2rtc/streams/{stream_name}` 实际调用 `PUT http://127.0.0.1:1984/api/streams?name=<name>&src=<src>`。
- `DELETE /go2rtc/streams/{stream_name}` 实际调用 `DELETE http://127.0.0.1:1984/api/streams?src=<name>`。

## 1.2 本地 Chromium Web-only WHIP 验证

### 目的

验证不依赖鸿蒙原生 App 或 ArkWeb 壳，普通浏览器页面是否能完成：

1. `getUserMedia` 获取摄像头。
2. `RTCPeerConnection` 创建 SDP offer。
3. WHIP POST 到 go2rtc。
4. go2rtc 产生 producer。
5. RTSP restream 输出 H.264。

### 临时 go2rtc 配置

```yaml
api:
  listen: "127.0.0.1:11984"
  origin: "*"
rtsp:
  listen: "127.0.0.1:18554"
webrtc:
  listen: "127.0.0.1:18555"
streams:
  phone:
```

### 浏览器侧步骤

使用 Playwright Chromium，启用假摄像头：

```text
--use-fake-device-for-media-stream
--use-fake-ui-for-media-stream
--autoplay-policy=no-user-gesture-required
```

页面执行等价 JS：

1. `getUserMedia({ video: { width: 1280, height: 720, frameRate: 10 }, audio: false })`。
2. 创建 `RTCPeerConnection`，添加视频轨。
3. `createOffer`、`setLocalDescription`，等待 ICE gathering 完成或 4 秒超时。
4. `POST /api/webrtc?dst=phone`，`Content-Type: application/sdp`。
5. 读取 SDP answer，`setRemoteDescription`。
6. 等待 `connectionState` 变为 `connected`。
7. 查询 go2rtc `/api/streams`，并用 ffprobe 读取 RTSP。

### 结果

```text
WHIP POST: 201
Location: webrtc?id=dn8cv1fbibb9
connectionState: connected
iceConnectionState: connected
```

go2rtc answer 的 codec：

```text
m=video 9 UDP/TLS/RTP/SAVPF 102 108
a=rtpmap:102 H264/90000
a=rtpmap:108 H264/90000
```

offer 中同时包含 VP8、H.264、AV1 和 VP9，go2rtc 的 answer 只保留 H.264。

go2rtc producer：

```text
"medias": [
  "video, recvonly, H264",
  "video, sendonly, VP8, H264, AV1, VP9"
],
"codec": {
  "codec_name": "h264",
  "codec_type": "video"
},
"packets": 43,
"bytes": 34546
```

RTSP restream：

```text
ffprobe -v error -rtsp_transport tcp \
  -show_entries stream=codec_name,width,height,avg_frame_rate \
  -of json rtsp://127.0.0.1:18554/phone
```

结果：

```json
{
  "streams": [
    {
      "codec_name": "h264",
      "width": 640,
      "height": 360,
      "avg_frame_rate": "0/0"
    }
  ]
}
```

本地假摄像头实际协商为 640x360，这是测试设备限制，不是设计目标。真实手机可以请求 720p。

### 结论

- Web-only 的核心链路在 Chromium 上可行，不需要鸿蒙原生 WebRTC。
- H.264 可以被浏览器提供、被 go2rtc 选择，并通过 RTSP restream 输出。
- 目标鸿蒙浏览器已在 1.3 验证通过，H.264、WHIP、Wake Lock 和 TLS 均可用。
- 静态发布页托管方式已通过代码确认：nginx `location /` 不要求登录，`web/public` 会被 Vite 复制到构建根目录。实际 `phone-camera.html` 的端到端验证见 6.1 到 6.6，已完成。

### 注意事项

- 本地测试使用 `http://127.0.0.1`，属于安全上下文，不能代表手机通过局域网 HTTP 访问的情况。手机生产访问必须走 HTTPS。
- 当前 devrun 的 8971 是 HTTP 代理，不是生产 nginx 的 TLS 端口；生产 TLS 和自签名证书行为需要在目标环境验证。
- 本地 Chromium 的 Wake Lock 未单独验证；目标鸿蒙真机在 1.3 已验证推流时保持常亮。
- 临时 go2rtc 实例已停止，11984、18554、18555 端口已释放。

## 1.3 目标鸿蒙浏览器验证

### 环境

- 手机：华为 Pura X Max。
- 浏览器：HarmonyOS 内置浏览器 `6.11.2.300`。
- 发布页：`https://192.168.43.5:8443/phone-camera.html`。
- TLS：手机安装自签名 CA 证书后访问，页面为安全上下文。
- go2rtc：开发实例 `1.9.14`，WebRTC `8555`，RTSP `8554`。
- 摄像头：手机后置摄像头，页面请求 `1280x720`、`10fps`、无音频。

### 结果

- 配对：管理员生成一次性 code，手机输入摄像头名和 code 后配对成功，设备 token 写入 localStorage。
- 发布：WHIP `POST /api/go2rtc/webrtc?dst=phone` 成功，go2rtc producer 为 `video, recvonly, H264`，Frigate 通过 `rtsp://127.0.0.1:8554/phone` 消费。
- 编码：页面显示 `H.264`；服务端录像为 H.264、`1280x720`、约 `10fps`、无音频。
- 首帧/延迟：点击 `Start` 后约 1 秒进入实时画面（用户主观测量）。
- 检测/录像：18:18:48 后端记录发布放行；18:20:09 到 18:20:59 生成 5 段录像，单段约 10 秒、2.94-3.07 MB；18:20:18 到 18:20:33 产生 4 个 `person` 事件。5 段录像用 ffmpeg 解码无错误。
- 发热：连续推流约 3 分钟后机身为温热，未出现过热告警。
- Wake Lock：推流期间屏幕保持常亮，没有自动锁屏。
- 页面隐藏：手动锁屏或切换到后台后停止推流并关闭轨道；回到前台后仍停在 Idle，需要手动点击 `Start`，不会自动恢复。
- 断线：锁屏/切后台属于主动停止；停流边界 ffmpeg 有 H.264 corrupt frame / connection timeout 日志，但已落盘录像解码正常，未影响检测和录像。
- 撤销：在推流中撤销 token 后，go2rtc 重启并关闭活动 WHIP 会话，手机页面停止并回到配对页；旧 token 再次发布被拒绝。

### 结论

目标鸿蒙浏览器可以完成 `getUserMedia`、H.264 编码、WHIP 发布、Wake Lock 和页面隐藏停止，Web-only 方案在该设备上可用。

## 1.5 目标浏览器能力矩阵与 Go/No-Go

| 能力 | 结果 | 证据 |
| --- | --- | --- |
| `getUserMedia` | 通过 | 华为 Pura X Max 后置摄像头，页面预览和发布正常 |
| H.264 | 通过 | 页面显示 H.264，录像为 H.264 1280x720 约 10fps |
| WHIP | 通过 | `POST /api/go2rtc/webrtc?dst=phone` 成功，go2rtc producer 出现 |
| Wake Lock | 通过 | 推流期间屏幕保持常亮 |
| TLS | 通过 | 安装自签名 CA 后 HTTPS 页面为安全上下文 |
| 页面隐藏停止 | 通过 | 锁屏/切后台停止，回前台不自动恢复 |
| 撤销 | 通过 | 推流中撤销后会话停止，页面回配对页，旧 token 被拒绝 |

### Go/No-Go

**Go**：继续 Web-only 方案，不新增鸿蒙原生 App。使用条件仍是受信任 TLS、手机能访问 8555 TCP/UDP、页面保持前台和屏幕常亮、浏览器支持 H.264。

## 1.4 现有 /auth 对 dst 发布请求的行为

### 测试改动

修改 `myVision/test/http_api/test_http_go2rtc_proxy_auth.py`：

- 测试配置增加受限角色 `limited`，只允许访问 `front_door`。
- 测试会话增加 `limited` 用户。
- 新增 4 个用例：
  - admin 请求 `/api/go2rtc/webrtc?dst=front_door`，期望 202。
  - 受限角色请求同一路径，期望 403。
  - 无 token 请求同一路径，期望 401。
  - 受限角色请求 `/api/go2rtc/webrtc?src=front_door`，期望 202，作为对照。

测试配置还增加了 `models[0].labelmap_path = "labelmap.txt"`。原因是本地测试环境没有容器内的 `/labelmap.txt`，直接运行会在 `FrigateConfig` 初始化时失败。该设置指向仓库根目录的 `labelmap.txt`，不影响测试目标。

### 运行命令

```bash
.venv/bin/python -u -m unittest myVision.test.http_api.test_http_go2rtc_proxy_auth
```

### 结果

```text
Ran 8 tests in 3.882s

OK
```

### 基线结论

- admin 或 full-access 角色可以通过 `/auth`，返回 202。
- 受限角色对 `dst` 发布请求没有 `src`，当前逻辑返回 403。
- 无 token 返回 401。
- 受限角色对已存在 camera 的 `src` 请求返回 202。
- 这说明现有 `dst` 发布实际上只对 admin 或 full-access 开放。新增手机 scoped token 分支时，需要在该分支内独立校验路径、`dst`、`scope`、`camera` 和 `ver`，不要复用普通受限角色的放行逻辑。

## 未完成项

- 无。1.3 和 1.5 已在目标鸿蒙浏览器上完成；6.x/7.x 的端到端和兼容性结论见 `tasks.md`。
