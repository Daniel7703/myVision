#!/usr/bin/env bash
# 在无 root / 无 Docker 环境下以用户命名空间 + chroot 的方式运行 Frigate。
# 用法:
#   .devrun/up.sh            # 启动 go2rtc + myVision 后端
#   .devrun/up.sh shell      # 进入容器化 shell
set -euo pipefail

P="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NR=/tmp/frigate-root

if [[ "${FRIGATE_IN_NS:-}" != "1" ]]; then
  mkdir -p "$P/config" "$P/debug" "$P/web/dist" "$P/.devrun/logs" "$P/.devrun/models" "$P/.devrun/bin"
  AUDIO_MODEL_PATH="${FRIGATE_AUDIO_MODEL_PATH:-$P/.devrun/models/cpu_audio_model.tflite}"
  if ! FRIGATE_AUDIO_MODEL_PATH="$AUDIO_MODEL_PATH" "$P/.devrun/prepare-audio-model.sh"; then
    echo "[devrun] 音频模型准备失败，已中止启动；可查看上方错误或使用 FRIGATE_AUDIO_MODEL_SKIP=1 显式跳过" >&2
    exit 1
  fi
  FRIGATE_IN_NS=1 exec unshare -rm --map-root-user --fork --pid -- bash "${BASH_SOURCE[0]}" "$@"
fi

# ---------- 构建迷你根文件系统 ----------
rm -rf "$NR"
mkdir -p "$NR"
mount -t tmpfs -o size=512m tmpfs "$NR"

for d in usr etc var home sys proc tmp srv opt run; do mkdir -p "$NR/$d"; done
for d in usr etc var home; do mount --bind "/$d" "$NR/$d"; done

# DNS 解析文件：/etc/resolv.conf 在本机是指向 /run/systemd/resolve/stub-resolv.conf
# 的符号链接，而 /run 没有绑定进沙箱，容器内就成了悬空链接。缺了它所有对外请求
# （GenAI、通知、版本检查）都会直接失败，日志里只看到 "Connection error."
RESOLV_TARGET="$(readlink -f /etc/resolv.conf 2>/dev/null || true)"
if [ -n "$RESOLV_TARGET" ] && [ -f "$RESOLV_TARGET" ] && [ ! -e "$NR/etc/resolv.conf" ]; then
  mkdir -p "$NR$(dirname "$RESOLV_TARGET")"
  : > "$NR$RESOLV_TARGET"
  mount --bind "$RESOLV_TARGET" "$NR$RESOLV_TARGET"
fi
# /proc 与 /sys 在用户命名空间内无法 bind，需要新的 pid 命名空间后再挂 proc
mount -t proc proc "$NR/proc"
mount -t tmpfs -o size=8m tmpfs "$NR/sys"
ln -s usr/bin "$NR/bin"
ln -s usr/sbin "$NR/sbin"
ln -s usr/lib "$NR/lib"
ln -s usr/lib64 "$NR/lib64"

# /dev: 逐个绑定设备节点（user namespace 内无法 mknod）
mkdir -p "$NR/dev"
mount -t tmpfs -o size=64m,mode=0755 tmpfs "$NR/dev"
for dev in null zero full random urandom tty; do
  [ -e "/dev/$dev" ] || continue
  : > "$NR/dev/$dev"
  mount --bind "/dev/$dev" "$NR/dev/$dev"
done
mkdir -p "$NR/dev/shm" "$NR/dev/pts"
mount --bind /dev/shm "$NR/dev/shm"
mount --bind /dev/pts "$NR/dev/pts" 2>/dev/null || true

# Intel 核显：OpenVINO 的 GPU 插件需要 /dev/dri 下的 card 与 render 节点。
# 宿主上没装 Intel OpenCL/Level Zero 时这些节点照常绑定，只是枚举不到 GPU。
for dri in /dev/dri/card1 /dev/dri/renderD128; do
  [ -e "$dri" ] || continue
  mkdir -p "$NR$(dirname "$dri")"
  : > "$NR$dri"
  mount --bind "$dri" "$NR$dri"
done

# Intel 核显的 OpenCL/Level Zero 驱动是解包在用户目录的（无需 root），
# 把库路径与 ICD 目录传给容器内的 OpenVINO，否则 GPU 插件枚举不到设备
INTEL_GPU_PREFIX="${INTEL_GPU_PREFIX:-$HOME/.local/intel-gpu}"
if [ -d "$INTEL_GPU_PREFIX/usr/lib/x86_64-linux-gnu/intel-opencl" ]; then
  export LD_LIBRARY_PATH="$INTEL_GPU_PREFIX/usr/lib/x86_64-linux-gnu:$INTEL_GPU_PREFIX/usr/lib/x86_64-linux-gnu/intel-opencl${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
  export OPENCL_VENDOR_PATH="$INTEL_GPU_PREFIX/etc/OpenCL/vendors"
fi

# 标准流符号链接，ffmpeg 预览接口会写 /dev/stdin、/dev/stdout
ln -sfn /proc/self/fd "$NR/dev/fd"
ln -sfn /proc/self/fd/0 "$NR/dev/stdin"
ln -sfn /proc/self/fd/1 "$NR/dev/stdout"
ln -sfn /proc/self/fd/2 "$NR/dev/stderr"

