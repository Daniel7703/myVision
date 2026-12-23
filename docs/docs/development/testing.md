---
id: testing
title: Testing And Regression Baseline
---

## Layered verification

Run the smallest group that covers a change, then run the broader group before
submitting. Groups are defined in `scripts/run-regression-tests.sh`; every command
prints the executed command, exits non-zero on failure, and does not read
`config/config.yml` or call external APIs.

| Command | Scope | Expected result |
| --- | --- | --- |
| `scripts/run-regression-tests.sh fast-backend` | Targeted backend regression modules (chat attachments, detect FPS/local video, GenAI ASR, audio retention, audio model preparation) | `OK`; failure exits non-zero |
| `scripts/run-regression-tests.sh fast-frontend` | TypeScript check, web lint (eslint, E2E lint, enum/language/branding checks), node unit tests under `web/e2e/unit` | all checks and tests pass |
| `scripts/run-regression-tests.sh sidecar` | Chat agent sidecar contract tests (`docker/chat-agent/tests`) | `OK` |
| `scripts/run-regression-tests.sh e2e` | Production build plus key Playwright specs (tracking errors, config enum i18n, HLS audio, chat attachments, local video audio, live transcription) | all desktop/mobile projects pass (strict error mode is opt-in via `E2E_STRICT_ERRORS=1`) |
| `scripts/run-regression-tests.sh fast` | `fast-backend` + `fast-frontend` + `sidecar` | all pass |
| `scripts/run-regression-tests.sh backend-full` | Full `python3 -u -m myVision.test` suite | `OK` |
| `scripts/run-regression-tests.sh all` | Fast groups, full backend and key E2E | all pass |
| `scripts/run-regression-tests.sh genai-benchmark` | Offline GenAI behavior benchmark against a configured provider; explicit selection only, never part of `fast` or `all` | non-blocking: `results.json` and `report.html` are written for review and the group never fails or gates the other groups |
| `python3 scripts/check-openspec.sh` (with OpenSpec CLI in `PATH`) | Strict validation of active changes and main specs | all active changes pass |

`genai-benchmark` is the documented exception to the no-network rule: it is the only group
that needs a configured GenAI provider and network access, it must be selected explicitly,
and it is non-blocking. See [GenAI Behavior Benchmark](./genai-behavior-benchmark.md).

Individual shortcuts used while developing:

```shell
# Backend (from repository root; .venv is optional if dependencies are installed)
.venv/bin/python -u -m unittest myVision.test.test_regression_hardening
.venv/bin/ruff format myVision migrations docker *.py
.venv/bin/ruff check myVision migrations docker *.py

# Sidecar (needs sidecar dependencies such as openjiuwen)
cd docker/chat-agent && python -m unittest discover -s tests -t .

# Frontend
cd web
npm exec tsc -- --noEmit
npm run lint
node --experimental-strip-types --test e2e/unit/*.test.ts
npm run e2e:build && npx playwright test --config e2e/playwright.config.ts e2e/specs/chat-media-attachments.spec.ts

# Local audio model preparation (offline, no network)
bash .devrun/test-prepare-audio-model.sh
```

## Fixtures and determinism

- Backend tests build configs and media in temporary directories via
  `myVision/test/regression_helpers.py`. Tests wrap `load_labels` through
  `myVision/test/__init__.py` so `/labelmap.txt` and `/audio-labelmap.txt` fall
  back to the repository files on hosts without container root mounts.
- Never read the developer's `config/config.yml`, credentials, or network. Mock
  model, ASR, and push endpoints with `unittest.mock`; fixed timestamps come from
  `FIXED_EVENT_START` / `FIXED_EVENT_END`.
- Frontend E2E tests use `web/e2e/fixtures/frigate-test.ts` and factories under
  `web/e2e/fixtures/mock-data/`. Chat completion and attachment routes are shared
  through `web/e2e/helpers/chat-mocks.ts`; repeated API/WebSocket setups belong in
  existing `helpers/` modules instead of inline copies.
- Playwright spec titles/describes include `@mobile`, and intentional error tests
  declare `expectedErrors` instead of ignoring errors globally. Use
  `expect.poll`/`toPass` instead of `waitForTimeout`.
- Config enum localization checks run in `npm run lint` and can be tested
  against fixture locale trees with `FRIGATE_CONFIG_ENUM_LOCALES_ROOT` and
  `--allowlist`; missing keys outside the allowlist fail the check.

## Failure diagnostics

- Backend: run the failing module alone with `-v`; temporary fixtures are
  removed automatically, and secret redaction tests assert credentials never
  appear in logs.
- Playwright: failure screenshots, traces on first retry, `failure-diagnostics.txt`
  (test title, project, page URL, collected errors) and `collected-errors.txt` are
  attached to the report. Set `E2E_STRICT_ERRORS=1` (opt-in, useful for specs with
explicit error allowlists) to fail on any unexpected console/page error or
  same-origin failed request.
- A bug fix must add or update a repository test (backend, unit, or E2E) and
  record the command and result here or in the change verification notes. If a
  fix cannot be automated, document explicit manual steps and the reason.

## Baseline results

Recorded on 2026-12-17 in the repository root with `.venv` backend Python,
`/home/peng/ojw/bin/python` sidecar Python, and Node 22:

| Group | Result |
| --- | --- |
| `scripts/run-regression-tests.sh fast-backend` | 292 tests pass across 8 targeted modules |
| `scripts/run-regression-tests.sh fast-frontend` | TypeScript and web lint pass; 48 node unit tests pass |
| `scripts/run-regression-tests.sh sidecar` | 171 sidecar tests pass |
| `scripts/run-regression-tests.sh e2e` | 40 passed, 2 skipped across 42 desktop/mobile cases; intentional error tests use `expectedErrors` |
| `bash .devrun/test-prepare-audio-model.sh` | `All audio model preparation checks passed.` |
