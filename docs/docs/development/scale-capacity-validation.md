---
id: scale-capacity-validation
title: Scale Capacity Validation
---

This report records the synthetic scale load and capacity validation for the
cluster deployment. The validation exercises 1000 cameras across 16 edge nodes
with 1M, 2M, and 5M events per day, 90 day retention, vector backfill, and the
SQLite media index. All measurements are reproducible with the benchmark
script in the repository.

Use this report with the [Scale Deployment Guide](../guides/scale_deployment.md),
the [Single-Node Scale Baseline](scale-baseline.md),
[Scale Deployment Configuration](../configuration/scale.md), and the
[Scale Operations Runbook](scale-operations-runbook.md). The deployment guide
shows how to translate the results into `capacity_budget`,
`capacity_alert_thresholds`, and `retention_policy` settings.

## Reproduction

Run the fast validation preset during development:

```bash
.venv/bin/python scripts/collect_scale_capacity_report.py --preset test
```

Run the full 1000 camera capacity preset and keep the JSON artifact:

```bash
.venv/bin/python scripts/collect_scale_capacity_report.py --preset full \
  --output /tmp/scale-capacity-report.json
```

The script is deterministic with seed `20261223` for workload shape and
scheduling. Timing values and host load averages depend on the machine. The
full run recorded below completed in 2.70 seconds wall time on the validation
host.

## Validation Environment

| Resource | Measured value |
| --- | --- |
| CPU | 20 logical CPUs |
| Memory | 32,727,040,000 bytes |
| Operating system | Linux 7.0.0-48-generic x86_64, glibc 2.43 |
| Python | 3.11.15 |
| Load average at start | 13.37, 12.14, 12.45 |
| Load average at end | 14.78, 12.45, 12.55 |
| GPU | Detected with `nvidia-smi`, 6.0 percent utilization observed outside the benchmark |
| NPU | No NPU device present, utilization not available |
| Process CPU during benchmark | 1.084 seconds CPU over 2.703 seconds wall, 40.112 percent |

The synthetic scheduler and storage workloads are CPU only. GPU and NPU
utilization was detected when the host exposed a device but was not driven by
the synthetic workload. Hardware accelerator throughput MUST be validated on
the target edge hardware during commissioning.

## Workload Model

The full preset models 1000 cameras distributed across 4 sites and 16 edge
nodes. Each site has 2 GPU logical nodes and 2 NPU logical nodes, giving 8
GPU nodes and 8 NPU nodes in total. Each node advertises 100 camera slots,
100 accelerator slots, 200 events per second, 250 embeddings per second, and
400 TB storage capacity, with a 30 percent reserve. Camera placement uses
`CapacityAwareScheduler` and requires a matching `gpu` or `npu` capability.

This gives a usable camera capacity of 70 cameras per node and 1120 cameras
cluster-wide. The target design range is 50 to 70 cameras per node with
approximately 30 percent headroom, and the measured placement averages 62.5
cameras per node with 62 to 63 cameras per node.

## Scheduler Placement

All three event rate profiles placed all 1000 cameras with no rejection. The
placement latency measures one `select_node` call over 16 candidates.

| Event profile | Accepted | Rejected | p50 | p95 | Max | Camera capacity | Usable camera capacity | Accelerator slots | Storage |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1M events/day | 1000 | 0 | 0.083 ms | 0.130 ms | 2.867 ms | 62.5 percent | 89.286 percent | 62.5 percent | 60.759 percent |
| 2M events/day | 1000 | 0 | 0.085 ms | 0.115 ms | 0.200 ms | 62.5 percent | 89.286 percent | 62.5 percent | 60.768 percent |
| 5M events/day | 1000 | 0 | 0.089 ms | 0.118 ms | 0.358 ms | 62.5 percent | 89.286 percent | 62.5 percent | 60.795 percent |

Peak event and embedding rates remain below 3 percent of node limits even at
5M events per day because the design capacity reserves room for 5x to 10x
bursts. Camera slots and accelerator slots are the binding dimensions, and the
1M profile leaves 10.7 percent of usable camera headroom cluster-wide for
failover or drain.

## Event Ingest Throughput and Latency

The ingest benchmark sends real `IdempotentBatchIngestor` batches to an
in-memory SQLite database. The full preset sends 4000 event items in 80
batches of 50 items.

