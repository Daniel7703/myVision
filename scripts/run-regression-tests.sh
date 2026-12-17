#!/usr/bin/env bash
# Layered, deterministic regression commands. Every command exits non-zero on
# failure and never reads the user's config/config.yml or calls external APIs.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

unset HTTP_PROXY HTTPS_PROXY ALL_PROXY FRIGATE_CONFIG_FILE || true
export PYTHONHASHSEED=0
export TZ=UTC

BACKEND_PYTHON="${FRIGATE_PYTHON:-$ROOT/.venv/bin/python}"
if [ ! -x "$BACKEND_PYTHON" ]; then
  BACKEND_PYTHON="$(command -v python3)"
fi

SIDECAR_PYTHON="${SIDECAR_PYTHON:-/home/peng/ojw/bin/python}"
if [ ! -x "$SIDECAR_PYTHON" ]; then
  SIDECAR_PYTHON="$(command -v python3)"
fi

usage() {
  cat <<'EOF'
Usage: scripts/run-regression-tests.sh <group> [group...]

Groups:
  fast-backend   Targeted backend regression modules (no network/user config)
  fast-frontend  TypeScript, lint, and node unit tests (no browser)
  sidecar        Chat agent sidecar contract tests
  e2e            Build the web app and run key Playwright specs
  fast           fast-backend + fast-frontend + sidecar
  backend-full   Full python3 -u -m frigate.test suite
  e2e-full       Build and run the full Playwright suite
  all            fast + backend-full + e2e
EOF
}

run_backend_module() {
  local module="$1"
  printf '\n[regression] %s -m unittest %s\n' "$BACKEND_PYTHON" "$module"
  "$BACKEND_PYTHON" -u -m unittest "$module"
}

run_fast_backend() {
  run_backend_module frigate.test.test_regression_hardening
  run_backend_module frigate.test.test_chat_attachments
  run_backend_module frigate.test.test_local_video
  run_backend_module frigate.test.http_api.test_http_local_video
  run_backend_module frigate.test.http_api.test_http_camera
  run_backend_module frigate.test.test_genai_providers
  run_backend_module frigate.test.test_audio_transcription_genai
  run_backend_module frigate.test.test_audio_event_retention
}

run_fast_frontend() {
  printf '\n[regression] web: tsc, lint, node unit tests\n'
  (
    cd "$ROOT/web"
    npm exec tsc -- --noEmit
    npm run lint
    node --experimental-strip-types --test e2e/unit/*.test.ts
  )
}

run_sidecar() {
  printf '\n[regression] sidecar: %s -m unittest discover\n' "$SIDECAR_PYTHON"
  (
    cd "$ROOT/docker/chat-agent"
    "$SIDECAR_PYTHON" -m unittest discover -s tests -t .
  )
}

run_e2e() {
  printf '\n[regression] web: build and key Playwright specs\n'
  (
    cd "$ROOT/web"
    npm run e2e:build
    npx playwright test \
      --config e2e/playwright.config.ts \
      e2e/specs/tracking-details-errors.spec.ts \
      e2e/specs/settings/config-enum-i18n.spec.ts \
      e2e/specs/hls-audio-policy.spec.ts \
      e2e/specs/chat-media-attachments.spec.ts \
      e2e/specs/local-video-live-audio.spec.ts \
      e2e/specs/live-transcription-sync.spec.ts
  )
}

run_backend_full() {
  printf '\n[regression] full backend tests\n'
  "$BACKEND_PYTHON" -u -m frigate.test
}

run_e2e_full() {
  printf '\n[regression] full web E2E tests\n'
  (
    cd "$ROOT/web"
    npm run e2e:build
    npm run e2e
  )
}

if [ "$#" -eq 0 ]; then
  usage
  exit 2
fi

for group in "$@"; do
  case "$group" in
    fast-backend) run_fast_backend ;;
    fast-frontend) run_fast_frontend ;;
    sidecar) run_sidecar ;;
    e2e) run_e2e ;;
    fast)
      run_fast_backend
      run_fast_frontend
      run_sidecar
      ;;
    backend-full) run_backend_full ;;
    e2e-full) run_e2e_full ;;
    all)
      run_fast_backend
      run_fast_frontend
      run_sidecar
      run_backend_full
      run_e2e
      ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Unknown regression group: $group" >&2
      usage >&2
      exit 2
      ;;
  esac
done
