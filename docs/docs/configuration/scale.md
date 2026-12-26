---
id: scale
title: Scale Deployment Configuration
---

The scale configuration fields describe topology, sites, edge nodes, retention,
capacity budgets, and the three-level semantic search switch. Every new field
is optional. Configurations that do not use these fields keep their existing
single-node behavior and defaults.

## Deployment Modes

| Mode | Purpose |
| --- | --- |
| `all-in-one` | Single-node deployment with the control plane and local edge runtime on one host. This is the default. |
| `control-plane` | Central control plane managing sites, edge nodes, scheduling, APIs, and metadata. |
| `edge-agent` | Edge runtime that captures, analyzes, detects, records, and buffers events locally. |

`deployment.mode` defaults to `all-in-one`. In edge mode, `deployment.node_id`
identifies the node and `deployment.control_plane_url` points to the control
plane. The control plane never assumes inbound access to an edge private
network; the edge initiates the connection.

Administrators can switch a running installation between `all-in-one` and
`control-plane` from the **Deployment mode** card in **System -> Scale ->
Nodes**. Saving the switch updates `deployment.mode` in `config.yml` through a
validated atomic write, preserves the remaining `deployment` settings, and
requires a service restart before the new mode takes effect. The card shows
the configured, effective, and running modes plus any `--mode` or
`FRIGATE_DEPLOYMENT_MODE` override, and offers a restart action when the saved
mode differs from the running mode. The same operation is available to
administrators through `GET /deployment/mode` and `PUT /deployment/mode`;
`edge-agent` is intentionally not selectable from the UI switch because edge
agents are configured on their own hosts.

## Runtime Entrypoints and Deployment

All three modes share the same configuration, event, and query contracts. The
container image starts `python3 -u -m myVision`; select a mode with
`deployment.mode`, `FRIGATE_DEPLOYMENT_MODE`, or the `--mode` flag. Resolution
order is the explicit `--mode` argument, then `FRIGATE_DEPLOYMENT_MODE`, then
`deployment.mode`, with `all-in-one` as the default.

| Mode | Direct command | Deployment assets |
| --- | --- | --- |
| `all-in-one` | `python3 -u -m myVision --mode all-in-one` | `deploy/scale/all-in-one` |
| `control-plane` | `python3 -u -m myVision --mode control-plane` | `deploy/scale/control-plane` |
| `edge-agent` | `python3 -u -m myVision --mode edge-agent` | `deploy/scale/edge-agent` |

`deploy/scale/` contains a Compose file and validated `config/config.yml` for
each mode. The all-in-one deployment uses local SQLite for configuration,
events, and metadata and keeps media on local storage. It requires no external
database, message broker, or metadata service. The example configuration
disables MQTT; enable the existing `mqtt` section when Home Assistant MQTT
discovery or the existing MQTT integration is required. Existing cameras,
recordings, media endpoints, MQTT topics, and Home Assistant integration
contracts are unchanged.

The control plane runs the HTTP API, edge channel, metadata, scheduling, and
desired-state services in one process. Configure its bind address with
`FRIGATE_API_HOST` (default `0.0.0.0`) and port with `FRIGATE_API_PORT` (default
`5001`), or with `--host` and `--port`. Edge agents connect outbound to
`/edge/connect`, register their node and site, apply desired state, send
heartbeats and status summaries, and flush their durable outbox. Use
`FRIGATE_EDGE_ROOT_DIR` or `--edge-root` for local edge state and media, and
`FRIGATE_NODE_ID`, `FRIGATE_CONTROL_PLANE_URL`, `--node-id`,
`--site-id`, and `--control-plane-url` for runtime overrides.

## Media Access Modes

`deployment.media_access.mode` selects how playback reaches edge media based on
deployment network conditions. Both modes issue short-lived grants bound to the
subject, resource, and expiry:

| Mode | When to use | Behavior |
| --- | --- | --- |
| `direct-signed` | The client can reach the edge media server directly over HTTP or HTTPS, such as a LAN or public edge endpoint. | The center returns an HMAC-signed edge URL. The edge media server verifies the signature, expiry, and local access policy before serving bytes. Set `signing_key` on both center and edge agents, and optionally set `public_base_url` when the client-facing edge origin differs from the registered URI. |
| `tunnel-gateway` | The edge is behind NAT or a firewall and accepts no inbound connections. | The center returns a signed URL on the controlled media gateway. The gateway validates the grant and fetches bytes through the tunnel registered by the edge node. Set `gateway_url` and `gateway_token` on the center; edge nodes initiate outbound tunnel registration. |

If `deployment.media_access.mode` is `direct-signed` and `signing_key` is unset,
the locator keeps the legacy placeholder URL behavior. `tunnel-gateway` requires
`gateway_url` and a secret from `gateway_token` or `signing_key`.
`grant_ttl_seconds` defaults to `300` and bounds playback URL lifetime.

### Edge Connection and Network Assumptions

The edge agent always initiates the control connection. `deployment.control_plane_url`
accepts `ws`, `wss`, `http`, or `https`; HTTP and HTTPS values are normalized to
`ws` and `wss` respectively. Use `wss://` in production when TLS terminates at a
reverse proxy or ingress on the control plane.

Required network rules for an edge deployment:

- Edge to control plane: allow outbound TCP to the control-plane WebSocket endpoint.
- Control plane to edge: no inbound connection is required or assumed.
- Edge to site LAN: cameras and local media clients may use edge private addresses.
- Client to media: either allow direct access to the signed edge media URL
  (`direct-signed`), or allow access only to the controlled media gateway
  (`tunnel-gateway`).

Registration, heartbeats, desired state delivery, commands, outbox backfill
batches, acknowledgements, and status summaries all travel over the edge-initiated
connection. The control plane pushes a newer desired state over the existing
connection when an edge heartbeat reports an applied version behind the node's
current desired version, so placement changes do not require reconnecting. If
the connection drops, the edge keeps recording locally and reconnects with
bounded exponential backoff. The control plane must not expose or route directly
into an edge private network to manage cameras.

## Sites, Edge Nodes, and Cameras

A site is a first-class logical grouping that can contain multiple cameras and
multiple edge nodes. Each edge node and camera may reference one site with the
`site` field. References to undefined sites are rejected by configuration
validation.

`camera_groups` remains a UI display grouping. It is not used for scheduling,
access scope, retention policies, or semantic search scope.

## Retention and Capacity Defaults

`retention_policy.template` accepts `30d`, `90d`, `180d`, or `custom`, and
defaults to `90d`. A custom template requires `retention_days` (an integer
greater than or equal to 1). At the same level, an explicit `retention_days`
overrides the selected template; otherwise the template value is used. Site and
camera values override the global policy only when explicitly set.

Each retention policy also accepts `asset_overrides` for the `recordings`,
`event_clips`, `event_metadata`, `thumbnails`, and `semantic_vectors` asset
categories. An asset category override takes precedence over the scalar
template or `retention_days` at the same level, and inherits from camera, then
site, then global when unset. Setting only an asset category override does not
replace the inherited scalar retention period for other categories.

Effective per-camera and per-asset-category retention values, including their
resolved source (`camera`, `site`, `global`, or `default`), are exposed by the
admin `GET /retention/policies` endpoint with optional `site_id` and
`camera_id` filters. When event metadata retention differs from media retention,
the policy response includes a `media_metadata_difference` flag and a
`media_metadata_retention_hint` explaining that metadata remains queryable after
media expires. Media listing responses from `GET /media/index` include
`expired`, `query_status`, and `query_hint` fields for each item, an
`expired_count`, and a top-level `retention_hint`, so expired media is clearly
marked while event metadata remains searchable.

`capacity_budget` supports `max_cameras`, `max_event_rate`,
`max_embedding_rate`, `max_storage_bytes`, `max_accelerator_slots`, and
`reserved_ratio`. All limits are optional and unlimited when unset;
limits must be greater than or equal to 0, and `reserved_ratio` defaults to
`0.3` in the range `0 <= value < 1`. Site and camera budgets override global
budget fields through recursive field-level inheritance.

`POST /scheduler/admission` evaluates whether a camera can be placed on an
eligible node. It rejects candidates that exceed hard capacity budgets and, by
default, rejects nodes whose remaining reserved headroom would be crossed. Set
`allow_degraded: true` to accept a candidate that stays inside hard limits but
has a degraded reason such as `storage_pressure`, `embedding_backlog`, or
`event_outbox_backpressure`. Rejected decisions return `accepted: false`,
`reason`, and `blocked_dimensions`, never a silent over-budget placement.

Edge nodes report runtime pressure through heartbeat `runtime` payloads (or
`POST /nodes/{node_id}/heartbeat` fields) including `degraded_reasons`,
`backpressure`, `drop_counters`, `disk_free_bytes`, and
`storage_headroom_bytes`. When disk free space falls below the configured
storage headroom, the node state becomes `degraded` with reason
`storage_pressure`. Node status responses expose `degraded`,
`degraded_reasons`, `backpressure`, and `drop_counters`; event outbox
backpressure and embedding queue rejections increment drop/backpressure
counters instead of disappearing silently.

`GET /capacity/metrics` exposes aggregated planning metrics for nodes, sites,
and cameras over an optional `window_seconds` lookback period (default 3600).
Optional `site_id`, `node_id`, and `camera_id` query parameters scope all
returned arrays and totals; unknown scopes return 404 and invalid windows return
400. Metrics include `event_rate`, `events_in_window`,
`recording_storage_bytes`, `storage_bytes`, `storage_growth_bytes_per_day`,
`retention_target_days`, `estimated_retention_days`, and
`required_storage_bytes` to show current storage usage and estimated retention
against the configured policy. Vector metrics include `vector_count`,
`vector_embedding_bytes`, and estimated `vector_index_bytes` (raw embedding
bytes plus 64 bytes per-vector metadata overhead). Runtime metrics include
`embedding_latency_ms`, `embedding_queue_latency_ms`, GPU and NPU utilization
fractions (`gpu_utilization`, `npu_utilization` in the range 0 to 1), and node
`capacity_headroom` for each budget dimension with reserved headroom applied.
`estimated_retention_days` is current storage divided by observed daily storage
growth, falling back to the retention target when no growth is observed;
`required_storage_bytes` projects daily growth across the retention target.

