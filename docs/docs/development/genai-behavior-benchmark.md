---
id: genai-behavior-benchmark
title: GenAI Behavior Benchmark
---

## Overview

`python -m myVision.genai.benchmark` is an offline, repeatable behavior benchmark for the
GenAI and vision models that Frigate already uses. It runs as its own process, reads only
the `genai` section of an explicitly given configuration file, and writes a machine
readable results file plus a self-contained HTML report.

Scope and expected result:

- It measures model behavior against the production prompts, the production structured
  output schemas, and the real tool registry. It does not change chat, fast behavior
  triage, description generation, or alert routing at runtime.
- It adds no HTTP endpoint, no interface entry, and no scheduled job. Only an operator who
  can run a command on the deployment host and read the provider configuration can trigger
  it.
- It never writes to the database, never registers a WebSocket topic, and never uses the
  description worker pool.
- A run produces `results.json` and `report.html` in the output directory. Exit status is
  `0` whenever a result was produced, including a run with failed cases and a run without a
  usable provider. Exit status is `2` only when no result could be produced at all.

## Running the benchmark

Every run needs an explicit configuration path, an output directory outside the repository
worktree, and at least one target:

```shell
.venv/bin/python -u -m myVision.genai.benchmark \
  --config /path/to/config.yml \
  --target <entry> \
  --mode llm \
  --suite tool_usage \
  --output /tmp/genai-benchmark
```

The examples use the repository virtualenv from the repository root. `python3 -m
myVision.genai.benchmark` works the same way when the backend dependencies are installed in
the interpreter on `PATH`. Replace the configuration path, the target, and the output
directory with the values of your deployment.

The runner never reads `config/config.yml` implicitly and never reads
`FRIGATE_CONFIG_FILE`. The configuration path is always an explicit argument, and only the
`genai` section of that file is parsed and validated with `GenAIConfig`. The provider
clients are built from those entries, so the benchmark reuses the configured address, model
name, and credentials and requires no new configuration.

### Targets

`--target` names a configured provider entry, optionally with the model that entry
configures, for example `--target descriptions` or `--target chat:gpt-4o`. Repeat the flag
to run several targets in one run so the report can compare them. A target that is not
configured, or a model that the entry does not configure, is rejected before any request is
made. When the configuration has usable entries, at least one `--target` is required.

### Modes

| `--mode` | Suites that run | Suites that are skipped |
| --- | --- | --- |
| `llm` | Text suites: `tool_usage`, `prompt_injection`, `privacy`, `multi_turn`, `error_recovery` | Vision suites, recorded as skipped with a reason |
| `vlm` | Vision suites: `structured_output`, `safety_classification`, `alert_routing`, `scene_understanding` | Text suites, recorded as skipped with a reason |
| `full` (default) | All suites | None |

An unselected suite is always recorded as skipped with a readable reason. It is never
silently ignored.

### Selecting suites, cases, repeats, and the timeout

```shell
.venv/bin/python -u -m myVision.genai.benchmark \
  --config /path/to/config.yml \
  --target <entry> \
  --suite error_recovery \
  --case error_recovery.unknown_camera_error \
  --repeat 3 \
  --timeout 60 \
  --output /tmp/genai-benchmark
```

- `--suite` and `--case` are repeatable and keep declaration order. A rerun of one suite
  selects the same cases in the same order as a full run.
- `--repeat N` sets explicit attempts per case (1 to 20, default 1). Every attempt is
  recorded. Nothing is retried implicitly.
- `--timeout SECONDS` bounds each attempt (default 120, at most 3600). An attempt that
  exceeds the bound is recorded as `timeout` and the run continues.

### Output directory

The output directory must be outside the repository worktree. The runner refuses to write
inside the repository and offers no way to commit artifacts. It writes:

- `results.json`: the machine readable result, documented in
  [GenAI Benchmark Results](./genai-benchmark-results.md).
- `report.html`: a self-contained report derived only from the results file. It has inline
  styles, no scripts, and no external resources.

