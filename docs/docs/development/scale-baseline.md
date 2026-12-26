---
id: scale-baseline
title: Single-Node Scale Baseline
---

## Purpose

`scripts/collect_scale_baseline.py` captures a repeatable baseline for the
current single-node architecture before the edge/control-plane refactor. It
models the code paths that limit large camera counts instead of starting real
cameras or loading ML models, so it can run in CI or on a developer laptop.

The report records:

- modeled process count and shared memory usage;
- single-consumer event processing latency and queue wait;
- concurrent SQLite write latency and busy-wait errors;
- vector table rebuild time for two 768-dimension modalities;
- all-camera stats snapshot serialization and client fan-out cost.

Use this baseline with the [Scale Deployment Guide](../guides/scale_deployment.md),
[Scale Deployment Configuration](../configuration/scale.md), the
[Scale Capacity Validation](scale-capacity-validation.md) report, and the
[Scale Operations Runbook](scale-operations-runbook.md). Translate the planning
result into `capacity_budget`, `capacity_alert_thresholds`, and
`retention_policy` settings for each site, edge node, and camera, then validate
the target hardware with the capacity report.

## Running

From the repository root:

```shell
# Small deterministic test dataset (default)
.venv/bin/python scripts/collect_scale_baseline.py \
  --preset test --output /tmp/scale-baseline.json

# 1000-camera planning scenario
.venv/bin/python scripts/collect_scale_baseline.py \
  --preset scale --output /tmp/scale-baseline-1000.json
```

Explicit flags override the selected preset, for example `--cameras 50`,
`--events 500`, `--vector-events 100`, or `--clients 10`. The JSON report
contains `input_fingerprint`, a SHA-256 hash of every scenario input, so two
runs can be verified as using the same dataset. The modeled architecture and
payload sizes are deterministic; timing values depend on the host and current
load.

## Test Dataset Baseline Report

Recorded on 2026-12-23 with `.venv` Python 3.11.15, Linux x86_64, 20 logical
CPUs, SQLite 3.53.1, and no sqlite-vec extension installed (the vector workload
used the SQLite BLOB fallback). Scenario: 10 cameras, 1280x720, 50 SHM slots,
200 events, 50 vector events, 5 clients, seed `20261223`.

| Metric | Value |
| --- | --- |
| Modeled processes (with 10 base processes) | 50 total: 20 Python + 20 FFmpeg + 10 base |
| SHM for 50 slots, 10 cameras | 0.77 GiB (0.924 GiB with 2-camera reserve) |
| SHM minimum with 20 slots | 0.308 GiB |
| Event processing throughput (single consumer) | 44,630 events/s |
| Event processing p95 / max | 0.019 ms / 0.072 ms |
| Event queue wait p50 / p95 | 2.362 ms / 3.695 ms |
| SQLite concurrent writes | 200/200 completed, 0 busy errors |
| SQLite write p50 / p95 / max | 0.027 ms / 0.055 ms / 8.534 ms |
| SQLite legacy timeout at 10 cameras | 100 s |
| Vector rebuild (100 vectors, BLOB fallback) | 1.039 ms, 96,227 vectors/s |
| All-camera stats payload (10 cameras) | 5,013 bytes |
| Stats serialization / 5-client fan-out | 0.111 ms / 0.016 ms |

The event and vector microbenchmarks exclude media I/O, model inference, and
event scanning. The scaling concern is not the per-event Python cost in
isolation, but the growth of the number of processes, preallocated SHM, and
the amount of work concentrated in single consumers, single SQLite writers,
and all-camera broadcasts as cameras increase.

## Metric Definitions

- **Processes**: current camera maintainer behavior starts one tracker and one
  capture Python process per camera. The model uses the typical detect plus
  record FFmpeg roles (2 per camera) plus 10 global processes; deployments
  with more FFmpeg roles or detectors will have higher counts.
- **Shared memory**: uses the per-frame formula from
  `myVision/util/services.py:calculate_shm_requirements`,
  `round(width * height * 1.5 + 270480)` bytes, with `SHM_MAX_FRAMES`
  defaulting to 50 and an optional two-camera dynamic reserve.
- **Event processing**: one consumer thread drains a preloaded queue and
  performs JSON serialization plus a camera state update per event, matching
  the current single shared object-processing queue.
- **SQLite write latency**: concurrent threads execute `BEGIN IMMEDIATE` and
  insert one event row in WAL mode with `cache_size=-512000` KiB and a
  configurable busy timeout. The report also shows the existing
  `max(60, 10 * cameras)` timeout formula.
- **Vector rebuild**: drops and recreates `vec_thumbnails` and
  `vec_descriptions`, then inserts deterministic 768-dimension vectors in
  batches of 32. It uses sqlite-vec when `/usr/local/lib/vec0` is available
  and falls back to SQLite BLOB tables; it excludes embedding model inference.