Metrics and global statistics are served through `MetricsAggregationCache`
with a default 15 second TTL. Repeated scrapes of `GET /metrics`,
`GET /stats`, and `GET /capacity/metrics` within the TTL return cached results
and expose `X-Metrics-Cache: hit` or `miss` response headers with
`X-Metrics-Cache-TTL`; the admin `GET /metrics/cache` endpoint reports cache
hits, misses, entries, and cardinality limits. Event metric label cardinality
is bounded to at most 2000 camera/label series and 100 labels per camera, with
overflow folded into the `other` label so event counts remain observable
without unbounded Prometheus label growth. `GET /stats` accepts optional
`site_id`, `node_id`, and `camera_id` query parameters, returns only matching
camera entries under `cameras`, and includes a `scope` object with the selected
scope and `camera_ids`; unknown scopes return 404.

Capacity alert thresholds are configured globally under
`capacity_alert_thresholds` and can be overridden per site with unset fields
inheriting from the global values. Supported fields are `event_rate` (events
per second), `capacity_ratio` (0 to 1 usage-to-capacity ratio),
`embedding_latency_ms` and `retention_warning_days`. `GET /capacity/summary`
returns the scoped `capacity-retention` view with nodes, sites, cameras,
summary totals, and active alerts. `GET /capacity/alerts` returns the
queryable alert list with `filters`, `alerts`, `alert_count`, `count`, `total`,
and `alerts_by_severity`. Each alert includes `alert_id`, `type`, `severity`,
`scope`, `metric`, `current`, `threshold`, `unit`, `dimension`, `message`,
`affected_node_ids`, and `affected_site_id`; alert types are
`event_rate_exceeded`, `capacity_ratio_exceeded`,
`embedding_latency_exceeded`, and `retention_below_target`. Both endpoints
accept `site_id`, `node_id`, `camera_id`, and `window_seconds` filters, share
the metrics cache, and return 404 for unknown scopes and 400 for invalid
windows.

```text
capacity_alert_thresholds:
  event_rate: 5.0
  capacity_ratio: 0.8
  embedding_latency_ms: 250
  retention_warning_days: 30

sites:
  site-a:
    capacity_alert_thresholds:
      event_rate: 2.0
      retention_warning_days: 14
```

## Semantic Search Switches

The existing `semantic_search.enabled` remains the global switch and defaults
to `false`. Sites can set `semantic_search.enabled` to `true` or `false` to
override the global default. Cameras can set `semantic_search.enabled` to
`true` or `false` to override the inherited site value. When the global switch
is off it always wins.

When a scope is disabled, that scope stops generating new embeddings, stops
local semantic triggers, and rejects semantic search entry points. Existing
vectors are kept and expire naturally with event retention unless an
administrator runs an explicit cleanup. Re-enabling the scope performs an
incremental backfill of missing or incomplete intervals without clearing valid
vectors.

Each semantic index scope exposes one of four states: `disabled`,
`backfilling`, `ready`, or `degraded`. The status reports the coverage start and
end, backfill completed and total units, normalized progress, lag information,
and a degraded reason or warning when results may be incomplete. Queries remain
available during `backfilling` and `degraded` states and include coverage and
incompleteness metadata. Disabled scopes reject queries.

Retained-history backfill scans each effectively enabled camera over its resolved
retention window, sharding by camera and aligned time windows and processing
recent shards first. Writes are idempotent upserts keyed by event, modality,
and model version, so repeated runs never create duplicate vectors. Progress
and resumable cursors are persisted as checkpoints, allowing a restarted
backfill to continue from the last processed event without clearing valid
vectors. Backfill embedding requests can be rate limited with
`max_embeddings_per_second` or an injected limiter. Events missing a thumbnail
or description skip only the unavailable modality and are recorded as
non-vectorizable without repeated error logs.

Changing the embedding model creates a new generation shadow index identified by
model ID, model version, dimensions, and preprocessing version. New events are
dual-written to the active and shadow generations, while historical events are
backfilled into the shadow generation. Coverage and quality validation must pass
before the active alias switches atomically. Queries keep a consistent active
model version during the switch, the previous generation remains available for
rollback without rebuilding vectors, and retired generations are cleaned up only
after a configurable delay.

Vector retention cleanup runs independently of the semantic search switch.
Expired vectors are removed in shards by event retention policy, releasing whole
UTC time partitions in batches when every vector in the partition is expired and
deleting expired rows from partially expired partitions without affecting
retained vectors. Administrators can run explicit cleanup across partitions,
models, cameras, sites, modalities, event IDs, or a cutoff time even when
semantic search is disabled.

Semantic vector retrieval pushes access-control camera scopes, site and camera
filters, time bounds, labels, and event attribute predicates into the vector
store query before ranking. The legacy semantic search path prefilters
authorized and eligible event IDs and expands KNN candidates until the
filtered result set is filled, so closer unauthorized or filtered-out records
cannot occupy the global top candidates and crowd out valid matches.
Unauthorized matches are never returned.

Semantic search uses cursor pagination and configurable candidate expansion
rather than a fixed 100-result truncation. The `events/search` endpoint accepts
a `cursor` query parameter and returns an `X-Next-Cursor` response header when
another page exists. Ordering always includes the event identifier as an
explicit tie breaker for relevance, score, speed, and date sorts, so pages do
not duplicate or omit results and a filter change cannot rewind the cursor.
`semantic_search.candidate_limit` controls how many vector candidates are
expanded before filtering and pagination; the default is 500, and
administrators can raise it or tune it lower for selective filters.

Multimodal semantic search shares versioned normalization statistics and
fusion weights across control-plane replicas, keyed by the full embedding model
identity and modality in the shared database instead of a node-local
`.search_stats.json` file. `semantic_search.fusion_version`,
`semantic_search.visual_weight`, and
`semantic_search.description_weight` configure the visual and description
fusion. Results report the fused score, fusion version, source modalities, and
explicit missing modalities. When only one requested modality has a vector for
an event, the available modality score is used unchanged and the missing
modality is identified rather than treated as zero or a default high score.

Semantic search query responses include index metadata both as response headers and,
for error responses, in the JSON body. `X-Semantic-Index-State`,
`X-Semantic-Index-Incomplete`, `X-Semantic-Active-Model-Version`,
`X-Semantic-Index-Metadata`, coverage range, backfill progress, data lag, warning,
and degraded reason headers describe the requested scope. Backfilling and degraded
responses warn that results may be incomplete, and degraded responses report the
degraded reason and affected coverage range without marking coverage complete. If
the vector store is unavailable or a query fails, the API returns HTTP 503 with
`error: vector_store_unavailable` instead of a successful empty result list.

Edge nodes can generate event vectors locally and upload compact vector records
through the persistent outbox in bounded batches. Generation failures and
unavailable source modalities do not interrupt local event processing, and
outbox accumulation and idempotent delivery continue while the edge is offline.
Single-node deployments use `SingleNodeVectorIndexer` to generate and upsert
event vectors directly into the local vector store through the complete local
embedding path.

Trigger, face identity, and agent memory vectors use isolated vector domains
with lifecycles independent from the event vector table. Semantic trigger
vectors are authored as versioned configuration, synchronized on demand to edge
nodes, cached for local evaluation, and evaluated offline for low-latency
triggers. Face identity mean vectors remain in a small local identity directory
that is loaded and matched locally and is not merged into the global event
vector index. Agent memory uses a separate namespace store that enforces user
and conversation scope isolation on every recall, delete, and clear operation
and rejects dimension or model mismatches.

## Vector Operations Runbook

### Vector Schema

Operational vector storage uses the `eventvector` table with one row per
`(event_id, modality, model_id, model_version, dimensions, preprocessing_version)`
key. Each row stores `site_id`, `camera_id`, the `float32` embedding BLOB,
`event_time`, `label`, JSON `attributes`, and the UTC day `time_partition`
(`YYYY-MM-DD`). Indexes cover `time_partition`, `(site_id, camera_id, event_time)`,
and the full model identity. `SqliteVectorStore` creates the table and indexes
idempotently and uses WAL mode for file-backed databases, so existing rows remain
queryable during an upgrade and multiple readers can run while writes commit.

Run the migration tests together with the vector store contract tests after a
schema change:

```bash
python3 -u -m unittest myVision.test.test_scale_vector_stores myVision.test.test_scale_vector_retention
```

### Model Upgrade

Model upgrades use generation-isolated shadow indexes rather than overwriting
the active model. The procedure validated by the shadow-index integration tests
is:

1. Create a shadow generation with `ShadowIndexManager.create_shadow_generation`
   using the new `ModelVersion` (model ID, model version, dimensions, and
   preprocessing version).
2. Keep serving the active generation while new events are dual-written to the
   active and shadow generations through `ShadowIndexManager.dual_write` or
   `write_new_event`.
3. Backfill historical events into the shadow generation with
   `backfill_generation`, which reuses checkpointed backfill shards.
4. Validate coverage and quality with `validate_generation`. Do not activate a
   generation that fails validation or has missing coverage.
5. Switch the active alias atomically with `activate`. Queries remain pinned to
   one consistent active model version during the switch.
6. If quality regresses, call `rollback` to restore the previous generation
   without rebuilding vectors. Retired generation vectors are removed only with
   `cleanup_expired` after the configured cleanup delay.

| Verification step | Command |
| --- | --- |
| Shadow switch, rollback, and delayed cleanup | `python3 -u -m unittest myVision.test.test_scale_shadow_index` |
| Backfill resume and idempotency | `python3 -u -m unittest myVision.test.test_scale_vector_backfill` |

### Backfill

