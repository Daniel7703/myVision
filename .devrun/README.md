# 本地体验环境（无 Docker / 无 root）

这台机器没有 Docker、没有 sudo，Frigate 通过 **用户命名空间 + chroot** 跑在一个最小根文件系统里，
再用一个零依赖的 Node 网关补上镜像里 nginx 的职责（路由 + `auth_request`）。

## 端口职责

| 端口 | 进程 | 职责 |
|------|------|------|
| 5000 | gateway.mjs | **内部端口**，等价于 `networking.listen.internal`，声明自己是内部端口，免登录 |
| 8971 | gateway.mjs | **对外端口**，等价于 `networking.listen.external`，强制 JWT 校验 |
| 5001 | myVision api | FastAPI（只监听 127.0.0.1） |
| 5002 | myVision ws | WebSocket 服务 |
| 8082 | myVision jsmpeg | jsmpeg 直播流 |
| 1984 / 8554 / 8555 | go2rtc | API / RTSP / WebRTC |
| 5173 | vite | 前端 dev server，按模式把 `/api`、`/ws`、`/live` 代理到 5000 或 8971 |

## 启动

```bash
# 1. 后端（chroot 内的 go2rtc + myVision）
# setsid 让它在终端/代理会话结束后继续跑，否则父 shell 退出会连带 SIGTERM
setsid nohup ./.devrun/up.sh > .devrun/logs/up.out 2>&1 < /dev/null &

# 2. 网关（两个端口一起起）
nohup env GATEWAY_DEBUG=1 node .devrun/gateway.mjs > .devrun/logs/gateway.log 2>&1 &

# 3. 前端（默认 external 模式，需要登录）
./.devrun/dev-frontend.sh

# 换成免登录模式，验证改动前行为
GATEWAY_AUTH_MODE=internal ./.devrun/dev-frontend.sh
```

打开 http://localhost:5173 。

## 两种鉴权模式

`GATEWAY_AUTH_MODE` 只决定**前端代理指向哪个端口**，网关自身的两个端口始终同时可用，
切换不需要重启后端，也不会出现「关掉鉴权导致内部拉流也失效」。

* `external`（默认）：vite -> 8971，未登录访问任何页面都会 401 并带 `Location: /login`
* `internal`：vite -> 5000，等于内部端口，所有请求以 `anonymous/admin` 放行

登录账号为 `admin`，初始密码在首次启动日志里打印一次（`grep -i "password" .devrun/logs/myVision.log`），
也可以用容器内命令重置：

```bash
./.devrun/up.sh shell -c 'cd /opt/frigate && .venv/bin/python -c "
from myVision.api.auth import hash_password
print(hash_password(\"new-password\"))"'
```

## 账号与权限

| 账号 | 密码 | 角色 | 可见摄像头 |
|------|------|------|-----------|
| `admin` | 首次启动日志里打印（`grep -i "password" .devrun/logs/myVision.log`） | admin | 全部 |
| `viewer1` | `devpass-viewer1-2026` | viewer | 全部（只读） |
| `camlimited` | `devpass-camlimited-2026` | camera_limited | 仅 `cam2` |

`camera_limited` 是 `config/config.yml` 里 `auth.roles` 定义的自定义角色，用来体验摄像头级权限：受限角色访问未授权摄像头的录像、事件 clip、快照与直播 MSE 流都会被拒绝（403）。

## 摄像头来源

三路摄像头共用同一套链路：源 -> go2rtc（`:8554`）-> Frigate 以 `rtsp://127.0.0.1:8554/<name>` 消费。

| 摄像头 | 源 | 说明 |
|--------|-----|------|
| `demo` | `/media/frigate/demo.mp4` | 循环播放的测试视频，检测用 |
| `cam2` | `/media/frigate/demo2.mp4` | 同一视频的副本，用来演示摄像头级权限 |
| `webcam` | 电脑摄像头 `/dev/video0` | 真实画面，V4L2 MJPEG 由 go2rtc 转码成 h264 |

### 电脑摄像头