| Metric | Measured value |
| --- | --- |
| Items | 4000 |
| Batches | 80 x 50 items |
| Applied | 4000 |
| Duplicates | 0 |
| Failed | 0 |
| Acknowledged | 4000 |
| Throughput | 12,597 items per second |
| Wall time | 0.318 seconds |
| Batch latency p50 | 3.737 ms |
| Batch latency p95 | 5.765 ms |
| Batch latency max | 6.482 ms |
| Process CPU | 99.382 percent |
| Duplicate replay | 50 items acknowledged, 0 applied, 50 duplicates |
| Stored items | 4000 across 16 nodes, 250 per node |

The replay check confirms that duplicate retries are acknowledged without
being applied twice. The benchmark excludes HTTP or WebSocket overhead, remote
edge network latency, and downstream vector or media indexing work.

## Media Index Throughput and Latency

The media benchmark inserts 1000 `SqliteMediaLocator` locations and samples
100 authorized playback queries and location lookups.

| Operation | Samples | p50 | p95 | Max |
| --- | --- | --- | --- | --- |
| Put location | 1000 | 0.039 ms | 0.053 ms | 0.091 ms |
| Get location | 100 | 0.019 ms | 0.030 ms | 0.132 ms |
| Authorized playback query | 100 | 0.035 ms | 0.057 ms | 0.144 ms |
| List locations | 100 | 0.022 ms | 0.039 ms | 0.094 ms |

All 100 playback queries returned authorized grants. The local index latency
is well below playback request budgets, and the dominant media risk remains
storage capacity rather than locator lookup throughput.

## Vector Backfill Throughput

The backfill benchmark runs `VectorBackfillEngine` over 160 synthetic events
on 4 cameras against an in-memory `SqliteVectorStore`. Each event produces a
thumbnail and a description embedding with a 512 dimension model.

| Metric | Measured value |
| --- | --- |
| Events | 160 |
| Cameras | 4 |
| Shards | 16 of 16 completed |
| Embeddings | 320, 160 thumbnail and 160 description |
| Wall time | 0.182 seconds |
| Event throughput | 880.861 events per second |
| Embedding throughput | 1761.723 embeddings per second |
| Process CPU | 100.015 percent |
| Stored thumbnail vectors | 160 |
| Stored description vectors | 160 |

The 90 day 1M events per day projection is 90,000,000 events and 180,000,000
embeddings for both modalities, an average of 23.148 embeddings per second.
At a sustained rate limit of 1000 embeddings per second the catch-up takes
2.083 days. At 500 embeddings per second it takes 4.167 days.

The design draft estimated 1 to 2 days at 500 to 1000 embeddings per second.
The measured calculation deviates from that estimate when both modalities are
embedded: 2.083 days at 1000 embeddings per second and 4.167 days at 500
embeddings per second. A single modality matches the lower end at 1000
embeddings per second. Operations MUST provision a sustained embedding rate of
at least 1000 embeddings per second, or accept up to 4.17 days for a full dual
modality 90 day backfill at 500 embeddings per second. The synthetic embedder
is CPU only and does not model model inference latency on a GPU or NPU.

## Storage Projections

Storage uses decimal GB and TB unless a value is explicitly labeled GiB. The
assumptions are 512 dimension float32 vectors with 4 bytes per float, 512 bytes
of metadata per record, 2 modalities, write amplification 1.25, 30 percent
provisioning reserve, 90 day retention, 4 Mbps per camera continuous
recording, 100 KiB thumbnail per event, and a 7 day edge hot cache.

Event storage uses `(512 * 4 + 512) * 2 * 1.25 = 6400` bytes per event.

| Events per day | Average rate | Daily storage | Retained 90 days | Provisioned at 30 percent reserve | 5x peak | 10x peak | Thumbnails retained 90 days |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1,000,000 | 11.57 events/s | 6.4 GB | 576 GB (536.442 GiB) | 822.857 GB (766.345 GiB) | 57.87 events/s | 115.74 events/s | 9.216 TB |
| 2,000,000 | 23.15 events/s | 12.8 GB | 1152 GB (1072.884 GiB) | 1645.714 GB (1532.691 GiB) | 115.74 events/s | 231.48 events/s | 18.432 TB |
| 5,000,000 | 57.87 events/s | 32.0 GB | 2880 GB (2682.209 GiB) | 4114.286 GB (3831.727 GiB) | 289.35 events/s | 578.70 events/s | 46.08 TB |

