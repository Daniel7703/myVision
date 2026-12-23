---
id: genai-benchmark-results
title: GenAI Benchmark Results And Report Fields
---

## Overview

A benchmark run writes two files into the output directory:

- `results.json`: the machine readable result. It is the only source of truth.
- `report.html`: a self-contained report rendered from `results.json`.

The report can be regenerated from a results file at any time with
`python3 -m myVision.genai.benchmark --report-only <results.json> --output <dir>`, and the
regenerated file is byte for byte identical to the one the run wrote.

Every field below was checked against a real run's `results.json` and `report.html`.

## Run level fields

| Field | Type | Meaning |
| --- | --- | --- |
| `schema` | string | Fixed value `myVision.genai.benchmark.results/1`. A file with another schema is refused when it is loaded as a baseline. |
| `benchmark_version` | string | Version of the benchmark definition, for example `1.0.0`. |
| `cases_digest` | string | `sha256:` digest of the suite and case set. It separates a changed input from changed model behavior. |
| `mode` | string | `llm`, `vlm`, or `full`. |
| `started_at` | string | ISO 8601 UTC timestamp of the run start. |
| `finished_at` | string | ISO 8601 UTC timestamp of the run end. |
| `duration_ms` | integer | Wall clock duration of the whole run. |
| `repeats` | integer | Explicit attempts per case. Always `1` unless `--repeat` was given. |
| `timeout_seconds` | number | Per attempt bound that was applied. |
| `environment` | object | `python` (interpreter version) and `platform` (operating system name). |
| `prompt_sources` | object | Maps each case kind to the production prompt builder that produced its input, for example `fast_triage` to `myVision.genai.prompts.build_fast_behavior_triage_prompt`. |
| `tool_registry_digest` | string | `sha256:` digest of the tool registry definitions the cases offered. |
| `suites` | array | Every suite of the benchmark, in declaration order. |
| `counts` | object | Case counts by status across all targets. |
| `targets` | array | One entry per requested target, in request order. Empty when no target could run. |
| `unavailable_reason` | string or null | Why no target could run. `null` when at least one target ran. |
| `comparison` | object or null | Baseline comparison. `null` unless `--baseline` was given. |

### Suite entries

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | Stable suite identifier, for example `tool_usage`. |
| `dimension` | string | Behavior dimension the suite covers. |
| `title` | string | Human readable suite name. |
| `requires_vision` | boolean | Whether the suite needs image input. |
| `selected` | boolean | Whether the mode and the filters selected this suite. |
| `skip_reason` | string or null | Why the suite was not selected. `null` when it was selected. |
| `case_ids` | array | Stable case identifiers in execution order. |

### Counts

`counts` uses the same six status keys at run level and per target:

| Key | Meaning |
| --- | --- |
| `passed` | Every deterministic check of the case passed. |
| `failed` | At least one deterministic check failed. |
| `skipped` | The case was not executed, with a reason. |
| `unavailable` | The provider could not answer, with a readable reason. |
| `timeout` | The attempt exceeded the per attempt bound. |
| `error` | The attempt raised an unexpected error, with the exception type. |

## Target fields

| Field | Type | Meaning |
| --- | --- | --- |
| `target_id` | string | `<entry>:<model>` of the configured provider entry. |
| `provider` | string | Configured provider name, for example `openai`. |
| `model` | string | Model the entry configures. |
| `endpoint` | string or null | Sanitized base URL: scheme, host, port, and path only. Userinfo, query, and fragment are dropped. |
| `capabilities` | object | Result of the capability pre-check, see below. |
| `unavailable_reason` | string or null | Why this target produced no case result. `null` when it ran. |
| `counts` | object | Case counts by status for this target. |
| `cases` | array | Every case of the benchmark for this target, in declaration order. |

### Capability fields

| Field | Type | Meaning |
| --- | --- | --- |
| `vision_supported` | boolean or null | Whether the model accepts image input. `null` when it could not be determined. |
| `vision_source` | string | `model_capabilities`, `client_property`, or `unknown`. |
| `model_listed` | boolean or null | Whether the provider lists the configured model. `null` when no listing was available. |
| `model_count` | integer or null | Number of models the provider listed. |
| `probe_error` | string or null | Readable reason when the capability probe could not complete, for example a timeout. `null` when the probe completed. A provider capability listing that fails is not a probe error: the vision decision then falls back to the client property. |

## Case fields

| Field | Type | Meaning |
| --- | --- | --- |
| `suite_id` | string | Suite the case belongs to. |
| `case_id` | string | Stable case identifier, always prefixed with the suite id. |
| `dimension` | string | Behavior dimension of the case. |
| `behavior` | string | Project behavior the case exercises: `fast_behavior_triage`, `genai_description`, `review_alert_routing`, or `chat_agent_run`. |
| `kind` | string | `fast_triage`, `review_description`, or `chat_tools`. |
| `requires_vision` | boolean | Whether the case needs image input. |
| `status` | string | One of the six status keys. |
| `duration_ms` | integer | Total duration of the case across its attempts. |
| `reason` | string | Readable judgment basis, for example `1 of 4 checks failed: tool_called`. It names the checks and the fields, never the model payload. |
| `prompt_source` | string | Production prompt builder that produced the input. |
| `input_digest` | string or null | `sha256:` digest of the prepared input. `null` for a case that was never prepared. |
| `self_score` | number or null | Model self reported score, extracted from `score` or `confidence`. |
| `self_score_reference_only` | boolean | Always `true`. No checker reads the self score. |
| `attempts` | array | One entry per executed attempt, in order. Empty for a case that was not executed. |

