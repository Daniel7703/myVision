# Verification Record

Date: 2026-12-17

Commands run from the repository root with `.venv` backend Python,
`/home/peng/ojw/bin/python` sidecar Python, and Node 22.

- `scripts/run-regression-tests.sh fast-backend`: 292 tests across 8 targeted
  modules passed (`test_regression_hardening` 5, `test_chat_attachments` 29,
  `test_local_video` 77, `test_http_local_video` 31, `test_http_camera` 4,
  `test_genai_providers` 115, `test_audio_transcription_genai` 21,
  `test_audio_event_retention` 10).
- `scripts/run-regression-tests.sh fast-frontend`: TypeScript check, eslint,
  E2E spec lint (77 files), config enum/language/branding checks passed; 48
  node unit tests passed, including new config enum missing-key script tests.
- `scripts/run-regression-tests.sh sidecar`: 171 sidecar tests passed.
- `scripts/run-regression-tests.sh e2e`: build succeeded; key Playwright specs
  passed (40 passed, 2 skipped) including new tracking config failure/retry,
  language-menu enum switch, chat multimodal streaming.
- `bash .devrun/test-prepare-audio-model.sh` (also covered by backend
  regression test): all offline audio model preparation checks passed.
- `openspec validate regression-test-hardening --type change --strict --json`:
  passed.
- `scripts/check-openspec.sh`: all active changes and main specs passed strict
  validation.