# Frigate 固定路径
mkdir -p "$NR/config" "$NR/media/frigate" "$NR/opt/frigate" "$NR/tmp/cache"
mount --bind "$P/config" "$NR/config"
mount --bind "$P/debug" "$NR/media/frigate"
mount --bind "$P" "$NR/opt/frigate"

# cpu 检测模型与标签文件（默认路径 /cpu_model.tflite、/labelmap.txt）
if [ -f "$P/.devrun/models/cpu_model.tflite" ]; then
  : > "$NR/cpu_model.tflite"
  mount --bind "$P/.devrun/models/cpu_model.tflite" "$NR/cpu_model.tflite"
fi

# 音频事件检测模型（默认路径 /cpu_audio_model.tflite）
AUDIO_MODEL_PATH="${FRIGATE_AUDIO_MODEL_PATH:-$P/.devrun/models/cpu_audio_model.tflite}"
if FRIGATE_AUDIO_MODEL_PATH="$AUDIO_MODEL_PATH" "$P/.devrun/prepare-audio-model.sh" --verify-only; then
  : > "$NR/cpu_audio_model.tflite"
  mount --bind "$AUDIO_MODEL_PATH" "$NR/cpu_audio_model.tflite"
else
  echo "[devrun] 警告：未找到有效的音频模型（$AUDIO_MODEL_PATH），不会挂载 /cpu_audio_model.tflite；音频事件检测不可用" >&2
fi

# sqlite-vec 扩展：SqliteVecQueueDatabase 只从 /usr/local/lib/vec0 加载，
# 官方镜像里预装了这个 .so，宿主系统没有。用 tmpfs 覆盖 /usr/local/lib 并放入
# 自带的 vec0.so，否则 embeddings 进程会反复因 "no such module: vec0" 崩溃
if [ -f "$P/.devrun/bin/vec0.so" ]; then
  mount -t tmpfs -o size=8m,mode=0755 tmpfs "$NR/usr/local/lib"
  cp "$P/.devrun/bin/vec0.so" "$NR/usr/local/lib/vec0.so"
  chmod 755 "$NR/usr/local/lib/vec0.so"
fi

for f in labelmap.txt audio-labelmap.txt; do
  if [ -f "$P/$f" ]; then
    : > "$NR/$f"
    mount --bind "$P/$f" "$NR/$f"
  fi
done

# 摄像头设备节点：默认彩色摄像头，切红外时用 WEBCAM_DEV=/dev/video2
# 沙箱内统一绑定为 /dev/video0，go2rtc 配置无需跟着改，切换只改这里的变量
WEBCAM_DEV="${WEBCAM_DEV:-/dev/video0}"
if [ -e "$WEBCAM_DEV" ]; then
  : > "$NR/dev/video0"
  mount --bind "$WEBCAM_DEV" "$NR/dev/video0"
  echo "[devrun] 已绑定摄像头节点 $WEBCAM_DEV -> /dev/video0"
  # 彩色与红外节点的像素格式和分辨率不同，输入侧参数随节点变化，
  # 输出侧（h264/RTP）由 webcam-src.sh 统一处理
  case "$WEBCAM_DEV" in
    */video2)
      WEBCAM_INPUT="-f v4l2 -input_format gray -video_size 640x360 -framerate 30 -i /dev/video0"
      echo "[devrun] 摄像头输入参数: 灰度 640x360@30（红外）"
      ;;
    *)
      WEBCAM_INPUT="-f v4l2 -input_format mjpeg -video_size 1280x720 -framerate 15 -i /dev/video0"
      echo "[devrun] 摄像头输入参数: MJPEG 1280x720@15（彩色）"
      ;;
  esac
  printf '%s\n' "$WEBCAM_INPUT" > "$P/.devrun/webcam-args"
else
  echo "[devrun] 找不到摄像头节点 $WEBCAM_DEV，webcam 摄像头将不可用" >&2
  echo "[devrun] demo 与 cam2 使用 mp4 文件输入，不受影响" >&2
  # 故意不删除 webcam-args：别的已运行实例可能正在用这个文件，
  # 设备真的缺失时由 webcam-src.sh 报错，不能让一次 validate 拖垮在跑的后端
fi

# 预检：config.yml 里指向本机 go2rtc 的 rtsp 端口必须和 go2rtc.yaml 的监听端口一致。
# 端口写错时 Frigate 不会报错退出，只会无限重试拉流，现场表现是实时画面全黑、fps=0。
if [ -f "$P/config/config.yml" ] && [ -f "$P/.devrun/go2rtc.yaml" ]; then
  GO2RTC_PORTS=$(grep -A2 '^rtsp:' "$P/.devrun/go2rtc.yaml" | grep -oE '":[0-9]+"' | tr -d '":' | tr '\n' ' ')
  for cport in $(grep -oE 'rtsp://(127\.0\.0\.1|localhost):[0-9]+' "$P/config/config.yml" | grep -oE '[0-9]+$' | sort -u); do
    case " $GO2RTC_PORTS " in
      *" $cport "*) ;;
      *)
        echo "[devrun] 警告：config/config.yml 引用了 rtsp://127.0.0.1:$cport，" >&2
        echo "[devrun] 但 go2rtc 只监听 $GO2RTC_PORTS（见 .devrun/go2rtc.yaml）。" >&2
        echo "[devrun] 这样摄像头拉不到流，实时画面会是黑的，请修正 inputs 的端口。" >&2
        ;;
    esac
  done
fi

exec chroot "$NR" /bin/bash /opt/frigate/.devrun/inner.sh "$@"
