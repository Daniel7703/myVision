#!/usr/bin/env bash
# Scripted verification for prepare-audio-model.sh (no network required).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/.devrun/prepare-audio-model.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

pass() {
  printf 'PASS: %s\n' "$1"
}

sha256_file() {
  sha256sum "$1" | awk '{print $1}'
}

# Existing valid model succeeds without download.
existing="$tmp/existing.tflite"
printf 'valid-yamnet-fixture' > "$existing"
existing_sha="$(sha256_file "$existing")"
FRIGATE_AUDIO_MODEL_PATH="$existing" \
FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
FRIGATE_AUDIO_MODEL_SKIP_DOWNLOAD=1 \
"$SCRIPT"
FRIGATE_AUDIO_MODEL_PATH="$existing" \
FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
"$SCRIPT" --verify-only
pass "existing valid model verifies"

# Missing model with skip option warns and succeeds, but does not verify/mount.
missing="$tmp/missing.tflite"
if ! FRIGATE_AUDIO_MODEL_PATH="$missing" FRIGATE_AUDIO_MODEL_SKIP=1 "$SCRIPT" >"$tmp/skip.out" 2>&1; then
  echo "expected skip to succeed" >&2
  cat "$tmp/skip.out" >&2
  exit 1
fi
grep -q '警告' "$tmp/skip.out"
if FRIGATE_AUDIO_MODEL_PATH="$missing" FRIGATE_AUDIO_MODEL_SKIP=1 "$SCRIPT" --verify-only >/dev/null 2>&1; then
  echo "skip should not make missing model valid" >&2
  exit 1
fi
pass "skip option warns and leaves model unmounted"

# Missing model with network download disabled fails with actionable message.
if FRIGATE_AUDIO_MODEL_PATH="$missing" FRIGATE_AUDIO_MODEL_SKIP_DOWNLOAD=1 "$SCRIPT" >"$tmp/missing.out" 2>&1; then
  echo "expected missing model with skip-download to fail" >&2
  exit 1
fi
grep -q '音频模型缺失' "$tmp/missing.out"
grep -q 'FRIGATE_AUDIO_MODEL_PATH' "$tmp/missing.out"
pass "missing model fails clearly and suggests pre-seeding"

# Corrupt existing model fails unless explicitly skipped.
corrupt="$tmp/corrupt.tflite"
printf 'not-a-valid-model' > "$corrupt"
if FRIGATE_AUDIO_MODEL_PATH="$corrupt" \
  FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
  FRIGATE_AUDIO_MODEL_SKIP_DOWNLOAD=1 "$SCRIPT" >"$tmp/corrupt.out" 2>&1; then
  echo "expected corrupt model to fail" >&2
  exit 1
fi
grep -q '校验失败' "$tmp/corrupt.out"
if ! FRIGATE_AUDIO_MODEL_PATH="$corrupt" \
  FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
  FRIGATE_AUDIO_MODEL_SKIP=1 "$SCRIPT" >"$tmp/corrupt-skip.out" 2>&1; then
  echo "expected explicit skip to allow corrupt model" >&2
  cat "$tmp/corrupt-skip.out" >&2
  exit 1
fi
grep -q '警告' "$tmp/corrupt-skip.out"
if FRIGATE_AUDIO_MODEL_PATH="$corrupt" \
  FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
  "$SCRIPT" --verify-only >/dev/null 2>&1; then
  echo "corrupt model must not verify" >&2
  exit 1
fi
pass "corrupt model fails validation and supports explicit skip warning"

# Clean directory installs from a local tflite source via atomic write.
dest="$tmp/clean/cpu_audio_model.tflite"
FRIGATE_AUDIO_MODEL_PATH="$dest" \
FRIGATE_AUDIO_MODEL_URL="$existing" \
FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
"$SCRIPT"
cmp -s "$existing" "$dest"
[ "$(stat -c '%a' "$dest")" = "600" ]
FRIGATE_AUDIO_MODEL_PATH="$dest" \
FRIGATE_AUDIO_MODEL_SHA256="$existing_sha" \
"$SCRIPT" --verify-only
pass "clean model directory installs and verifies local model"

# Clean directory extracts a tar.gz archive (YamNet download format).
archive_dir="$tmp/archive-src"
mkdir -p "$archive_dir"
printf 'valid-yamnet-archive-fixture' > "$archive_dir/1.tflite"
archive="$tmp/yamnet.tar.gz"
tar -czf "$archive" -C "$archive_dir" 1.tflite
archive_sha="$(sha256_file "$archive_dir/1.tflite")"
dest_archive="$tmp/clean-archive/cpu_audio_model.tflite"
FRIGATE_AUDIO_MODEL_PATH="$dest_archive" \
FRIGATE_AUDIO_MODEL_URL="$archive" \
FRIGATE_AUDIO_MODEL_SHA256="$archive_sha" \
"$SCRIPT"
cmp -s "$archive_dir/1.tflite" "$dest_archive"
pass "clean model directory extracts tar.gz model archive"

# Mismatched checksum fails without leaving the destination behind.
dest_bad="$tmp/bad-hash/cpu_audio_model.tflite"
if FRIGATE_AUDIO_MODEL_PATH="$dest_bad" \
  FRIGATE_AUDIO_MODEL_URL="$existing" \
  FRIGATE_AUDIO_MODEL_SHA256="0000000000000000000000000000000000000000000000000000000000000000" \
  "$SCRIPT" >"$tmp/bad-hash.out" 2>&1; then
  echo "expected checksum mismatch to fail" >&2
  exit 1
fi
[ ! -e "$dest_bad" ]
pass "checksum mismatch fails and does not leave a model file"

if [ -s "$ROOT/.devrun/models/cpu_audio_model.tflite" ]; then
  "$SCRIPT" --verify-only
  pass "repository YAMNet model verifies"
fi

echo "All audio model preparation checks passed."