`VectorBackfillEngine` performs incremental full-retention backfill for event
vectors. It plans camera and time shards, processes recent intervals first,
writes idempotent `VectorRecord` upserts, applies rate limits, reports progress,
and persists completed shards and keyset cursors in a checkpoint store. Use
`LocalStateBackfillCheckpointStore` for a durable edge or node checkpoint and
`MemoryBackfillCheckpointStore` in tests. Re-running a completed interval or
resuming after process restart neither duplicates vectors nor skips incomplete
shards. Events with no available source data are recorded as
`NonVectorizableRecord` entries instead of failing the backfill, and the
semantic index state machine transitions `disabled`, `backfilling`, `ready`,
and `degraded` as coverage and errors change.

```bash
python3 -u -m unittest myVision.test.test_scale_vector_backfill myVision.test.test_scale_semantic_index
```

### Retention Cleanup and Explicit Cleanup

`VectorRetentionManager.cleanup_expired` runs regardless of whether semantic
search is enabled. It resolves each camera retention policy through site and
camera inheritance, scans candidate UTC partitions oldest first, batch deletes
fully expired partitions with `delete_time_partitions`, and deletes only
expired rows from partially expired partitions using `delete_vectors` with the
camera cutoff. Retained-period vectors stay intact. Use `max_partitions` to run
bounded incremental cleanup shards and inspect `has_more` or
`remaining_partitions` to schedule the next shard.

`cleanup_explicit` is an administrator action independent of the semantic
search switch and retention policy. Select vectors by partition, model, camera,
site, modality, event IDs, or cutoff time. Deleting only whole partitions uses
`delete_time_partitions`; combined filters use `delete_vectors`.

| Verification step | Command |
| --- | --- |
| Partition release, retained data, disabled-state cleanup, explicit cleanup | `python3 -u -m unittest myVision.test.test_scale_vector_retention` |
| Edge vector outbox delivery and single-node local indexing | `python3 -u -m unittest myVision.test.test_scale_edge_vectors` |

### Capacity Estimation Method

Estimate event vector storage from the indexed event rate, modalities, embedding
dimensions, metadata overhead, retention days, generation copies, and reserved
headroom. Use decimal GB (10^9 bytes) consistently:

```text
raw_embedding_bytes = dimensions * 4
estimated_bytes_per_record = (raw_embedding_bytes + metadata_overhead_bytes) * write_amplification
bytes_per_day = events_per_day * average_indexed_modalities * estimated_bytes_per_record
retained_bytes = bytes_per_day * retention_days * active_generations
provisioned_bytes = retained_bytes / (1 - reserved_ratio)
```

`metadata_overhead_bytes` starts at 512 bytes for SQLite row, label, attributes,
and index overhead. `write_amplification` starts at 1.25 to account for WAL,
page fragmentation, and safety margin. `active_generations` is 1 in steady state
and 2 during a shadow model backfill. `reserved_ratio` defaults to 0.3, giving
approximately 30 percent headroom.

Worked example: 1,000,000 events per day, one thumbnail modality, 512
dimensions, 90 days retention, one generation, and the default 0.3 reserved
ratio:

```text
estimated_bytes_per_record = (512 * 4 + 512) * 1.25 = 3200 bytes
bytes_per_day = 1,000,000 * 1 * 3200 = 3.2 GB
retained_bytes = 3.2 GB * 90 * 1 = 288 GB
provisioned_bytes = 288 GB / 0.7 = 411.4 GB
```

Adding description embeddings doubles `average_indexed_modalities` and yields
576 GB retained or approximately 822.9 GB provisioned. A shadow backfill of two
models doubles `active_generations` temporarily.

Calibrate the estimate on the target hardware and dataset: index a synthetic
sample with the production `ModelVersion`, record the `eventvector` table and
index file growth, divide by the number of records to obtain measured bytes per
record, and replace `(dimensions * 4 + metadata_overhead_bytes) *
write_amplification` with that measured value. Recalculate for the peak
`events_per_day`, retention template, modality mix, and concurrent shadow
generation, then verify that provisioned bytes remain below the node storage
budget after applying `reserved_ratio`.

See `docs/docs/development/scale-baseline.md` for the full capacity planning
baseline covering 1,000,000, 2,000,000, and 5,000,000 events per day, 90-day
retention, 50 to 70 cameras per node, 30 percent headroom, recording and vector
estimates, calibration steps, and the regulatory notice.

## Configuration Field Reference

The following tables list every new configuration field, its parser default,
and its inheritance behavior. The defaults match the Pydantic models in
`myVision/config/scale.py`, `myVision/config/classification.py`, and
`myVision/config/camera/camera.py`.

### Global and Deployment Fields

| Field | Type | Default | Inheritance and compatibility |
| --- | --- | --- | --- |
| `deployment.mode` | `all-in-one` / `control-plane` / `edge-agent` | `all-in-one` | Existing single-node behavior; no external database or message system required. |
| `deployment.node_id` | string or null | `null` | Used when running as an edge agent. |
| `deployment.control_plane_url` | string or null | `null` | Edge-initiated outbound control-plane endpoint. |
| `deployment.media_access.mode` | `direct-signed` / `tunnel-gateway` | `direct-signed` | Selected from deployment network conditions; legacy placeholder URLs remain when direct signed mode has no signing key. |
| `deployment.media_access.signing_key` | string or null | `null` | Shared HMAC key for direct signed edge URLs or a fallback gateway secret. |
| `deployment.media_access.public_base_url` | string or null | `null` | Client-facing HTTP base URL for direct signed edge media. |
| `deployment.media_access.gateway_url` | string or null | `null` | Controlled gateway URL; required for `tunnel-gateway` mode. |
| `deployment.media_access.gateway_token` | string or null | `null` | Shared HMAC secret for gateway grants; falls back to `signing_key`. |
| `deployment.media_access.grant_ttl_seconds` | integer >= 1 | `300` | Maximum playback grant lifetime in seconds. |
| `semantic_search.enabled` | boolean | `false` | Global master switch; when `false`, all site and camera switches resolve to `false`. |
| `semantic_search.candidate_limit` | integer in `[1, 1000000]` | `500` | Maximum vector candidates expanded per semantic search before filtering and pagination; raises recall for selective filters without a fixed 100-result truncation. |
| `semantic_search.fusion_version` | string with length >= 1 | `v1` | Version label stored with the shared model-versioned fusion weights and returned with fused results. |
| `semantic_search.visual_weight` | float in `[0, 1]` | `0.65` | Weight for thumbnail similarity in visual and description score fusion; must sum to 1 with `description_weight`. |
| `semantic_search.description_weight` | float in `[0, 1]` | `0.35` | Weight for description similarity in visual and description score fusion; must sum to 1 with `visual_weight`. |
| `retention_policy.template` | `30d` / `90d` / `180d` / `custom` | `90d` | Default retention template for deployments without an explicit override. |
| `retention_policy.retention_days` | integer >= 1 or null | `null` | Required when `template` is `custom`; otherwise overrides the template at the same level. |
| `capacity_budget.max_cameras` | integer >= 0 or null | `null` | Unlimited when unset; inherits from the nearest explicit level. |
| `capacity_budget.max_event_rate` | number >= 0 or null | `null` | Events per second; unlimited when unset. |
| `capacity_budget.max_embedding_rate` | number >= 0 or null | `null` | Embeddings per second; unlimited when unset. |
| `capacity_budget.max_storage_bytes` | integer >= 0 or null | `null` | Storage budget in bytes; unlimited when unset. |
| `capacity_budget.max_accelerator_slots` | integer >= 0 or null | `null` | GPU/NPU task slots; unlimited when unset. |
| `capacity_budget.reserved_ratio` | float in `[0, 1)` | `0.3` | Fraction of each capacity dimension reserved as headroom. |
| `capacity_alert_thresholds.event_rate` | number >= 0 or null | `null` | Events per second threshold that raises an event rate alert when exceeded. |
| `capacity_alert_thresholds.capacity_ratio` | float in `[0, 1]` or null | `null` | Maximum usage-to-capacity ratio that raises a capacity alert when exceeded. |
| `capacity_alert_thresholds.embedding_latency_ms` | number >= 0 or null | `null` | Embedding latency in milliseconds threshold for an alert when exceeded. |
| `capacity_alert_thresholds.retention_warning_days` | integer >= 1 or null | `null` | Estimated retention days below which a retention alert is raised. |
| `sites` | map | `{}` | Empty for legacy configurations; sites are optional. |
| `edge_nodes` | map | `{}` | Empty for legacy configurations; edge nodes are optional. |
| `camera_groups` | map | `{}` | UI display grouping only; never used for scheduling, permissions, retention, or semantic search. |

### Site, Edge Node, and Camera Fields

| Field | Type | Default | Inheritance and compatibility |
| --- | --- | --- | --- |
| `sites.<site>.name` | string or null | `null` | Optional display name. |
| `sites.<site>.semantic_search.enabled` | boolean or null | `null` | Unset inherits the global switch. |
| `sites.<site>.retention_policy` | object or null | `null` | Unset inherits the global retention policy. |
| `sites.<site>.capacity_budget` | object or null | `null` | Unset inherits the global capacity budget. |
| `sites.<site>.capacity_alert_thresholds` | object or null | `null` | Unset fields inherit the global alert thresholds. |
| `edge_nodes.<node>.site` | string or null | `null` | Must reference a defined site; a site may contain multiple edge nodes. |
| `edge_nodes.<node>.capabilities` | list | `[]` | Advertised capabilities such as `gpu` or `npu`. |
| `edge_nodes.<node>.capacity_budget` | object or null | `null` | Optional node-specific budget. |
| `cameras.<camera>.site` | string or null | `null` | Must reference a defined site; unset keeps legacy single-node behavior. |
| `cameras.<camera>.semantic_search.enabled` | boolean or null | `null` | Unset inherits the site value, which inherits the global switch. |
| `cameras.<camera>.retention_policy` | object or null | `null` | Unset inherits the site policy, which inherits the global policy. |
| `cameras.<camera>.capacity_budget` | object or null | `null` | Unset inherits the site budget, which inherits the global budget. |

