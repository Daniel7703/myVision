# Tasks

## 1. 设备暴露

- [x] 1.1 在 `.devrun/up.sh` 的 `/dev` 挂载流程中绑定所选摄像头节点（默认 `video0`，可选 `video2`），验证重新进入沙箱后 `ffmpeg -f v4l2 -frames:v 1 -f null -` 取帧成功
  - 沙箱内统一绑定为 `/dev/video0`，节点由 `WEBCAM_DEV` 选择，go2rtc 配置不需要跟着改
  - 启动日志：`[devrun] 已绑定摄像头节点 /dev/video0 -> /dev/video0`
  - 取帧能力由沙箱内的 go2rtc 转码进程验证：`ffprobe rtsp://127.0.0.1:8554/webcam` 得到 h264 1280x720，producer 常驻不退出
- [x] 1.2 未暴露设备时给出明确日志，验证注释掉绑定后启动日志出现可定位的错误信息且其他摄像头不受影响
  - `WEBCAM_DEV=/dev/video9 ./.devrun/up.sh validate` 输出：
    `[devrun] 找不到摄像头节点 /dev/video9，webcam 摄像头将不可用` 与 `[devrun] demo 与 cam2 使用 mp4 文件输入，不受影响`，随后配置校验通过

## 2. go2rtc 转码流

- [x] 2.1 在 `.devrun/go2rtc.yaml` 增加 `webcam` 流，显式声明 `input_format=mjpeg`、分辨率、帧率与 `video=h264`，验证 `ffprobe rtsp://127.0.0.1:8554/webcam` 报告 h264 编码且分辨率符合配置
  - 实测发现 go2rtc 的 `ffmpeg:` 源会忽略输入侧参数（实际执行 `ffmpeg -i /dev/video0`，编码帧率变成 30），改为 `exec:` 完全显式，输入参数由 `.devrun/webcam-args` 提供，输出统一 libx264
  - `ffprobe` 结果：`codec_name=h264 width=1280 height=720 avg_frame_rate=15/1`，与配置一致
- [x] 2.2 验证 go2rtc 子进程能找到 ffmpeg（PATH 继承），失败时日志能直接指向可执行文件缺失而不是模糊错误
  - go2rtc 由 `inner.sh` 启动，继承了 `PATH=/usr/local/sbin:...:/bin`，`exec:` 源直接调用 `ffmpeg` 成功
  - `.devrun/webcam-src.sh` 在参数文件缺失时显式报错 `缺少 .../webcam-args，无法确定摄像头输入参数` 并退出，错误会落在 `.devrun/logs/go2rtc.log`

## 3. Frigate 摄像头接入

- [x] 3.1 在 `config/config.yml` 新增消费该 RTSP 的摄像头（detect+record，保留现有 demo 摄像头），验证 `./.devrun/up.sh validate` 输出配置有效
  - 新增 `cameras.webcam`，输入 `rtsp://127.0.0.1:8554/webcam`，roles `[detect, record]`，`*** Your config file is valid. ***`
- [x] 3.2 启动后验证 `/api/stats` 中两路摄像头均在线、检测器推理时间在合理范围、无 ffmpeg 断流重连
  - 三路均在线：demo / cam2 / webcam 各 5fps，webcam `detection_fps` 约 9，推理 16.39ms
  - `grep -icE "ffmpeg.*error|restarting ffmpeg|no frames" .devrun/logs/myVision.log` → 0

## 4. 行为验证与源切换

- [x] 4.1 验证真实画面能产生检测事件，事件快照中包含人物检测框
  - 事件 `1795517341.702727-lnizwj`，label=person，score 0.6758，top_score 0.7109，has_clip / has_snapshot 均为 true
  - 快照 `/tmp/opencode/webcam-snap.jpg` 可见真实办公室画面与 `person: 67%` 检测框
- [x] 4.2 验证录像分片有内容且可通过回放页面播放（依赖 `/vod` change 完成后）
  - 分片 `debug/recordings/2026-11-24/10/webcam/52.56.mp4` 为 h264 1280x720、9.98s、1997332 字节
  - `/vod/webcam/start/<S>/end/<E>/master.m3u8` 200（0.185s），7 个分片，`seg0.m4s` 200 / 658807 字节
- [x] 4.3 把源切换到红外节点，验证画面来源改变、检测仍可用，并记录红外画面下的置信度差异
  - `WEBCAM_DEV=/dev/video2` 启动，日志 `摄像头输入参数: 灰度 640x360@30（红外）`，`ffprobe` 得到 h264 640x360
  - 画面来源确实切换，但该 IR 相机是 Windows Hello 专用，Linux 下没有补光：抓帧全黑，`signalstats YAVG` 为 1.78（彩色 108.86），`detection_fps=0`，无法产生检测事件
  - 结论按硬件限制记录，切换机制本身已验证；Open Question 关闭说明见 verification.md
- [x] 4.4 测量单路摄像头带来的额外 CPU 与内存占用，验证在机器可承受范围内
  - go2rtc 侧 ffmpeg 转码 49.3% 单核 / 139 MB；`myVision.process:webcam` 2.5% / 250 MB；`myVision.capture:webcam` 0.6% / 214 MB
  - 合计约 0.52 核、约 300 MB 增量 RSS，20 核机器上占比约 2.6%
- [x] 4.5 在 `.devrun/README.md` 记录设备独占约束、切换源的方式与停止顺序（先停 go2rtc 再释放设备）
  - 新增「摄像头来源」章节：设备独占检查、`WEBCAM_DEV` 切换、参数文件机制、资源占用、红外限制

## Workflow follow-up

- 按项目要求归档该 change，并确认 `openspec validate --all` 通过