Recording at 4 Mbps for 1000 cameras:

| Metric | Value |
| --- | --- |
| Per camera per day | 43.2 GB |
| Per camera retained 90 days | 3.888 TB |
| Per camera provisioned 90 days | 5.554 TB |
| Cluster per day | 43.2 TB |
| Cluster retained 90 days | 3888 TB |
| Cluster provisioned 90 days | 5554.286 TB |
| Edge 7 day hot cache raw | 302.4 TB |

The event and recording totals are independent. A cluster retaining events and
thumbnails as well as continuous recording at the 4 Mbps baseline has to
provision both sets of numbers for the chosen event profile.

## Deviations from the Design Baseline

| Dimension | Design baseline | Implemented baseline | Deviation | Impact |
| --- | --- | --- | --- | --- |
| Vector dimensions | 768 float32 | 512 float32 | -33.333 percent | Raw vector storage is lower than the design estimate |
| Event storage per event | 6144 bytes | 6400 bytes | +4.167 percent | Metadata and write amplification offsets the smaller vector |
| Recording bitrate | 2 Mbps | 4 Mbps | +100 percent | Recording storage doubles compared with the design estimate |

For 90 day event retention the smaller 512 dimension vectors and the 512 byte
metadata plus 1.25 write amplification produce 6400 bytes per event instead of
the design estimate of 6144 bytes, a 4.167 percent increase. Retained event
storage moves from 552.96 GB to 576 GB at 1M per day, from 1105.92 GB to
1152 GB at 2M per day, and from 2764.8 GB to 2880 GB at 5M per day.

Recording capacity is the largest deviation. At 4 Mbps per camera the design
estimate of 1944 TB retained recording at 1000 cameras and 90 days becomes
3888 TB, before the 30 percent provisioning reserve. The 2 Mbps design value
MUST be used only for planning comparison; actual deployment sizing MUST use
the configured recording bitrate of each camera group.

The vector dimension and event size differences change provisioning by a few
percent and are within the planned 30 percent reserve when only event storage
is considered. The recording bitrate difference doubles the largest storage
consumer and dominates cluster capacity planning. Capacity plans MUST size disk
using measured camera bitrates and the 4 Mbps reference, not the 2 Mbps design
assumption.

## Deployment Sizing Checklist

- Set `capacity_budget.max_cameras` within 50 to 70 per edge node and keep the
  default `reserved_ratio` of 0.3 for failover and burst headroom.
- Set `max_event_rate`, `max_embedding_rate`, `max_storage_bytes`, and
  `max_accelerator_slots` from the measured workload and calibrated storage
  growth.
- Choose `retention_policy.template`, `retention_days`, and `asset_overrides`
  for recordings, event clips, event metadata, thumbnails, and semantic
  vectors.
- Configure `capacity_alert_thresholds` for event rate, capacity ratio,
  embedding latency, and retention warning days.
- Run `scripts/collect_scale_baseline.py --preset scale` and
  `scripts/collect_scale_capacity_report.py --preset full` on representative
  hardware, measure actual camera bitrates and GPU or NPU utilization, and
  recheck `GET /capacity/metrics`, `GET /capacity/summary`, and
  `POST /scheduler/admission` after rollout.

## Capacity Conclusions

- 1000 cameras fit across 16 edge nodes with 62 to 63 cameras per node and no
  scheduler rejections at 1M, 2M, or 5M events per day under the modeled
  budgets.
- Camera and accelerator slots reach 62.5 percent utilization, usable camera
  capacity reach 89.286 percent, and storage reaches 60.8 percent of configured
  node budgets for the modeled 4 Mbps recording profile.
- Ingest and media index latency are milliseconds or less in the single-process
  benchmark. The production capacity requirement is dominated by storage
  provisioned from actual recording bitrates and event retention, not by
  SQLite ingest or media locator lookup latency.
- Dual modality 90 day vector backfill takes 2.08 days at 1000 embeddings per
  second and 4.17 days at 500 embeddings per second, so the design 1 to 2 day
  estimate is only met for dual modality at 1000 embeddings per second or for
  single modality lower-volume backfills.
- GPU and NPU utilization MUST be measured during hardware commissioning. This
  host only validated logical accelerator placement at 62.5 percent slot
  utilization and did not benchmark model inference on GPU or NPU devices.