An optional `edge_nodes.<node>.deployment` object configures control-plane
managed SSH deployment for that edge node:

- `host` (required): SSH hostname or IP address of the edge node, without
  whitespace and not starting with a dash.
- `ssh_port`: SSH port from 1 through 65535. Defaults to `22`.
- `username`: SSH username. Defaults to `root`.
- `identity_file`: optional private key path on the control plane used for
  OpenSSH authentication when `password` is not set.
- `password`: optional SSH password used for OpenSSH password authentication.
  When set, it takes precedence over `identity_file`. The password is stored in
  `config.yml`.
- `remote_dir`: optional absolute directory on the edge node for generated
  configuration and media. Defaults to `/opt/frigate-edge/<node_id>`.
- `image`: edge agent container image. Defaults to
  `ghcr.io/daniel7703/myvision:stable`. The legacy default
  `ghcr.io/blakeblackshear/frigate:stable` is normalized to the myVision image
  because the upstream image does not include edge agent support. Before
  starting the container, the control plane builds a derived image on the edge
  node from this base image and the control plane's current runtime code and
  web assets.
- `control_plane_url`: optional `ws`, `wss`, `http`, or `https` URL override
  used by the deployed edge agent. When empty, the URL is derived from the
  control-plane request URL and converted to the `/edge/connect` WebSocket
  endpoint. If the request URL uses a loopback host such as `127.0.0.1` or
  `localhost`, the control plane substitutes the local address used to reach
  the edge node, preserving the request port.
- `media_port`: edge media port from 1 through 65535. Defaults to `5002`.
- `public_base_url`: optional `http` or `https` media origin for direct signed
  playback URLs, without a query string or fragment. When empty, the origin
  defaults to `http://<host>:<media_port>`.
The deployment object is omitted from generated edge agent configuration so
the deployed agent does not recursively manage other nodes.

### Inheritance Rules

- **Semantic search switch:** global `false` always resolves to `false`,
  regardless of site or camera values. With global `true`, an explicit camera
  value wins over an explicit site value; otherwise the value inherits from
  the nearest level. The resolved source is reported as `global`, `site`, or
  `camera`; policies that fall back to a built-in value report `default` as
  their source.
- **Retention:** the precedence order is camera, then site, then global, then
  the default template of 90 days. Within one level, an explicit
  `retention_days` overrides the template value, and an `asset_overrides` entry
  overrides the scalar value for that asset category. A `custom` template
  without `retention_days` is rejected, as are values below 1 day.
- **Capacity budget:** budgets are recursively merged in the order default,
  global, site, camera. Explicit fields override matching fields at the
  previous level, while unset fields are inherited. Nested maps are merged
  key by key, lists and scalars replace the inherited value, and input mappings
  are never mutated.
- **Single-node compatibility:** with no new fields, `deployment.mode` is
  `all-in-one`, `semantic_search.enabled` is `false`, `sites` and
  `edge_nodes` are empty, and camera placement remains local. The new fields are
  optional and do not change legacy parsing or API behavior.

## Configuration Example

```yaml
mqtt:
  host: mqtt.example.internal

deployment:
  mode: all-in-one

semantic_search:
  enabled: false
  candidate_limit: 500
  fusion_version: v1
  visual_weight: 0.65
  description_weight: 0.35

retention_policy:
  template: 90d

capacity_budget:
  max_cameras: 70
  max_event_rate: 2000
  max_embedding_rate: 200
  max_storage_bytes: 1000000000000
  max_accelerator_slots: 4
  reserved_ratio: 0.3

sites:
  site-a:
    name: Site A
    semantic_search:
      enabled: true
    retention_policy:
      template: 90d
    capacity_budget:
      max_cameras: 120

edge_nodes:
  edge-1:
    site: site-a
    capabilities:
      - gpu
      - npu
    capacity_budget:
      max_cameras: 60
      max_event_rate: 2000
      max_embedding_rate: 200
      max_storage_bytes: 1000000000000
      max_accelerator_slots: 4

cameras:
  front_gate:
    site: site-a
    semantic_search:
      enabled: true
    retention_policy:
      template: custom
      retention_days: 45
      asset_overrides:
        event_metadata: 90
        thumbnails: 30
    ffmpeg:
      inputs:
        - path: rtsp://viewer:password@10.0.0.10:554/stream1
          roles:
            - detect
            - record
    detect:
      width: 1280
      height: 720
      fps: 5
```

## NAT and Firewall Deployment Example

In this topology the control plane and controlled media gateway sit on a network
reachable by browsers and edge nodes, for example behind a TLS reverse proxy at
`nvr.example.com`. Edge nodes keep cameras and media on the private network and
dial out to the control plane. Use `tunnel-gateway` media access so remote
playback never requires an inbound port on the edge LAN.

Control plane configuration on `nvr.example.com`:

```yaml
mqtt:
  host: mqtt.example.internal

deployment:
  mode: control-plane
  media_access:
    mode: tunnel-gateway
    gateway_url: https://nvr.example.com/media-gateway
    gateway_token: replace-with-shared-secret
    grant_ttl_seconds: 300

sites:
  site-a:
    name: Site A

edge_nodes:
  edge-1:
    site: site-a
    capabilities:
      - gpu

cameras:
  front_gate:
    site: site-a
    ffmpeg:
      inputs:
        - path: rtsp://10.0.0.21:554/stream1
          roles:
            - detect
            - record
    detect:
      width: 1280
      height: 720
      fps: 5
```

Edge agent configuration on the private site network:

```yaml
mqtt:
  host: mqtt.example.internal

deployment:
  mode: edge-agent
  node_id: edge-1
  control_plane_url: wss://nvr.example.com/edge/connect
  media_access:
    mode: tunnel-gateway
    gateway_url: https://nvr.example.com/media-gateway
    gateway_token: replace-with-shared-secret
    grant_ttl_seconds: 300

sites:
  site-a:
    name: Site A

cameras:
  front_gate:
    site: site-a
    ffmpeg:
      inputs:
        - path: rtsp://10.0.0.21:554/stream1
          roles:
            - detect
            - record
    detect:
      width: 1280
      height: 720
      fps: 5
```

Firewall rules for this example:

- Allow outbound `wss://` (TCP 443) from each edge node to `nvr.example.com`.
- Allow browser and client HTTPS access to `nvr.example.com` and its
  `/media-gateway` endpoint.
- Do not forward or expose any inbound port on the edge private network. Camera
  RTSP streams remain local to the edge node, and edge nodes register their
  media tunnel outbound.

For a flat LAN where clients can reach the edge media server directly, keep
`direct-signed` mode and set the same `signing_key` on the center and edge
agents, plus `public_base_url` when the client-facing edge origin differs from
the registered edge URI.

## Interface Boundaries

Scale adapters implement the contracts in `myVision/scale/`:

- `MetadataRepository` for sites, edge nodes, cameras, and events;
- `VectorStore` for versioned event vectors and filtered semantic queries;
- `EventBus` for local and clustered event delivery;
- `MediaLocator` for center media metadata, availability, playback grants, and edge media location queries;
- `NodeScheduler` for capacity-aware camera placement;
- `PolicyResolver` for global, site, and camera inheritance;
- `ConfigQuery` for scoped configuration views.

The single-node deployment uses local adapters. The cluster deployment uses
control-plane and edge adapters with the same external semantics. See
[Scale Architecture](../development/scale-architecture.md) for the deployment
boundaries and migration constraints.

## Migration Constraints

- Start from an existing single-node deployment; no new fields are required.
- Add sites before referencing them from cameras or edge nodes.
- Keep `camera_groups` for display only; use `sites` for policy and placement
  scope.
- When moving to cluster mode, register the existing node as an edge node,
  migrate metadata, and keep the old configuration semantics intact.
- Do not mix vectors from different model versions in one active index.

### Single-Node to Cluster Migration

The migration tool in `myVision/scale/migration.py` converts an existing
all-in-one deployment into an edge node managed by a control plane while
preserving the existing cameras, sites, policies, historical events, recordings,
review items, and other metadata. The source configuration becomes
`deployment.mode: edge-agent` with the original node registered as `edge_nodes`
on the control plane, and the control-plane configuration becomes
`deployment.mode: control-plane`. Source cameras without a `site` receive the
target site, and conflicting camera, site, or node definitions are rejected
before any deployment file is changed.

Run the migration with the existing single-node config and database paths and
the target control-plane config and database paths:

```bash
python3 -m myVision.scale.migration migrate \
  --source-config /config/config.yml \
  --source-database /config/frigate.db \
  --control-plane-config /center/config.yml \
  --control-plane-database /center/frigate.db \
  --node-id edge-1 \
  --site-id site-a \
  --control-plane-url ws://control-plane:5001/edge/connect \
  --capability gpu
```

The command prints a JSON result containing the manifest path, normalized
paths, node identity, metadata copy statistics, and skipped internal tables.
Backups of the source and any pre-existing target configuration and SQLite
databases are stored under
`<source-database-parent>/cluster-migration/<timestamp>-<node-id>-<suffix>/backup/`
unless `--migration-dir` selects another directory. Existing control-plane
metadata is preserved and merged by row id, while `scale_*` runtime state and
`migratehistory` are not copied so the target control plane builds fresh
runtime state from its own configuration.

After migration, start the control plane with
`python3 -u -m myVision --mode control-plane`, start the original host with
`python3 -u -m myVision --mode edge-agent`, and verify that cameras continue
running locally and that `GET /events` on the control plane returns the
migrated historical events. To roll back, pass the manifest path from the
migration output:

```bash
python3 -m myVision.scale.migration rollback \
  --manifest /config/cluster-migration/<timestamp>-edge-1-<suffix>/manifest.json
```

Rollback restores the source config and database byte for byte, restores any
pre-existing control-plane files, removes control-plane files created by the
migration, and can be executed again safely without losing data. The command
returns JSON with `status: "rolled-back"`, the restored and removed paths, and
`already_rolled_back` for repeated invocations.