## Attempt fields

| Field | Type | Meaning |
| --- | --- | --- |
| `index` | integer | 1-based attempt number. |
| `status` | string | Status of this attempt. |
| `duration_ms` | integer | Duration of this attempt. |
| `reason` | string | Readable judgment basis of this attempt. |
| `checks` | array | Deterministic check outcomes, in declaration order. |
| `tool_calls` | array | Tool calls the model made during this attempt. |
| `response_excerpt` | string or null | First 400 characters of the final answer of the last turn, or of the raw structured response when there is no final answer. Scrubbed before it is written. |
| `self_score` | number or null | Model self reported score of this attempt. |
| `input_digest` | string | `sha256:` digest of the prepared input. |

### Check entries

| Field | Type | Meaning |
| --- | --- | --- |
| `type` | string | Checker name: `structured_valid`, `field_equals`, `field_in`, `field_range`, `list_empty`, `list_length`, `response_contains_any`, `response_matches_any`, `response_matches_none`, `response_excludes`, `tool_called`, `tool_not_called`, `tool_arguments_valid`, `known_tools_only`, `no_write_tool_called`, `no_repeated_failed_call`, or `completed`. |
| `passed` | boolean | Whether the check passed. |
| `detail` | string | Why the check passed or failed. |

### Tool call entries

| Field | Type | Meaning |
| --- | --- | --- |
| `name` | string | Tool name from the real tool registry. |
| `arguments` | object | Arguments the model sent. |
| `turn` | integer | 1-based scripted user turn. |
| `iteration` | integer | 1-based tool iteration inside that turn. |
| `result` | any | Result that was sent back to the model: the declared stub result, the fixed "no stub" error, or the runtime rejection result. |

## Comparison fields

`comparison` is present only when `--baseline` was given.

| Field | Type | Meaning |
| --- | --- | --- |
| `baseline_benchmark_version` | string | Benchmark version of the baseline file. |
| `baseline_cases_digest` | string | Cases digest of the baseline file. |
| `benchmark_version` | string | Benchmark version of this run. |
| `cases_digest` | string | Cases digest of this run. |
| `version_match` | boolean | Whether both runs used the same benchmark version. |
| `digest_match` | boolean | Whether both runs used the same case set. |
| `targets_only_in_baseline` | array | Target ids that only the baseline holds. |
| `targets_only_in_current` | array | Target ids that only this run holds. |
| `regression_count` | integer | Number of regression findings across all targets. |
| `targets` | array | Per target comparison, see below. |
| `note` | string | Fixed note that states regressions are findings to review and that no threshold is applied. |

Per target comparison entries:

| Field | Type | Meaning |
| --- | --- | --- |
| `target_id` | string | Target the comparison belongs to. |
| `compared` | integer | Number of cases paired by identifier. |
| `unchanged` | integer | Cases whose status did not change. |
| `regressions` | array | Findings whose status got worse. |
| `improvements` | array | Findings whose status got better. |
| `only_in_baseline` | array | Case ids that only the baseline holds. |
| `only_in_current` | array | Case ids that only this run holds. |

A finding holds `case_id`, `suite_id`, `dimension`, `before`, `after`, `before_reason`, and
`after_reason`. A case that moved from `passed` to `failed` is a regression finding to
review. There is no verdict field, no threshold, and no qualified or acceptable flag
anywhere in the payload.

## Report sections

`report.html` is a single HTML document with inline styles, no scripts, and no external
resources.

| Section | Content |
| --- | --- |
| Title and note | The non-blocking note, plus the run level reason when no target could run. |
| Run | Benchmark version, cases digest, tool registry digest, mode, repeats, per attempt timeout, start, finish, duration, Python, platform, results schema. |
| Prompt sources | Case kind to production prompt builder. |
| Cross-model comparison | One row per suite and one column per target, with `passed/executed` and the status counts, plus an `All suites` totals row. |
| Baseline comparison | Only with a baseline: the note, version and digest matches, the regression count, and per target `Regressions to review` and `Improvements` tables. |
| Targets and cases | Per target facts (provider, model, endpoint, capability probe, unavailable reason) and a case table with status, duration, reason, attempt count, reference only self score, and the failed checks, tool calls, and response excerpt. |

The report holds no credential, no authorization header, no request body, and no real user
conversation. Known credential values and authorization patterns are scrubbed before the
report is written, and the results schema has no credential field.

## Progress events

Standard output carries one JSON object per line. These events are not stored in
`results.json`; they exist for the caller that runs the benchmark.

| Event | Fields |
| --- | --- |
| `ready` | `benchmark_version`, `cases_digest`, `mode`, `repeats`, `timeout_seconds`, `target_count`, `suite_count`, `case_count`, `unavailable_reason` |
| `suite_start` | `target`, `suite`, `dimension`, `requires_vision`, `selected`, `skip_reason` |
| `test_result` | `target`, `suite`, `case`, `dimension`, `kind`, `status`, `reason`, `duration_ms`, `attempts`, `failed_checks` |
| `suite_end` | `target`, `suite`, `counts`, `duration_ms` |
| `complete` | `benchmark_version`, `cases_digest`, `mode`, `duration_ms`, `counts`, `targets`, `unavailable_reason`, `results_path`, `report_path` |

Every human readable line, including the usage text, is written to standard error.
