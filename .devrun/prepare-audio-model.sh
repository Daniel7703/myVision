#!/usr/bin/env bash
# Ensure the local audio event-detection model (YAMNet) is present and valid.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MODEL_PATH="${FRIGATE_AUDIO_MODEL_PATH:-$ROOT/.devrun/models/cpu_audio_model.tflite}"
MODEL_URL="${FRIGATE_AUDIO_MODEL_URL:-https://www.kaggle.com/api/v1/models/google/yamnet/tfLite/classification-tflite/1/download}"
MODEL_SHA256="${FRIGATE_AUDIO_MODEL_SHA256:-10c95ea3eb9a7bb4cb8bddf6feb023250381008177ac162ce169694d05c317de}"
SKIP_DOWNLOAD="${FRIGATE_AUDIO_MODEL_SKIP_DOWNLOAD:-0}"
SKIP_MISSING="${FRIGATE_AUDIO_MODEL_SKIP:-0}"

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    python3 - "$1" <<'PY'
import hashlib
import sys

digest = hashlib.sha256()
with open(sys.argv[1], "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
print(digest.hexdigest())
PY
  fi
}

verify_model() {
  local path="$1"
  [ -s "$path" ] || return 1
  if [ -n "$MODEL_SHA256" ]; then
    local actual
    actual="$(sha256_of "$path")"
    [ "$actual" = "$MODEL_SHA256" ]
  else
    return 0
  fi
}

verify_only=0
if [ "${1:-}" = "--verify-only" ]; then
  verify_only=1
fi

if verify_model "$MODEL_PATH"; then
  exit 0
fi

if [ "$verify_only" = "1" ]; then
  exit 1
fi

if [ -s "$MODEL_PATH" ]; then
  echo "[devrun] 音频模型校验失败：$MODEL_PATH 与预期校验值不匹配" >&2
  echo "[devrun] 可删除该文件后重试，或设置 FRIGATE_AUDIO_MODEL_SHA256 以匹配预置模型" >&2
  if [ "$SKIP_MISSING" = "1" ]; then
    echo "[devrun] 警告：FRIGATE_AUDIO_MODEL_SKIP=1，跳过音频模型校验，将不挂载有效的 /cpu_audio_model.tflite" >&2
    exit 0
  fi
  exit 1
fi

if [ "$SKIP_MISSING" = "1" ]; then
  echo "[devrun] 警告：FRIGATE_AUDIO_MODEL_SKIP=1，跳过音频模型准备；/cpu_audio_model.tflite 不会挂载，音频事件检测不可用" >&2
  exit 0
fi

if [ "$SKIP_DOWNLOAD" = "1" ]; then
  echo "[devrun] 音频模型缺失，且 FRIGATE_AUDIO_MODEL_SKIP_DOWNLOAD=1。音频事件检测需要可用的 /cpu_audio_model.tflite" >&2
  echo "[devrun] 可将模型预置到 $MODEL_PATH（FRIGATE_AUDIO_MODEL_PATH），或取消该变量后重试（允许网络下载）" >&2
  exit 1
fi

mkdir -p "$(dirname "$MODEL_PATH")"
tmp_dir="$(mktemp -d "${MODEL_PATH}.tmp.XXXXXX")"
cleanup() {
  rm -rf "$tmp_dir"
}
trap cleanup EXIT

archive="$tmp_dir/download"
echo "[devrun] 正在准备音频事件检测模型（YAMNet）..."
if [ -f "$MODEL_URL" ]; then
  cp "$MODEL_URL" "$archive"
elif command -v curl >/dev/null 2>&1; then
  if ! curl -fsSL --retry 3 --connect-timeout 15 "$MODEL_URL" -o "$archive"; then
    echo "[devrun] 错误：下载音频模型失败（URL=$MODEL_URL）" >&2
    echo "[devrun] 请检查网络，或通过 FRIGATE_AUDIO_MODEL_PATH 预置模型文件" >&2
    exit 1
  fi
elif command -v wget >/dev/null 2>&1; then
  if ! wget -qO "$archive" "$MODEL_URL"; then
    echo "[devrun] 错误：下载音频模型失败（URL=$MODEL_URL）" >&2
    echo "[devrun] 请检查网络，或通过 FRIGATE_AUDIO_MODEL_PATH 预置模型文件" >&2
    exit 1
  fi
else
  echo "[devrun] 错误：需要 curl 或 wget 下载音频模型；可设置 FRIGATE_AUDIO_MODEL_PATH 预置模型" >&2
  exit 1
fi

candidate=""
if tar -tzf "$archive" >/dev/null 2>&1; then
  mkdir -p "$tmp_dir/extract"
  tar -xzf "$archive" -C "$tmp_dir/extract"
  candidate="$(find "$tmp_dir/extract" -type f -name '*.tflite' -print -quit)"
else
  candidate="$archive"
fi

if [ -z "$candidate" ] || ! verify_model "$candidate"; then
  echo "[devrun] 错误：下载的音频模型无效或校验值不匹配（URL=$MODEL_URL）" >&2
  echo "[devrun] 请检查网络，或通过 FRIGATE_AUDIO_MODEL_PATH / FRIGATE_AUDIO_MODEL_SHA256 指定有效模型" >&2
  exit 1
fi

staged="$tmp_dir/model"
cp "$candidate" "$staged"
chmod 600 "$staged"
mv -f "$staged" "$MODEL_PATH"
echo "[devrun] 音频模型已就绪：$MODEL_PATH"
