# Verification

## Summary

| 维度 | 结果 |
|---|---|
| Completeness | 11/11 tasks，4/4 requirements |
| Correctness | 4/4 requirements 有实现证据，7/7 scenarios 已实测 |
| Coherence | design D1~D5 全部遵循；D3 依据实测改写并留档 |

结论：无 CRITICAL，2 项 WARNING（红外源受硬件限制不可用于检测、设备独占导致的启动顺序约束）。可归档。

## 环境

| 项 | 值 |
|---|---|
| 主机显卡 / 摄像头 | HP HD Camera（`/dev/video0` MJPEG 1280x720）、HP HD Camera IR（`/dev/video2` gray 640x360） |
| 后端 | Python 3.11 + 现有 `.devrun` 沙箱（minirot + chroot + 用户命名空间） |
| 转码 | go2rtc `exec:` 源调用 `.devrun/webcam-src.sh`，libx264 veryfast |
| 摄像头配置 | `webcam`：detect 1280x720@5fps + record 连续 1 天，与 `demo` / `cam2` 并存 |

## 需求与实现映射

| Requirement | 实现位置 | 说明 |
|---|---|---|
| 摄像头设备在沙箱内可用 | `.devrun/up.sh:68-92` | `WEBCAM_DEV` 选定节点后统一 bind 到沙箱 `/dev/video0`，切换源只改环境变量 |
| 统一转换为 h264 RTSP | `.devrun/webcam-src.sh:1-22`、`.devrun/go2rtc.yaml:16` | `exec:` 源声明输入格式，输出固定 `-c:v libx264`，RTSP 由 go2rtc 提供 |
| 可选源与编码参数 | `.devrun/up.sh:76-87`、`.devrun/webcam-args` | 彩色写 `mjpeg 1280x720@15`，红外写 `gray 640x360@30`；`webcam-src.sh` 读该文件拼接命令 |
| 与现有演示摄像头并存 | `config/config.yml:58`、`.devrun/go2rtc.yaml` | `webcam` 消费 `rtsp://127.0.0.1:8554/webcam`，`demo` / `cam2` 的 mp4 循环流保持不变 |

## 场景验证

| Scenario | 验证方式 | 结果 |
|---|---|---|
| 沙箱内打开摄像头 | `WEBCAM_DEV=/dev/video0 ./.devrun/up.sh validate` | `已绑定摄像头节点 /dev/video0 -> /dev/video0`，配置校验通过 |
| 未暴露设备时行为明确 | `WEBCAM_DEV=/dev/video9 ./.devrun/up.sh validate` | 输出“找不到摄像头节点 /dev/video9，webcam 摄像头将不可用”，并说明 demo/cam2 不受影响；校验仍通过 |
| Frigate 消费该流 | `/api/stats`、`myVision.log` | `webcam` fps 5.1 / det 9.2，`Camera processor started for webcam`、`Capture process started for webcam`，无 ffmpeg 断流重连 |
| 输入格式协商 | `ffprobe rtsp://127.0.0.1:8554/webcam` | 彩色 `h264 1280x720 15/1`；红外 `h264 640x360 15/1`（提交 30fps，设备协商到 15fps） |
| 切换到红外源 | `WEBCAM_DEV=/dev/video2 ./.devrun/up.sh` | 日志 `摄像头输入参数: 灰度 640x360@30（红外）`，流参数随之改变；画面为黑帧（见限制） |
| 调整编码参数 | 改 `webcam-src.sh` 的输出参数 | 编码参数集中在脚本，输入参数集中在 `webcam-args`，两者解耦 |
| 两路同时运行 | `/api/stats` | demo 5.3 / cam2 5.3 / webcam 5.1 fps 同时在线，推理 16.39ms |

## 行为实测

| 项 | 数据 |
|---|---|
| 真实检测 | 事件 `1795517341.702727-lnizwj`，label `person`，score 0.6758，top_score 0.7109，快照检测框标注 `person: 67%` |
| 录像分片 | `debug/recordings/2026-11-24/10/webcam/52.56.mp4`，h264 1280x720，9.98s，1 997 332 字节 |
| 回放 | `/vod/webcam/start/<S>/end/<E>/master.m3u8` 200（0.185s），7 个分片；`seg0.m4s` 200，658 807 字节 |
| UI | 首页三路 tile 全部出画面，`video.readyState=4`、`paused=false`，console 无错误 |
| 资源占用 | 转码 ffmpeg 49.3% 单核 + 139MB；`process:webcam` 2.5% + 250MB；`capture:webcam` 0.6% + 214MB，合计约 0.52 核 |
| 红外亮度 | `signalstats YAVG` 红外 1.77993，彩色 108.859 |

## 观察与限制

- **红外源不可用于检测**：`HP HD Camera IR Camera` 是 Windows Hello 专用设备，红外补光/投射器只在认证过程中开启，Linux 下常开采集得到全黑帧，`detection_fps=0`。切换机制本身已验证，任务 4.3 按“机制可用、硬件受限”结案，design.md 中的 Open Question 就此关闭。
- **设备独占**：`/dev/video0` 同时只允许一个采集者。go2rtc 持有设备期间，其他进程（包括宿主机 ffmpeg 调试命令）会打开失败，需要在排查前先停 Frigate 再停 go2rtc。
- **go2rtc `ffmpeg:` 源会丢输入参数**：`#input_format=` 一类的 v4l2 参数只作用于输出侧，实测被忽略并退回自动协商，因此改用 `exec:` 包一层脚本显式传参。
- **detect 分辨率固定 1280x720**：红外源实际 640x360，Frigate 会缩放后再推理，多一次缩放开销但不报错；为保持切回彩色时无需改配置，未做动态调整。
- **沙箱内设备名固定**：无论选彩色还是红外，沙箱里都是 `/dev/video0`，好处是 go2rtc 配置不用跟随变化，代价是日志与 `fuser` 排查时需注意宿主机上的真实节点名。