设备节点由 `WEBCAM_DEV` 决定，沙箱内统一绑定为 `/dev/video0`，所以 go2rtc 配置不用跟着改：

```bash
# 彩色摄像头（默认）
./.devrun/up.sh

# 红外摄像头
WEBCAM_DEV=/dev/video2 ./.devrun/up.sh

# 设备不存在时的行为：打印告警，demo 与 cam2 不受影响
WEBCAM_DEV=/dev/video9 ./.devrun/up.sh validate
```

`up.sh` 会按节点写 `.devrun/webcam-args`（输入侧 ffmpeg 参数：彩色 `-input_format mjpeg -video_size 1280x720`，红外 `-input_format gray -video_size 640x360`），
`go2rtc` 的 `webcam` 流通过 `.devrun/webcam-src.sh` 读它并统一编码成 h264。

注意事项：

* **参数文件**：`.devrun/webcam-args` 由 `up.sh` 生成，`webcam-src.sh` 只读取它。不要在后端运行期间用另一路 `WEBCAM_DEV=... up.sh` 覆盖它，否则会改变正在运行的那一路的输入参数
* **后端进程寿命**：用 `setsid nohup` 启动。父 shell 结束（终端关闭、代理会话空闲回收）时 `up.sh` 会收到 TERM，它的 trap 会把 Frigate 一起优雅关闭，现象是日志出现 `Stopping...`、5001 端口消失
* **不要边跑边 validate**：`up.sh` 开头会 `rm -rf /tmp/frigate-root` 重建迷你根，所以在后端运行期间执行 `./.devrun/up.sh validate` 会把正在跑的实例一起带停（现象是日志里出现 `Stopping...` 且 5001 端口消失）。validate 只在停机状态下做，或者先停后跑
* **不要热编辑脚本**：`inner.sh`、`up.sh` 被正在运行的 bash 逐字节读取，运行期间改动会报 `未预期的记号 "}"` 这类假语法错误。改完要整体重启
* **设备独占**：`/dev/video0` 同一时刻只能被一个进程采集，先用 `fuser -v /dev/video0` 确认没有别的程序（视频会议软件、浏览器标签）占用
* **停止顺序**：先停 Frigate，再停 go2rtc，最后才是别的程序；直接切摄像头前先 `./.devrun/up.sh` 停掉旧的命名空间
* **资源占用**：单路 720p 软件转码约 0.5 核（go2rtc 侧 ffmpeg），Frigate 的 detect/record 进程约 300 MB RSS
* **红外限制**：这台机器的 `HP HD Camera IR Camera` 只在 Windows Hello 认证时开启红外补光，Linux 下常开采集得到的是全黑帧（实测 YAVG 1.78，彩色为 108.9），可以切换但无法用于检测

## 音频事件检测模型

Frigate 的音频事件检测和实时转录输入管线需要本地 YAMNet 模型
`/cpu_audio_model.tflite`。`up.sh` 启动前会调用 `.devrun/prepare-audio-model.sh`：
模型默认保存在 `.devrun/models/cpu_audio_model.tflite`（Git 忽略），缺失或校验不通过时
会自动下载官方模型、校验 SHA-256 并原子写入；准备失败会中止启动，避免后端起不来却无提示。

可用环境变量：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `FRIGATE_AUDIO_MODEL_PATH` | `.devrun/models/cpu_audio_model.tflite` | 模型文件路径 |
| `FRIGATE_AUDIO_MODEL_URL` | Kaggle YamNet 1.tflite 下载地址 | 下载地址，也支持本地文件路径（离线预置） |
| `FRIGATE_AUDIO_MODEL_SHA256` | 官方 YAMNet SHA-256 | 模型校验值，置空可跳过校验 |
| `FRIGATE_AUDIO_MODEL_SKIP_DOWNLOAD=1` | 未设置 | 禁止联网下载，模型缺失时报错中止 |
| `FRIGATE_AUDIO_MODEL_SKIP=1` | 未设置 | 显式跳过准备；不挂载 `/cpu_audio_model.tflite` 并打印警告 |

手动验证模型：