See [Scale Operations Runbook](../development/scale-operations-runbook.md) for
the complete feature-switch, rollback, backup recovery, and legacy data
compatibility runbook validated by `scripts/run_scale_operations_drill.py`.

## Management API and Operations

The scale management endpoints require an administrator token. Set these shell
variables before running the examples:

```bash
export FRIGATE_URL="http://127.0.0.1:8971"
export FRIGATE_TOKEN="<admin-token>"
export AUTH_HEADER="Authorization: Bearer ${FRIGATE_TOKEN}"
```

All examples use `curl` with `-sS` so a failed HTTP request is visible. Responses
include a JSON object with either status data or a `detail` error message.

### List Pagination, Filtering, and Field Trimming

List endpoints accept `limit`, cursor pagination, and a comma-separated
`fields` projection. `GET /events`, `GET /review`, `GET /recordings`, and
`GET /stats/history` return the next cursor in the `X-Next-Cursor` response
header. `GET /events/summary`, `GET /cameras`, `GET /nodes`, and
`GET /stats/history` also support deterministic cursor paging, and
`/events/summary`, `/cameras`, and `/nodes` return `next_cursor` in the
response body. Invalid cursors, unsupported fields, or cursor plus offset
combinations return HTTP 400 with the standard error shape:

```json
{
  "success": false,
  "message": "Invalid cursor"
}
```

Event pagination keeps an explicit event id tie breaker so pages do not repeat
or skip rows. The example requests two trimmed events sorted newest first:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/events?limit=2&fields=id,label,camera&sort=date_desc&has_clip=1"
```

The response is a JSON array containing only the selected fields, and the next
request passes the `X-Next-Cursor` header value as `cursor`:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/events?limit=2&fields=id,label,camera&sort=date_desc&has_clip=1&cursor=<next-cursor>"
```

`/events/summary` accepts `cameras`, `limit`, `cursor`, and `fields` and returns
summary rows sorted by day, camera, label, sub-label, data, and zones.
`/review` supports `limit`, `cursor`, and `fields` with date sort validation.
`/front_door/recordings` supports range filters, `limit`, `cursor`, and
`fields`; cursors use `start_time` plus recording id tie breaking.
`/cameras` supports `site`, `node`, `limit`, `cursor`, and `fields`, and returns
the authenticated user's allowed cameras:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/cameras?site=site-a&fields=camera,site,detect_fps,record_enabled"
```

```json
{
  "cameras": [
    {
      "camera": "front_door",
      "site": "site-a",
      "detect_fps": 5,
      "record_enabled": false
    }
  ],
  "count": 1,
  "total": 1,
  "next_cursor": null
}
```

`/nodes` supports `site`, `limit`, `cursor`, and `fields` and returns a
deterministic node id order with pagination metadata:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/nodes?site=site-a&limit=1&fields=node_id,site_id"
```

```json
{
  "nodes": [
    {
      "node_id": "edge-a",
      "site_id": "site-a"
    }
  ],
  "count": 1,
  "total": 2,
  "next_cursor": "<opaque-cursor>"
}
```

Default responses trim detail fields. Events omit `data`, `box`, and
`thumbnail`, recordings omit `segment_size` and `motion_heatmap`, reviews omit
`data`, nodes return lightweight status fields, cameras default to `camera`,
`site`, `node_id`, and `enabled`, and `/stats/history` defaults to
`service.last_updated`, `cameras.camera_fps`, and `detectors.detection_fps`.
Request additional fields explicitly with `fields`. `GET /recordings/summary`
and `GET /recordings/unavailable` issue a constant number of SELECT statements
regardless of how many cameras are in scope, and the query count tests in
`myVision/test/http_api/test_http_scale_list_pagination.py` verify the count
does not grow from 2 to 20 cameras.

### Search Events Semantically

Semantic event search uses the `/events/search` endpoint. The documented example
requests both description and thumbnail modalities for one camera, requests 25
results, and sorts by relevance:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/events/search?query=person%20at%20gate&search_type=description,thumbnail&cameras=front_door&limit=25&sort=relevance"
```

Pass the `X-Next-Cursor` response header value as the `cursor` query parameter to
fetch the next page. Do not combine `cursor` with `offset`. The response is a JSON
array of events whose vector matches include `search_score`, `search_distance`,
`search_source`, `search_sources`, `search_missing_modalities`, and
`search_fusion_version`. The legacy `search_distance` and `search_source` fields
remain available for compatibility.

Permission semantics are enforced before vector ranking: only cameras and sites
allowed for the authenticated user and enabled for semantic search participate
in candidate retrieval, and filters for cameras, labels, time ranges, and event
attributes are applied to eligible event IDs before vector queries. Unauthorized
events are never returned, and a closer unauthorized match cannot displace an
allowed result. The `cameras` filter accepts a comma-separated camera list or
`all`, which is intersected with the user's allowed camera scope.

Every semantic search response describes the requested scope with
`X-Semantic-Index-State`, `X-Semantic-Index-Incomplete`,
`X-Semantic-Active-Model-Version`, `X-Semantic-Index-Metadata`, and optional
coverage start, coverage end, backfill completed, backfill total, backfill
progress, data lag, warning, and degraded reason headers. The active model
header is a compact JSON object with `model_id`, `model_version`, `dimensions`,
and `preprocessing_version`. When the index is `backfilling` or `degraded`, the
incomplete header is `true` and the warning explains that results may be
incomplete; degraded responses also include the degraded reason and affected
coverage range. A vector store failure returns HTTP 503 with
`{"success":false,"error":"vector_store_unavailable", ...}` and the same index
metadata instead of an empty successful response.

### Check Admission and Node Backpressure

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"camera_id":"front_gate","node_id":"edge-a","allow_degraded":false}' \
  "${FRIGATE_URL}/scheduler/admission"
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"healthy":true,"runtime":{"degraded_reasons":["embedding_backlog"],"backpressure":{"state":"backpressure"},"drop_counters":{"embedding_backpressure":2}}}' \
  "${FRIGATE_URL}/nodes/edge-a/heartbeat"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/nodes/edge-a"
```

### Inspect Sites, Scheduler State, and Capacity

List configured and registered sites and inspect one site's nodes and cameras:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/sites"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/sites/site-a"
```

Site responses include `name`, `semantic_search`, `retention_policy`,
`capacity_budget`, and `capacity_alert_thresholds`, along with the existing
node and camera summary fields. Management reads return `config_version`,
`etag`, an `ETag` response header, and `X-Config-Version`.

### Manage Site and Edge Node Configuration

Administrators can create, replace, and delete persistent Site and EdgeNode
configuration entries in the YAML configuration file. The endpoints require an
administrator token and return a consistent error object with `success: false`,
`message`, and an `error` object with a code, readable reason, and field path
when applicable.

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/edge-nodes"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/edge-nodes/edge-1"

curl -sS -X PUT -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -H 'If-Match: "cfg-1-<digest>"' \
  -d '{"name":"Site A","semantic_search":{"enabled":true},"retention_policy":{"template":"custom","retention_days":14},"capacity_budget":{"max_cameras":8},"capacity_alert_thresholds":{"capacity_ratio":0.8}}' \
  "${FRIGATE_URL}/sites/site-a"

curl -sS -X PUT -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"site":"site-a","capabilities":["gpu"],"capacity_budget":{"max_cameras":4}}' \
  "${FRIGATE_URL}/edge-nodes/edge-1"

curl -sS -X DELETE -H "${AUTH_HEADER}" \
  -H 'If-Match: "cfg-2-<digest>"' "${FRIGATE_URL}/edge-nodes/edge-1"

curl -sS -X DELETE -H "${AUTH_HEADER}" "${FRIGATE_URL}/sites/site-a"
```

`PUT /sites/{site_id}` and `PUT /edge-nodes/{node_id}` perform full replacement
of the named configuration entry. `retention_policy.template: custom` requires
`retention_days`, and an EdgeNode with a non-null `site` must reference an
existing Site. Deletion of a Site referenced by a camera or EdgeNode returns
HTTP 409 with the blocking `references` lists and preserves the configuration;
deletion of an EdgeNode removes only its persistent configuration and does not
delete NodeRegistry runtime records or desired-state history.

Configuration writes are serialized by a file lock, validated as a full
`FrigateConfig` before an atomic YAML replacement, and rolled back if validation
or runtime refresh fails. A stale `If-Match` value returns HTTP 409 with
`current_version` and `current_etag`. A busy configuration lock returns HTTP
503 with `error.code: config_locked`. Successful writes refresh runtime state,
increment the configuration version, publish config change notifications, and
return `config_version`, `etag`, and `restart_required` while the next
desired-state query for an affected node uses the new desired version.
Successful Site and EdgeNode writes return `restart_required: false` because the
runtime configuration state is refreshed in place; writing these configuration
entries does not require a service restart.

Administrators can read and update the saved deployment mode with the
following endpoints. `PUT /deployment/mode` accepts only a JSON object with a
`mode` value of `all-in-one` or `control-plane`, preserves the other
`deployment` settings in `config.yml`, and returns `restart_required: true`
when the saved mode differs from the running process mode:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/deployment/mode"

curl -sS -X PUT -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -H 'If-Match: "cfg-1-<digest>"' \
  -d '{"mode":"control-plane"}' "${FRIGATE_URL}/deployment/mode"
```

The deployment mode response reports `configured_mode`, `running_mode`,
`effective_mode`, `override_source`, `override_mode`, `available_modes`,
`edge_channel_enabled`, and `restart_required`. The effective mode applies the
runtime override precedence: `--mode` first, then `FRIGATE_DEPLOYMENT_MODE`,
then the configured mode. A stale `If-Match` returns HTTP 409
`version_conflict`; invalid modes or extra fields return HTTP 400
`validation_error`.

When the control plane is running with the edge channel enabled, an
administrator can deploy a configured EdgeNode directly from the control plane.
The EdgeNode must include a non-null `deployment` object:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/edge-deployments"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/edge-deployments/edge-1"
curl -sS -X POST -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/edge-nodes/edge-1/deploy"
```

