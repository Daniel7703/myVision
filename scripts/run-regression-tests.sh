#!/usr/bin/env bash
# Layered, deterministic regression commands. Every command exits non-zero on
# failure and never reads the user's config/config.yml or calls external APIs.
# The genai-benchmark group is the documented exception: it must be selected
# explicitly, it is the only group that needs a configured provider and network
# access, and it is non-blocking, so it never gates or fails the other groups.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# The benchmark group is the only one that needs the network, so the proxy
# settings are kept aside for it instead of being dropped.
SAVED_HTTP_PROXY="${HTTP_PROXY:-}"
SAVED_HTTPS_PROXY="${HTTPS_PROXY:-}"
SAVED_ALL_PROXY="${ALL_PROXY:-}"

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
  backend-full   Full python3 -u -m myVision.test suite
  e2e-full       Build and run the full Playwright suite
  all            fast + backend-full + e2e
  genai-benchmark  Offline GenAI behavior benchmark against a configured provider

genai-benchmark is never part of fast or all. It is the only group that needs a
configured GenAI provider and network access, and it is non-blocking: it reports
findings for review and never gates or fails the other groups. Set
GENAI_BENCHMARK_CONFIG (explicit config path), GENAI_BENCHMARK_OUTPUT
(directory outside the repository worktree) and GENAI_BENCHMARK_TARGET
(configured provider entry, optionally entry:model) to run it; see
docs/docs/development/genai-behavior-benchmark.md.
EOF
}

run_backend_module() {
  local module="$1"
  printf '\n[regression] %s -m unittest %s\n' "$BACKEND_PYTHON" "$module"
  "$BACKEND_PYTHON" -u -m unittest "$module"
}

run_fast_backend() {
  run_backend_module myVision.test.test_regression_hardening
  run_backend_module myVision.test.test_chat_attachments
  run_backend_module myVision.test.test_local_video
  run_backend_module myVision.test.http_api.test_http_local_video
  run_backend_module myVision.test.http_api.test_http_camera
  run_backend_module myVision.test.test_genai_providers
  run_backend_module myVision.test.test_audio_transcription_genai
  run_backend_module myVision.test.test_audio_event_retention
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
  "$BACKEND_PYTHON" -u -m myVision.test
}

run_e2e_full() {
  printf '\n[regression] full web E2E tests\n'
  (
    cd "$ROOT/web"
    npm run e2e:build
    npm run e2e
  )
}

run_genai_benchmark() {
  printf '\n[regression] genai-benchmark: offline GenAI behavior benchmark\n'

  local config="${GENAI_BENCHMARK_CONFIG:-}"
  local output="${GENAI_BENCHMARK_OUTPUT:-}"
  local targets="${GENAI_BENCHMARK_TARGET:-}"

  if [ -z "$config" ] || [ -z "$output" ] || [ -z "$targets" ]; then
    printf '[regression] genai-benchmark: skipped (non-blocking); set GENAI_BENCHMARK_CONFIG, GENAI_BENCHMARK_OUTPUT and GENAI_BENCHMARK_TARGET to run it\n'
    return 0
  fi

  # The only group that needs the network, so the proxy settings the other
  # groups drop are restored for it. FRIGATE_CONFIG_FILE stays unset: the
  # runner only reads the explicitly given configuration path.
  if [ -n "$SAVED_HTTP_PROXY" ]; then export HTTP_PROXY="$SAVED_HTTP_PROXY"; fi
  if [ -n "$SAVED_HTTPS_PROXY" ]; then export HTTPS_PROXY="$SAVED_HTTPS_PROXY"; fi
  if [ -n "$SAVED_ALL_PROXY" ]; then export ALL_PROXY="$SAVED_ALL_PROXY"; fi

  local target_list=() suite_list=() case_list=()
  read -r -a target_list <<< "$targets"
  read -r -a suite_list <<< "${GENAI_BENCHMARK_SUITE:-}"
  read -r -a case_list <<< "${GENAI_BENCHMARK_CASE:-}"

  local args=(--config "$config" --output "$output")
  local value

  for value in "${target_list[@]}"; do
    args+=(--target "$value")
  done

  if [ -n "${GENAI_BENCHMARK_MODE:-}" ]; then
    args+=(--mode "$GENAI_BENCHMARK_MODE")
  fi

  for value in "${suite_list[@]}"; do
    args+=(--suite "$value")
  done

  for value in "${case_list[@]}"; do
    args+=(--case "$value")
  done

  if [ -n "${GENAI_BENCHMARK_REPEAT:-}" ]; then
    args+=(--repeat "$GENAI_BENCHMARK_REPEAT")
  fi

  if [ -n "${GENAI_BENCHMARK_TIMEOUT:-}" ]; then
    args+=(--timeout "$GENAI_BENCHMARK_TIMEOUT")
  fi

  if [ -n "${GENAI_BENCHMARK_BASELINE:-}" ]; then
    args+=(--baseline "$GENAI_BENCHMARK_BASELINE")
  fi

  printf '[regression] %s -u -m myVision.genai.benchmark %s\n' "$BACKEND_PYTHON" "${args[*]}"

  local status=0
  "$BACKEND_PYTHON" -u -m myVision.genai.benchmark "${args[@]}" || status=$?

  if [ "$status" -eq 0 ]; then
    printf '[regression] genai-benchmark: results in %s/results.json, report in %s/report.html\n' "$output" "$output"
    printf '[regression] genai-benchmark: findings are for review only and never gate or fail the other groups\n'
  else
    printf '[regression] genai-benchmark: no result was produced (exit %s); non-blocking, review the message above\n' "$status"
  fi

  return 0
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
    genai-benchmark) run_genai_benchmark ;;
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