```bash
./.devrun/prepare-audio-model.sh
./.devrun/prepare-audio-model.sh --verify-only
sha256sum .devrun/models/cpu_audio_model.tflite

# 离线验证准备脚本（已有模型校验、缺失提示、损坏、本地安装与 tar.gz 解压）
bash .devrun/test-prepare-audio-model.sh

# 检查 dev harness 脚本语法（不会重建 /tmp/frigate-root）
for script in .devrun/prepare-audio-model.sh .devrun/test-prepare-audio-model.sh .devrun/up.sh .devrun/inner.sh; do
  bash -n "$script"
done
```

离线环境可先在可联网机器下载 Kaggle YamNet 压缩包并解压出 `1.tflite`，放到
`FRIGATE_AUDIO_MODEL_PATH`（默认 `.devrun/models/cpu_audio_model.tflite`）后启动；
模型缺失时日志会看到 `Audio processor started` / `Audio maintainer started` 以及不再出现
`Could not open '/cpu_audio_model.tflite'`。音频事件检测与实时转录的配置说明见
[音频检测文档](../docs/docs/configuration/audio_detectors.md)。

## 日志

| 文件 | 内容 |
|------|------|
| `.devrun/logs/myVision.log` | 后端主日志 |
| `.devrun/logs/go2rtc.log` | go2rtc |
| `.devrun/logs/gateway.log` | 网关，`GATEWAY_DEBUG=1` 时逐请求打印 `/auth` 结果与身份 |

## 小米 C700 本地凭据

go2rtc 1.9.14 支持原生 `xiaomi://` 源。开发链路把小米账号 token 放在未跟踪的
`.devrun/go2rtc.local.yaml`，`inner.sh` 首次启动时会从 `.example` 复制并设置
`0600`，然后把它作为第一个 `-config`，受版本控制的 `.devrun/go2rtc.yaml`
作为第二个。go2rtc 的 WebUI 登录会把 token 写入第一个文件，因此不会进入 Git。

```yaml
xiaomi:
  "<account_id>": "V1:***"
streams:
  xiaomi_c700: xiaomi://<account_id>:cn@192.168.1.13?did=<did>&model=chuangmi.camera.81ac1
```

在浏览器打开 `http://<host>:1984/`，进入 Add > Xiaomi 登录小米账号并加载设备，
复制 C700 的 `xiaomi://` 源。详细限制见
[小米摄像头文档](../docs/docs/configuration/xiaomi_camera.md)。

## 停止

```bash
# 只停前端 / 网关
ss -ltnp | grep -E ':(5173|5000|8971) ' | grep -oP 'pid=\K[0-9]+' | sort -u | xargs -r kill

# 停后端（up.sh 退出后命名空间自动清理）
ss -ltnp | grep -E ':(5001|1984) ' | grep -oP 'pid=\K[0-9]+' | sort -u | xargs -r kill
```

## 已知限制

* `/vod/*` 由网关内的 `vod.mjs` 兼容层按需切片，等价于镜像里 nginx-vod 的 mapped 模式：先用请求者身份取后端 mapping JSON，再用 ffmpeg 把所选录像片段拼成 fMP4 HLS，缓存在 `/tmp/myVision-vod`。设置 `GATEWAY_VOD=off` 可退回 501
* `/live/jsmpeg/<camera>` 不受摄像头级权限约束，受限角色仍可看到该路画面（后端既有行为，只改接入层无法覆盖）
* 内网直连 1984（go2rtc API）不经过网关，无鉴权
* 语义搜索依赖本地 `jinaai/jina-clip-v1`（`config/model_cache`，约 350 MB）。`huggingface.co` 在本机网络不可达，`inner.sh` 默认把 `HF_ENDPOINT` 指向 `https://hf-mirror.com`；首次启动会下载模型，下载完成前 embeddings 进程会重启几次
* `/api/logs/myVision` 返回 500，镜像里的日志来自 s6 管道（`/dev/shm/logs`），本地没有这层
* 摄像头 `demo` / `cam2` 播放循环 mp4 文件，不是真实 RTSP 源；`webcam` 是真实 V4L2 设备，切换方式与限制见上文「摄像头来源」