Direct deployment requires the process to be running in `control-plane` mode
with the edge channel enabled; otherwise `POST /edge-nodes/{node_id}/deploy`
returns HTTP 409 `control_plane_required`. The control plane generates an
edge-agent `config.yml` and `docker-compose.yml`, validates the generated
configuration, creates the remote directory and media directory, uploads both
files with OpenSSH `ssh` and `scp` using key-based authentication or a
configured SSH password (passed to OpenSSH through a temporary askpass helper
instead of command line arguments), packages its current `myVision` runtime
code, database migrations, and built web assets into a runtime overlay archive,
uploads that archive, and runs a remote Docker build that applies the overlay
to the configured base image. The derived image is tagged with the configured
`image` value and used by `docker compose up -d --remove-orphans` on the target
host. The generated Compose service overrides the container health check to
probe the edge media `/healthz` endpoint on the configured media port. The remote build step uses an extended timeout of 4 hours, pulls the base
image when it is not already present, and removes the temporary build directory
and uploaded archive on completion. Deployments run
asynchronously in a background thread: `POST /edge-nodes/{node_id}/deploy`
returns HTTP 202 with the initial `deploying` status, and clients poll
`GET /edge-deployments` or `GET /edge-deployments/{node_id}` for progress. The
container start step also uses an extended timeout of 4 hours so the first
deployment can pull the edge agent image on slow links without blocking the
HTTP request. Generated
configuration uses `deployment.mode: edge-agent`, the node identifier,
snapshot and event payloads for that node, and media access settings derived
from the control-plane configuration. If direct-signed media access has no
`signing_key`, the control plane generates and persists one in `config.yml`
before building the deployment artifacts. Deployment status is tracked per node as
`not_deployed`, `deploying`, `deployed`, or `failed` and includes the target
host, remote directory, generated control-plane URL, and error details when a
deployment fails. A missing deployment target returns HTTP 400
`deployment_not_configured`; a concurrent deployment returns HTTP 409
`deployment_in_progress`; SSH, Docker Compose, validation, and
control-plane URL failures return structured errors with code, message, and
field details when applicable. Errors raised after a background deployment
starts are recorded in the node deployment status.

### Manage Sites and Edge Nodes in the Web UI

Administrators can manage Site and EdgeNode configuration, node lifecycle, and
desired state from **System -> Scale** in the web interface. The management
views and the underlying `/sites`, `/edge-nodes`, and `/nodes` APIs require the
`admin` role. Non-administrator sessions are redirected to the Access Denied
page for the System section, and any direct management API call receives a
localized HTTP 401 or 403 permission error. All management dialogs and
validation messages are available in English and Simplified Chinese.

The **Sites** panel lists configured and inherited sites. Inherited entries
show the `Inherited` status and cannot be deleted until they are configured.
The Site form edits `name`, `semantic_search.enabled` (inherit, enabled, or
disabled), an optional `retention_policy` override, and optional
`capacity_budget` and `capacity_alert_thresholds` overrides:

- Retention templates are `30d`, `90d`, `180d`, and `custom`. The `custom`
  template requires a positive `retention_days` value. Per-asset overrides for
  recordings, event clips, event metadata, thumbnails, and semantic vectors
  must be positive whole numbers when provided.
- Capacity budget fields include `max_cameras`, `max_event_rate`,
  `max_embedding_rate`, `max_storage_bytes`, `max_accelerator_slots`, and
  `reserved_ratio`. The reserved ratio must be at least 0 and less than 1.
- Alert thresholds include `event_rate`, `capacity_ratio`,
  `embedding_latency_ms`, and `retention_warning_days`. The capacity ratio
  accepts values from 0 through 1 inclusive, and the retention warning must be
  a positive whole number.

Editing sends the loaded Site `ETag` in an `If-Match` header. If another write
has changed the configuration, the server returns HTTP 409 with
`version_conflict` and the dialog shows the current config version with a
**Reload latest** action. Reloading fetches the latest Site, refreshes the form
and `ETag`, and prevents overwriting the newer configuration. Validation
failures return HTTP 400 field errors that remain inline while the form keeps
the entered values. A busy configuration lock or temporary service failure
returns HTTP 503 and shows a retryable localized message. Deleting a configured
Site requires confirmation. A Site referenced by a camera or EdgeNode cannot
be deleted: HTTP 409 `reference_conflict` lists the blocking camera and edge
node IDs and keeps the persisted configuration intact.

The **Nodes** panel shows a **Deployment mode** card for administrators, the
persisted EdgeNode configuration entries, and the runtime node list. The
Deployment mode card switches the saved `deployment.mode` between
`all-in-one` and `control-plane`, shows the configured, effective, and running
modes plus any CLI or environment override, and presents a restart action when
the saved mode differs from the running mode. Saving uses the loaded config
`ETag`; conflicts are shown with the standard version-conflict message and the
restart dialog lets the administrator trigger the existing service restart.

Creating or editing an EdgeNode config sets an optional `site`, edits
`capabilities` as removable tags, optionally overrides the `capacity_budget`,
and optionally enables direct SSH deployment settings. Deployment settings
include the target `host`, `ssh_port`, `username`, optional `identity_file`,
`password`, and `remote_dir`, container `image`, optional `control_plane_url` override,
`media_port`, and optional `public_base_url`. A non-null `site` must reference
an existing Site; selecting or supplying an unknown Site shows a field error
and preserves the form. Deployment validation reports host, port, username, SSH
password, remote directory, image, URL, and SSH identity file errors inline. Deleting an
EdgeNode config asks for confirmation and explains that only the persisted
configuration is removed. The runtime node record and desired-state history
are preserved, and the Sites, EdgeNode config, edge deployment status, and
runtime node lists refresh after each successful change.

EdgeNode rows show the deployment status (`Not deployed`, `Deploying`,
`Deployed`, or `Failed`) and configured target when deployment settings are
present. Administrators can choose **Deploy** to confirm and start a direct
deployment. The action is disabled while the node is deploying or when the
running mode is not `control-plane` with the edge channel enabled, and any
structured deployment error is displayed in the confirmation dialog and on the
node row. Refreshing the Nodes panel refreshes both configuration and deployment
status.

Each runtime node row supports the following administrator actions:

- **Register node** opens a dialog for `node_id`, optional `site_id`,
  `version`, GPU and NPU flags, embedding model and feature tags, and numeric
  capacities (`stream_capacity`, `cpu_cores`, `memory_bytes`, `disk_bytes`, and
  `network_mbps`). The dialog submits `POST /nodes/register`. Successful
  registration refreshes the runtime node list. HTTP 400 field errors remain
  visible without clearing the form, and HTTP 503 errors show a retry prompt
  while preserving all input.
- **Cordon** and **Uncordon** require confirmation, disable duplicate
  submissions while the request is in flight, refresh the runtime node state
  on success, and show a localized error without changing the displayed state
  when the request fails.
- **Drain** starts a migration with an optional target node selected from the
  other runtime nodes. While the drain dialog is open and the node is draining,
  it polls `GET /nodes/{id}/drain` and displays remaining, unmigrated, and
  migrated cameras, in-progress segments, failure reasons, and attempt and
  completion timestamps. Completing a drain refreshes the node and migration
  lists. **Cancel drain** stops an active drain, and progress errors can be
  retried with **Refresh progress** without closing the dialog.
- **Desired state** shows `desired_version`, `applied_version`,
  `config_version`, `ETag`, localized `convergence_state`, `converged`,
  `pending_changes`, `conditions`, any reported error, `last_reported_at`, and
  the desired-state JSON payload. **Refresh** sends the current `ETag` as
  `If-None-Match`; HTTP 304 shows an up-to-date notice, and other updates
  refresh the displayed fields. Nodes without desired-state configuration
  return HTTP 404 and display an explanatory unavailable message instead of a
  generic request error.
- **Delete** removes the runtime node registration after confirmation and
  disables duplicate submissions while the request is in flight. The dialog
  explains that only the runtime registration and heartbeat state are removed,
  while persisted EdgeNode configuration, desired-state history, and lease
  history are preserved. Nodes that are draining or still own active camera
  leases return HTTP 409 `node_in_use` with draining state and active camera
  IDs, and the node remains in the list. Successful deletion refreshes the
  nodes, Sites, and migrations data. The node can be registered again later
  with the same `node_id`.

Query scheduler eligibility and capacity headroom. The optional `site` filter
limits results to one site:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/scheduler/status"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/scheduler/status?site=site-a"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/capacity"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/capacity?site=site-a"
```

`/scheduler/status` reports `healthy`, `cordoned`, `draining`, `eligible`,
`capacity`, `usage`, and violation reasons. `/capacity` reports per-node and
per-site hard capacity violations and reserved headroom violations.

### Inspect Semantic Index Status

`GET /semantic/index/status` returns semantic search enablement, enabled
cameras, and the aggregated index state, coverage, backfill progress, lag, and
warning metadata used by the management UI and search response headers:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/semantic/index/status"
```

```json
{
  "enabled": true,
  "enabled_cameras": ["front_door"],
  "status": {
    "active_model_version": {
      "model_id": "clip",
      "model_version": "ViT-B-32",
      "dimensions": 512,
      "preprocessing_version": "v1"
    },
    "state": "ready",
    "queryable": true,
    "incomplete": false,
    "coverage_start": null,
    "coverage_end": null,
    "backfill_completed": 0,
    "backfill_total": 0,
    "backfill_progress": 1.0,
    "lag_seconds": null,
    "degraded_reason": null,
    "warning": null
  }
}
```

The admin endpoint is covered by `test_semantic_index_status_endpoint` in
`myVision/test/http_api/test_http_scale_list_pagination.py`, and the web Scale
management view renders the same fields from the Indexes section.