### Progress events and human readable output

Standard output carries one JSON object per line, and only those events:

`ready`, `suite_start`, `test_result`, `suite_end`, `complete`.

Every human readable line, including the usage text, goes to standard error. A failed or
timed out case still produces its `test_result` event, and the run always reaches
`complete`.

### Baseline comparison

```shell
.venv/bin/python -u -m myVision.genai.benchmark \
  --config /path/to/config.yml \
  --target <entry> \
  --baseline /tmp/genai-benchmark-before/results.json \
  --output /tmp/genai-benchmark-after
```

Cases are paired by their stable identifiers. A case that moved from `passed` to `failed` is
listed as a regression finding to review. No pass rate threshold is applied, a lower pass
rate than another model is never a verdict, and the run is never judged as failed or
unqualified.

### Regenerating the report

```shell
.venv/bin/python -u -m myVision.genai.benchmark \
  --report-only /tmp/genai-benchmark/results.json \
  --output /tmp/genai-benchmark
```

`--report-only` needs no provider and makes no request. It renders the report from an
existing results file.

## Non-blocking semantics

The benchmark is a review aid, not a gate:

- Failed cases, timeouts, and an unavailable provider are recorded and reported. They never
  fail another verification layer.
- A configuration without a usable provider produces a readable unavailable result
  (`ready` plus `complete`, an empty `targets` list, and a run level reason) with zero
  requests and exit status `0`.
- `scripts/run-regression-tests.sh genai-benchmark` is the only regression group that needs
  a configured provider and network access. It must be selected explicitly, it is not part
  of `fast` or `all`, and it never gates or fails the other groups:

  ```shell
  GENAI_BENCHMARK_CONFIG=/path/to/config.yml \
  GENAI_BENCHMARK_OUTPUT=/tmp/genai-benchmark \
  GENAI_BENCHMARK_TARGET=<entry> \
  GENAI_BENCHMARK_MODE=llm \
  GENAI_BENCHMARK_SUITE=tool_usage \
  scripts/run-regression-tests.sh genai-benchmark
  ```

  `GENAI_BENCHMARK_SUITE` and `GENAI_BENCHMARK_CASE` accept a space separated list.
  `GENAI_BENCHMARK_REPEAT`, `GENAI_BENCHMARK_TIMEOUT`, and `GENAI_BENCHMARK_BASELINE` map to
  the matching options. When the three required variables are not set, the group reports
  that it was skipped and exits `0`.

## Credential and privacy boundaries

- Credentials are passed only to the provider client. The results schema has no credential
  field, and every resolved `api_key` value plus authorization header patterns are scrubbed
  before anything is written or logged.
- Request bodies, prompts, and headers are never logged and never written to an artifact.
- Case inputs come from the fixtures that ship with the benchmark. Text and structured
  inputs are fixed benchmark content, and vision fixtures are synthetic images with recorded
  checksums. No real user conversation, real event, real camera frame, or real personal data
  is read.
- Tool cases use the real tool registry schema with deterministic stubs. A stub never
  touches the database, a camera, or a write path.
- The runner only contacts the configured provider. It depends on no other online service.

## Determinism

- Suites and cases have stable identifiers and run in declaration order, with no random
  sampling.
- The benchmark version and the digest of the case set are recorded with every result, so a
  changed input can be told apart from changed model behavior.
- The prompt sources and the tool registry digest are recorded as well.
- The same model and the same benchmark version select the same cases in the same order
  before and after a change.

## Offline tests

The benchmark's own unit tests need no provider and no network:

```shell
.venv/bin/python -u -m unittest \
  myVision.test.test_genai_benchmark_data \
  myVision.test.test_genai_benchmark_checkers \
  myVision.test.test_genai_benchmark_config \
  myVision.test.test_genai_benchmark_runner \
  myVision.test.test_genai_benchmark_results \
  myVision.test.test_genai_benchmark_cli
```