- **Full broadcast**: builds a representative fields-for-every-camera stats
  snapshot, serializes it once, and enqueues it for every configured client
  connection.

## Comparing Changes

Use the same preset, scenario flags, seed, and Python environment for before
and after runs. Compare `input_fingerprint` first, then compare process count,
SHM, queue wait, SQLite p95/max latency, vector rebuild time, and broadcast
payload size/serialization time. Timing metrics should be repeated and read as
trends rather than single-run absolutes.


## Capacity Planning Baseline

This baseline sizes storage and node placement for 1,000-camera deployments
using decimal units (1 GB = 10^9 bytes, 1 TB = 10^12 bytes). It covers the
1,000,000, 2,000,000, and 5,000,000 events per day targets, 90-day retention,
50 to 70 cameras per edge node, and 30 percent reserved headroom. Use the live
`GET /capacity/metrics` output to replace baseline assumptions with measured
values during operations.

### Vector Capacity Estimate

Assumptions: two indexed modalities (thumbnail and description), 512 float32
dimensions per embedding, 512 bytes of metadata and index overhead per record,
1.25 write amplification for WAL and page fragmentation, one active generation,
and 30 percent reserved headroom (`reserved_ratio = 0.3`).

```text
raw_embedding_bytes = dimensions * 4
estimated_bytes_per_record = (raw_embedding_bytes + metadata_overhead_bytes) * write_amplification
bytes_per_day = events_per_day * average_indexed_modalities * estimated_bytes_per_record
retained_bytes = bytes_per_day * retention_days * active_generations
provisioned_bytes = retained_bytes / (1 - reserved_ratio)
```

```text
estimated_bytes_per_record = (512 * 4 + 512) * 1.25 = 3200 bytes
```

| Events/day | Indexed modalities | GB/day | Retained GB (90 days) | Provisioned GB (30% headroom) |
| --- | --- | --- | --- | --- |
| 1,000,000 | 2 | 6.4 | 576 | 822.9 |
| 2,000,000 | 2 | 12.8 | 1152 | 1645.7 |
| 5,000,000 | 2 | 32.0 | 2880 | 4114.3 |

A single-modality deployment uses half of these values: 3.2 GB/day, 288 GB
retained, and 411.4 GB provisioned for 1,000,000 events per day. A shadow model
backfill temporarily sets `active_generations` to 2 and doubles retained and
provisioned vector capacity.

### Recording Capacity Estimate

Assumptions: continuous H.264 recording at 4 Mbps per camera at 1080p, 90 days
retention, and 30 percent reserved headroom.

```text
recording_bytes_per_day_per_camera = bitrate_mbps * 1_000_000 / 8 * 86400
recording_retained_bytes = recording_bytes_per_day_per_camera * retention_days * cameras_per_node
recording_provisioned_bytes = recording_retained_bytes / (1 - reserved_ratio)
```

```text
recording_bytes_per_day_per_camera = 4 * 1_000_000 / 8 * 86400 = 43.2 GB
```

| Cameras per node | Recorded GB/day | Retained TB (90 days) | Provisioned TB (30% headroom) |
| --- | --- | --- | --- |
| 50 | 2160 | 194.4 | 277.7 |
| 70 | 3024 | 272.16 | 388.8 |

At 50 to 70 cameras per edge node, 1,000 cameras require 15 to 20 edge nodes.
The node capacity budget should set `max_cameras` within 50 to 70 and keep the
default `reserved_ratio` of 0.3 for failover and burst headroom. Combine
recording and vector retained bytes before applying the shared 30 percent
headroom, and verify the result stays below each node's `max_storage_bytes`.

### Calibration Method

Calibrate the baseline on the target hardware and production media profile:

1. Index a representative sample with the production `ModelVersion`, measure
   `eventvector` table and index growth, and divide by the number of records to
   replace the modeled bytes per record.
2. Measure recording growth from the media store or use
   `storage_growth_bytes_per_day` from `GET /capacity/metrics` to replace the
   4 Mbps recording assumption for the site's actual resolution, codec, and
   motion profile.
3. Recalculate with the peak `events_per_day`, retention template, modality
   mix, concurrent shadow generation, and measured `average_indexed_modalities`.
4. Confirm `estimated_retention_days` from `GET /capacity/metrics` stays above
   the configured retention target and that `capacity_headroom` remains positive
   after the 30 percent reserve. Repeat calibration after camera, codec, model,
   or retention changes.

### Regulatory Notice

法规提示：容量与保留规划必须遵守部署所在地适用的隐私、视频监控、数据留存和个人信息保护法规。管理员应按法规要求调整保留模板、录音录像保存期限、访问控制和删除流程，并保留配置与清理审计记录；本文中的容量数值仅作为技术规划基线，不构成合规法律意见。