### Register and Maintain Edge Nodes

Register an edge node with its site and advertised capabilities, then send
heartbeats so it remains eligible:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"node_id":"edge-1","site_id":"site-a","version":"1.0.0","capabilities":{"gpu":true,"stream_capacity":8}}' \
  "${FRIGATE_URL}/nodes/register"

curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"healthy":true}' "${FRIGATE_URL}/nodes/edge-1/heartbeat"
```

Repeat registration for each additional node, for example `edge-2` in
`site-a`. After registering, query `GET /nodes` or `GET /nodes/edge-1` to
confirm its status.

HTTP heartbeats and WebSocket edge heartbeats keep the node eligible and renew
every active unexpired camera lease currently held by that node. Renewal keeps
the same fencing epoch and extends `expires_at` and `grace_until` using the
lease manager defaults. Expired, released, and revoked leases are not revived
by heartbeats. Reassign or explicitly place cameras whose leases have already
expired.

### Cordon, Uncordon, and Drain Nodes

Cordon a node to stop assigning new cameras while leaving current cameras
running. Uncordon it to make it eligible again:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"cordoned":true}' "${FRIGATE_URL}/nodes/edge-1/cordon"

curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"cordoned":false}' "${FRIGATE_URL}/nodes/edge-1/uncordon"
```

Drain a node to smoothly migrate its cameras to capacity-eligible nodes. An
optional `target_node_id` pins migrations to one destination:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{}' "${FRIGATE_URL}/nodes/edge-1/drain"

curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/nodes/edge-1/drain"
```

The drain response reports `draining`, `completed`, `unmigrated_cameras`,
`migrated_cameras`, `in_progress_segments`, and `failure_reasons`. Call the
same `POST` operation again to retry any remaining cameras after addressing
failures. To stop draining without changing current ownership, run:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/nodes/edge-1/drain/cancel"
```

Each successful migration seals the source active recording segments before
transferring the camera lease and starts target recording segments under the
new epoch. If target configuration application fails, the source lease is kept
and the camera remains owned instead of becoming ownerless.

### Unregister Runtime Nodes

Administrators can remove a runtime node registration without changing
persisted configuration or history:

```bash
curl -sS -X DELETE -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/nodes/edge-1"
```

A successful response returns HTTP 200 with
`{"success":true,"node_id":"edge-1","deleted":true}`. The node disappears from
`GET /nodes`, and subsequent single-node queries, heartbeats, or lifecycle
requests for that node return HTTP 404. Registering the same `node_id` again
creates a fresh runtime record.

Deletion is rejected with HTTP 409 and `error.code: node_in_use` while the node
is draining or still owns active camera leases. The structured error includes
`error.draining` and `error.active_cameras`; cancel the drain or release and
migrate active leases before retrying. Unknown nodes return HTTP 404, invalid
identifiers return HTTP 400, and an unavailable registry returns HTTP 503.

Unregistering a runtime node only removes its NodeRegistry record. It does not
modify YAML `sites` or `edge_nodes` configuration, desired-state history, or
lease history. To remove persisted EdgeNode configuration instead, use
`DELETE /edge-nodes/{node_id}`; that operation also preserves the runtime
registration and desired-state history.

### Migrate One Camera and Inspect Migration Tasks

Manually migrate a camera to a target node:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"camera_id":"front_gate","target_node_id":"edge-1"}' \
  "${FRIGATE_URL}/migrations"

curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/migrations?camera_id=front_gate&outcome=migrated&limit=20"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/migrations/front_gate"
```

The migration result includes `outcome`, `migrated`, `from_node_id`,
`to_node_id`, `from_epoch`, `to_epoch`, `reason`, blocked dimensions, and
sealed segment metadata. Failed or rejected attempts remain in migration
history with their failure reason.

### Handle Interruptions and Reallocate Expired Cameras

After a node heartbeat timeout or lease expiration, inspect recorded
interruptions and advisories:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/migrations/interruptions?unresolved_only=true"
```

Each interruption records the previous node, epoch, lease expiration, grace
deadline, reassignable time, and duplicate-recording and replay-backfill risk
advisories. Cameras are not reassigned before the lease expiration and grace
period both elapse. Trigger reallocation and verify the result:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"target_node_id":"edge-2"}' "${FRIGATE_URL}/migrations/reassign"

curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/nodes/edge-2/drain"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/capacity?site=site-a"
```

Reallocation grants a higher fencing epoch on the new owner. Stale formal
writes with the previous epoch are rejected, and a recovered node must converge
to its latest desired state before continuing normal operation.

### Index Media Metadata and Authorize Playback

The center stores media locations, availability, and access authorization rather
than media bytes. Register media metadata after an edge segment or snapshot is
reported:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"media_id":"recording:front_gate:main:1:000001","event_id":"evt-1","camera_id":"front_gate","kind":"recording","node_id":"edge-1","uri":"http://edge-1.local/media/recordings/front_gate%3Amain%3A1%3A000001"}' \
  "${FRIGATE_URL}/media/index"
```

Inspect effective retention policies and media versus metadata differences:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/retention/policies?camera_id=front_gate"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/media/index?camera_id=front_gate"
```

The media listing marks each expired item with `expired: true` and
`query_status: "expired"` plus a `query_hint`, and returns an `expired_count`
and `retention_hint` when metadata retention exceeds media retention.

Update availability after retention deletes media or when an edge node becomes
unreachable:

```bash
curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"media_id":"recording:front_gate:main:1:000001","available":false,"reason":"expired"}' \
  "${FRIGATE_URL}/media/availability"

curl -sS -X POST -H "${AUTH_HEADER}" -H "Content-Type: application/json" \
  -d '{"available":false,"reason":"node_unavailable"}' \
  "${FRIGATE_URL}/media/nodes/edge-1/availability"
```

Authenticated clients query playback and receive an edge media location plus a
short-lived playback grant, or an explicit `forbidden`, `not_found`, or
`unavailable` response with the reason and no playback URL:

```bash
curl -sS -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/media/playback/recording:front_gate:main:1:000001?ttl_seconds=300"
```

Edge nodes expose authorized location metadata through
`GET /media/locations/recordings/<segment_id>` and
`GET /media/locations/snapshots/<snapshot_id>` on the local media service.
Unavailable media returns metadata with `available: false` and its reason
without serving a fake playback URL.

The local media service also verifies direct signed grants when the edge agent
is configured with the same `deployment.media_access.signing_key`. For
`tunnel-gateway` mode, the controlled gateway validates signed gateway URLs and
resolves media through the tunnel registered by the owning edge node, returning
`forbidden`, `not_found`, `unavailable`, or `node_unavailable` without exposing
the edge private network.

### Edge Offline Autonomy and Backfill

The edge agent composes the local runtime in `myVision/scale/edge_agent.py`.
It keeps local state, recordings, snapshots, events, media access, and the
SQLite outbox under one root directory, so capture, detection, recording, and
local event handling continue while the control plane is unreachable.

The edge runtime wires camera capture, detection, recording adoption, and
optional semantic search and face matching from the same configuration. Enable
`record.enabled` on a camera to capture MP4 segments on the edge node;
finalized segments are adopted into the local recording index. Detection is
enabled by default and streams frames through ffmpeg. When camera configuration
comes from the control plane and an ffmpeg input path uses a loopback host
(`127.0.0.1`, `localhost`, `::1`, or `0.0.0.0`), the edge agent rewrites that
host to the configured control plane hostname while preserving the port and
path. Explicit non-loopback camera addresses are left unchanged. This lets a
camera source exposed on the control plane, such as a local go2rtc stream, be
captured by a remote edge agent. If
`deployment.media_access.mode` is `direct-signed` and clients reach the edge
media listener over the LAN, set `FRIGATE_EDGE_MEDIA_HOST=0.0.0.0`,
`FRIGATE_EDGE_MEDIA_PORT`, and `deployment.media_access.public_base_url` to the
reachable address. Otherwise keep the default loopback listener and use
`tunnel-gateway` mode.

During an outage, generated events, recording indexes, snapshot indexes, and
compact vector records are buffered in the persistent outbox with global item
IDs and idempotency keys. Compact vector upload uses one record per available
modality and preserves model identity, dimensions, preprocessing version, event
metadata, and time partition.
Outbox capacity, drops, backpressure, and delivery failures are included in the
agent status summary. When the control plane becomes reachable again, the edge
initiated connection registers the node, flushes pending records in bounded
batches, and waits for center acknowledgements before clearing acknowledged
outbox records. A lost acknowledgement is retried safely because the center
ingestor deduplicates by item ID and idempotency key.

Status summaries report connection state, running cameras, runtime resources,
recording and snapshot counts, local event counts, outbox metrics, recovery
statistics, and per-camera capture frame rates and stream phases. The control
plane uses fresh status summaries and active camera leases to report live
camera activity in `/api/stats`, keeping unassigned, stale, or disconnected edge
cameras offline. The control plane does not require inbound access to the edge
network; registration, desired state, heartbeats, batch backfill, and status
summaries use the edge outbound connection.

### Outbox Operations and Recovery

The edge agent keeps its durable operational state under one root directory:

| Path | Contents |
| --- | --- |
| `outbox.sqlite3` | Pending event, recording index, snapshot index, compact vector, and status records with sequence numbers, idempotency keys, cumulative acknowledgement checkpoints, and delivery counters. |
| `local-state.sqlite3` | Last valid local configuration, local events, enqueue markers, and persisted status summaries. |
| `desired-state.sqlite3` | Applied desired-state version and reconciler state for restart convergence. |
| `recordings/` and `snapshots/` | Local media files and indexes that remain available while the center is offline. |

The following are `EdgeAgent` runtime parameters, not `FrigateConfig` YAML
fields, and use these defaults when the agent is embedded or launched:

| Setting | Default | Operational behavior |
| --- | --- | --- |
| `outbox_max_records` | `10000` | Maximum number of pending outbox records. |
| `outbox_max_bytes` | `null` | Optional byte capacity limit for pending payloads. |
| `outbox_overflow_policy` | `backpressure` | `backpressure` rejects or waits for capacity and increments `backpressure_total`; the edge enqueue path records the failure and keeps running. `drop_lowest_priority` evicts the lowest-priority pending record and increments `dropped_total`. |
| `batch_size` | `100` | Maximum records sent in one `ingest_batch`. |
| `ack_timeout` | `5.0` | Seconds to wait for a center acknowledgement before retrying unacknowledged records. |
| `reconnect_initial_delay` / `reconnect_max_delay` | `0.5` / `30.0` | Bounds for exponential reconnect backoff. |
| `heartbeat_interval` / `status_interval` | `15.0` / `5.0` | Seconds between heartbeats and status summaries while online. |

Each outbox record has a stable global item ID and idempotency key, and the
center deduplicates repeated deliveries. The agent sends pending records in
sequence order, waits for the center acknowledgement, and advances only the
acknowledged contiguous checkpoint. A lost acknowledgement causes a safe retry
instead of deleting data early or creating duplicate center records.

Inspect `status_summary()` to diagnose edge delivery:

- `connection_state` is `online` only after the edge-initiated connection is
  connected and registered; `connection` contains retry and last-error counters.
- `outbox` reports `pending_count`, `pending_bytes`, `latest_sequence`,
  `checkpoint_name`, `checkpoint_sequence`, `max_records`, `max_bytes`,
  `enqueued_total`, `acknowledged_total`, `dropped_total`,
  `backpressure_total`, and `failure_total`.
- `recovery` reports connection transitions, flush and batch counts, records
  acknowledged, status summaries sent, and the last delivery error.
- `desired_state`, `recordings`, `snapshots`, `local_events`, and `media` show
  local convergence, retention, and media service state during an outage.

When `pending_count` reaches capacity while offline, expect
`backpressure_total` or `dropped_total` to rise according to the configured
policy. Once connectivity returns, `flush_outbox()` drains batches until the
pending queue is empty and `acknowledged_total` catches up with new records.

## Camera Placement and Scale Operations

### Camera Placement Configuration

A Site is the static configuration and policy owner for cameras, edge nodes,
retention, and capacity budgets. A Node is a runtime execution target that
receives camera leases and desired state from the scheduler. Placement does not
move a camera between sites; it selects which node in the camera site runs the
camera.

Cameras with a site can declare optional placement constraints in YAML:

```yaml
cameras:
  front_door:
    site: site-a
    placement:
      required_node_id: edge-1
      required_capabilities:
        - gpu
  garage:
    site: site-a
    placement:
      preferred_node_id: edge-2
```

The `placement` fields are:

| Field | Meaning |
| --- | --- |
| `required_node_id` | Hard node affinity. Placement, migration, and automatic placement must use this node and never fall back to another node. |
| `preferred_node_id` | Soft node affinity. The scheduler tries this node first and may choose another eligible node in the same site, reporting `preferred_node_honored: false` when it does not. |
| `required_capabilities` | Capability labels required on the selected node. They are merged with capabilities passed to an admission or placement request. |

Placement requires a configured `site`. `required_node_id` and
`preferred_node_id` cannot point to the same node at the same time when both
are set, and each referenced edge node must exist and belong to the camera
site. Capability labels must be non-empty valid identifiers. Updating or
deleting an edge node that is referenced by a camera placement returns a
structured `409 reference_conflict` error that lists the referencing cameras.

### Affinity and Capacity Scheduling

The scheduler evaluates hard affinity before capacity and preference. If a
required node is missing, belongs to another site, is unhealthy, cordoned,
draining, lacks a required capability, or lacks hard capacity, the decision is
rejected with reason `required_node_unavailable` and does not fall back to
another node. `allow_degraded: true` can bypass only soft headroom and
degraded-pressure checks; it never bypasses health, cordon, drain, site,
capability, or hard capacity constraints. A preferred node is attempted first,
then the scheduler falls back to other eligible nodes in the same site and
reports whether the preference was honored.

For explicit admission calls, `node_id` filters the candidate set rather than
acting as hard affinity, preserving existing `capacity_exceeded` behavior.
Explicit placement assignment, by contrast, enforces its target without
fallback. `GET /scheduler/status` exposes each node capacity, usage, health,
cordon and drain state, eligibility, violations, and degraded reasons.

### Placement API and Desired State

Administrators can manage camera placement with these endpoints:

- `GET /api/placements` lists configured cameras with current placement,
  lease state, epoch, expiry, and placement constraints. It supports
  `camera_id`, `site_id`, `node_id`, `state`, `limit`, and `cursor`
  filters and returns `placements`, `count`, `total`, and `next_cursor`.
- `POST /api/placements` with `{\"camera_id\": \"front_door\", \"node_id\": \"edge-1\"}`
  assigns a camera, or accepts automatic selection when `node_id` is omitted.
  An explicit target may not violate hard affinity. Repeating an active
  assignment on the same node is idempotent with `created: false`; assigning
  an active camera to another node returns `409 placement_conflict`.
- `DELETE /api/placements/{camera_id}?expected_epoch=3` releases a lease after
  checking the expected epoch. A mismatch returns `409 lease_conflict` with
  `current_epoch`. Release cancels the active lease and removes the camera
  from node desired state but preserves lease and migration history. It does
  not trigger automatic reassignment.
- `POST /api/migrations` migrates an active camera and remains compatible with
  its existing response fields. It now resolves camera placement demand and
  synchronizes both source and target desired state.

Placement errors use structured responses with `success: false`,
`message`, and an `error` object containing `code`, `message`, and
diagnostic fields such as `reason`, `blocked_dimensions`, `current_epoch`,
`required_node_id`, and `preferred_node_id`. Error codes include
`validation_error`, `not_found`, `placement_conflict`,
`placement_unavailable`, `lease_conflict`, `placement_apply_failed`, and
`placement_unavailable_service`. Admin authentication and role checks return
structured 401 and 403 responses.

Node `cameras` and `camera_allocations` in desired state are generated only
from active, unexpired leases owned by that node. Unleased configured cameras
therefore do not appear in desired state. Assignment, migration, reassignment,
drain, and release keep source and target desired state, lease epoch, and
write fencing consistent. The control plane delivers updated desired state on
registration and pushes it on a later heartbeat when the node's applied version
is behind the current desired version. If desired-state application fails, the
coordinator compensates by restoring the previous lease, writer epoch, and
desired state so no partial placement declaration is left behind.
Expired-lease reassignment uses the same demand resolution and source cleanup
rules, and released leases are excluded from failure interruption tracking and
automatic reassignment.

### Placement and Operations UI

The Scale Management page is available from the System view. Administrators
see a Placement section; non-admin users do not see placement controls.

The Placement section lists configured cameras with site, current node, lease
state, epoch, expiry, and constraints. Filters narrow the list by site, node,
and state, and Clear resets the filters. Cameras without a site show a prompt
and cannot be assigned until a site is configured. A node summary lists node
capabilities and currently bound cameras.

Assign and Migrate dialogs support automatic or explicit node selection and
query `POST /api/scheduler/admission` before submission. The precheck shows
the accepted node, degraded status, whether a preferred node was honored, and
localized blocked reasons. A blocked target disables confirmation. Releasing a
lease requires confirmation that explains the lease is stopped, history is
preserved, and no automatic reassignment occurs. Dialogs disable submission
and cancellation while saving, preserve input and display localized errors on
failure, close without sending a request on cancel or Escape, and restore
focus to the opener. Successful actions refresh placements, nodes, sites,
migrations, and scheduler status.

Runtime node rows show capability summaries and provide an Edit capabilities
dialog for gpu, npu, feature labels, embedding models, stream capacity, CPU
cores, memory, disk, and network values. Updates refresh node status, scheduler
status, and placements. Node capability validation and 404, 409, and 503
errors are displayed in the dialog without discarding edits.

The Capacity section accepts site, node, camera, and time window filters
(`1 hour`, `6 hours`, or `24 hours`) and passes `site_id`, `node_id`,
`camera_id`, and `window_seconds` to `GET /capacity/summary`. It also loads
`GET /scheduler/status` with the selected site and shows node, site,
capabilities, health, cordon, drain, eligibility, capacity, usage, violations,
and degraded reasons.

The Migrations section filters history by camera, source node, target node,
outcome, and limit, and displays interruptions alongside migration history.
Administrators can open a Reassign expired cameras dialog, optionally choose a
target node, and review the reassigned count and unresolved interruptions after
success. Successful reassignment refreshes migrations, interruptions, nodes,
sites, and placements.

The Indexes section includes a read-only Effective retention policy viewer with
site and camera filters. It shows the inherited template, default retention
days, asset categories, and per-camera effective days, source, asset overrides,
and the media metadata difference and retention hint. Media index filtering
supports camera, node, kind (event clip, recording, or thumbnail), and
availability (available or unavailable), with localized loading, empty, 404,
and error states.

Placement and operation UI strings are maintained in both English and
zh-CN locales. All dialogs support keyboard navigation, Escape cancellation,
and focus restoration, and loading, empty, and error states are announced with
accessible labels.



### Setting a camera site from the Placement page

Administrators can assign or change a camera site directly from the Placement section. This is useful for cameras that are defined without a `site`, because placement assignment requires the camera to belong to a configured site.

The Placement page exposes a Site action for every camera row, including cameras with no site. Selecting a configured site and saving calls:

```http
PUT /api/cameras/{camera_id}/site
Content-Type: application/json

{"site": "site-a"}
```

Send `null` to clear the site. The write is validated against the full configuration, so it fails when clearing the site would invalidate placement constraints, when a referenced affinity node belongs to another site, or when the camera has an active unexpired lease. An active lease conflict returns `409 placement_conflict` with the current node and lease epoch. Successful updates persist the YAML configuration, return the updated configuration version and ETag, and refresh the Placement view so the camera can immediately be assigned or migrated.
