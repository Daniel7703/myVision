# Scale Architecture

## Deployment Modes

The same domain model, interfaces, reconciler, and API contracts support two
deployment modes.

```text
All-in-one mode
+-----------------------------------------------+
| Control Plane + Local Edge Runtime            |
| SQLite + local IPC + local media disk         |
+-----------------------------------------------+

Cluster mode
+-----------------------------------------------+
| Control Plane Replicas (API, WS, Scheduler)   |
| Metadata DB + event bus + media index         |
+-----------------------+-----------------------+
                        | edge-initiated connection
        +---------------+---------------+
        |                               |
  +-----v------+                  +-----v------+
  | Edge Node  |                  | Edge Node  |
  | Local DB   |                  | Local DB   |
  | Outbox     |                  | Outbox     |
  | Media      |                  | Media      |
  +------------+                  +------------+
```

The control plane does not assume inbound access to edge private networks.
Edge nodes initiate registration, heartbeats, desired-state updates, and
outbox delivery connections. `deployment.control_plane_url` accepts ws, wss,
http, or https, normalizing http and https to ws and wss, and the edge client
reconnects with bounded backoff without requiring inbound firewall rules.

## Interface Boundaries

The scale contracts live in `myVision/scale/`:

| Contract | Responsibility | Single-node adapter | Cluster adapter |
| --- | --- | --- | --- |
| `ConfigQuery` | Scoped configuration reads | In-memory reference | Pending control-plane resource adapter |
| `MetadataRepository` | Sites, nodes, cameras, events | SQLite or in-memory | Pending PostgreSQL adapter |
| `VectorStore` | Versioned filtered semantic search | `SqliteVectorStore` (`eventvector`) or in-memory | `ClusterVectorStore` over `HttpVectorTransport` remote vector service |
| `EventBus` | Local and clustered event delivery | In-process or queue adapter | Pending shared message bus |
| `MediaLocator` | Media index, availability, access grants | SQLite or in-memory media locator | Center media index and edge local media location query |
| `NodeScheduler` | Capacity-aware camera placement | Single-node scheduler | Capacity-aware multi-node scheduler |
| `PolicyResolver` | Global, site, and camera inheritance | Inheritance resolver | Same inheritance resolver |

The compatibility test matrix in `myVision/test/test_scale_compat_matrix.py`
runs shared scenarios against implemented adapters and explicitly marks pending
cluster adapter areas as not implemented in `myVision/scale/compat.py`. The
cluster vector adapter shares the same contract tests as the SQLite adapter
and wraps remote transport failures in explicit `VectorStoreError` errors
instead of returning empty results.

## Edge Autonomy Runtime

`EdgeAgent` in `myVision/scale/edge_agent.py` composes the local runtime for
capture, detection, recording, snapshots, events, media access, and reliable
delivery without requiring the control plane to be reachable. The agent owns a
persistent local state store, recording writer, snapshot store, local media
server, fixed worker runtime, desired-state reconciler, and SQLite outbox under
one root directory.

When the control plane is unavailable, frames still flow through detection,
local event storage, recording segment rotation, snapshot storage, and local
media authorization. Events, recording indexes, and snapshot indexes are
written to the persistent outbox with stable global IDs and idempotency keys.
Per-item enqueue markers prevent acknowledged records from being appended again
after a restart, while outbox backpressure, drops, and failures remain visible
in status summaries.

On connection recovery, the agent flushes pending outbox records in bounded
`ingest_batch` messages over its outbound edge channel. The center deduplicates
items by global ID and idempotency key and returns an `ingest_ack` for each
batch. The agent removes only the acknowledged contiguous prefix and retries
unacknowledged records, so a lost acknowledgement results in duplicate delivery
without duplicate center records. The agent sends `status_summary` reports on
recovery and periodically, including connection state, running cameras, runtime
resource usage, recordings, snapshots, local events, outbox metrics, and
recovery statistics. The edge agent keeps `outbox.sqlite3`,
`local-state.sqlite3`, `desired-state.sqlite3`, `recordings/`, and `snapshots/`
under its root directory so restart recovery preserves unacknowledged records
and local configuration. See the configuration guide for the NAT and firewall
deployment example and outbox operational metrics.

`EdgeAgentRuntime` wires the runtime dependencies from the parsed deployment
configuration. On startup it builds a node registration from configured
`edge_nodes` capabilities plus best-effort hardware, storage, ffmpeg, model, and
feature probes. The local media listener defaults to loopback on an ephemeral
port and can be bound with `FRIGATE_EDGE_MEDIA_HOST` and
`FRIGATE_EDGE_MEDIA_PORT`; `deployment.media_access.public_base_url` is passed to
the media server so outbox and status media URIs use the client-facing origin
when it differs from the bound listener.

When camera desired state enables `detect`, the edge capture manager launches an
ffmpeg MJPEG frame process per camera and feeds decoded frames through
`EdgeAgent.handle_capture_frame()`. The frame path stores snapshots and local
events while keeping `append_recording` false so recording media comes from the
recording process. When `record` is enabled, a second ffmpeg process writes MP4
segments into a staging directory; finalized segments are adopted into
`RecordingWriter` and the local segment index as sealed segments and enqueue
recording index records into the outbox. Camera removal stops capture streams
and drops cached semantic camera configuration. Capture status includes
per-camera frame counters, last frame timestamps, and a rolling frame rate.
Desired state received from a configured control plane rewrites loopback ffmpeg
input hosts to the control plane hostname before reconciliation, preserving
explicit non-loopback sources and local offline desired state.

If no detector is injected, `build_edge_detector_pool` wraps the configured
detector model and devices in `EdgeDetectorPool`, which decodes JPEG frames,
preprocesses tensors, and maps normalized boxes. Local semantic search triggers
and face matching use `EdgeSemanticRuntime` when configured; model files are
loaded lazily unless downloads are allowed by the caller, and optional detector,
semantic, or capture initialization failures degrade features without blocking
the control connection. Status summaries include capture, detector, and semantic
sections plus capture backpressure and error reasons.

## Embedding Worker Pool

`myVision/scale/embedding_pool.py` defines `EmbeddingWorkerPool` and separates
embedding inference from the single embedding maintainer loop. Interactive
search queries use a dedicated interactive lane with immediate batch flushing,
while event thumbnails, descriptions, triggers, and reindexing run on isolated
background workers. Background work supports homogeneous batching, per-lane
backpressure, per-task timeouts, queued cancellation, and optional rate limits.
When `capacity_budget.max_embedding_rate` is configured it limits background
embeddings without throttling interactive search queries, so slow background
embedding tasks do not block semantic search or other AI request handling.

## Semantic Search Switch and Index Lifecycle

`myVision/scale/config_policy.py` resolves the three-level semantic search
switch through `PolicyResolver`. A disabled global switch overrides every site
and camera override. With the global switch enabled, explicit camera values
override site values, unset values inherit from the nearest level, and the
resolved source reports `global`, `site`, or `camera`. Runtime helpers such as
`is_semantic_search_enabled` and `semantic_search_enabled_cameras` apply the
same effective scope to event search APIs, embedding requests, local semantic
triggers, object descriptions, and audio transcription, failing closed for
unknown cameras.

`myVision/scale/semantic_index.py` defines `SemanticSearchIndexStateMachine`,
`SemanticIndexStatus`, and `SemanticIndexState` with `disabled`,
`backfilling`, `ready`, and `degraded` states. Status snapshots expose coverage
start and end, backfill completed and total units, normalized progress, lag
seconds, degraded reasons, and queryability and incompleteness hints. Disabling
a scope preserves coverage and vector metadata; re-enabling starts an
incremental backfill. Backfilling and degraded scopes stay queryable and return
metadata and warnings so callers know results may be incomplete, while disabled
scopes reject queries.

Retained-history backfill is implemented by
`myVision/scale/vector_backfill.py` through `VectorBackfillEngine`,
`PeeweeEventSource`, `EmbeddingsBackfillEmbedder`, `BackfillCameraTarget`,
`BackfillShard`, `plan_backfill_shards`, `resolve_backfill_targets`,
`TokenBucketRateLimiter`, and the memory and `LocalStateStore` checkpoint
adapters. Targets follow effective semantic switch and retention policy
resolution. Shards are aligned time buckets clipped to the retention boundary
and ordered newest first. Each event generates available thumbnail and
description `VectorRecord` entries, writes them with idempotent
`VectorStore.upsert`, advances a persisted checkpoint cursor after each event,
and saves checkpoint progress after each shard. Restarting resumes from the
stored cursor and completed shard keys, skipping completed shards, while a
fresh rerun remains duplicate-free because store keys are idempotent. Missing
thumbnail or description source modalities are recorded as
`NonVectorizableRecord` with missing modalities and no repeated error logs.
Progress is emitted through `BackfillProgress` and can update
`SemanticSearchIndexStateMachine` coverage, backfill counts, ready state, or
degraded state on failure.

Model-versioned upgrades are managed by `myVision/scale/shadow_index.py`.
`ShadowIndexManager` tracks `ShadowIndexGeneration` records through
`ShadowGenerationState`, deriving deterministic generation identifiers with
`generation_id_for_model` from the full model identity. Active alias and
generation metadata persist through `ShadowIndexStateStore` implementations,
including `MemoryShadowIndexStateStore` and
`LocalStateShadowIndexStateStore`. New events are dual-written to active and
shadow generations, and `backfill_generation` fills historical events into the
shadow generation through `VectorBackfillEngine`. `validate_generation` checks
vector presence, event coverage, and optional quality thresholds before
`activate` atomically switches the active alias. Queries through
`search_with_metadata` pin one active model version for the whole request so
results never mix generations. `rollback` restores a validated retained
generation without rebuilding vectors, while `cleanup_expired` deletes retired
generation vectors only after their cleanup deadline.

`myVision/scale/vector_retention.py` implements time-partition retention cleanup
through `VectorRetentionManager`, `VectorRetentionTarget`,
`resolve_retention_targets`, `VectorCleanupResult`,
`PartitionPrunableVectorStore`, `time_partition_bounds`, and
`partition_cutoff`. `SqliteVectorStore` and `InMemoryVectorStore` expose
prunable partition operations (`list_time_partitions`, `delete_time_partitions`,
`delete_vectors`, and `delete_expired_before`). Retention targets resolve each
camera's effective retention policy regardless of semantic search enablement, so
expired vectors are still removed while semantic search is disabled. Cleanup
scans candidate UTC partitions oldest first, batch deletes fully expired
partitions, and applies per-camera cutoffs to partially expired partitions so
retained-period vectors remain intact. `cleanup_expired` supports sharded
incremental runs with `max_partitions`, while `cleanup_explicit` allows
administrator cleanup independent of retention or semantic search switch state.

Semantic query authorization and filter pushdown live in
`myVision/scale/vector_query.py`. `VectorAccessScope` fails closed when no
cameras are allowed, `apply_vector_access_scope` intersects ACL cameras and
sites with requested and query filters, and `AuthorizedVectorSearch` validates
returned matches against both the access scope and pushed filters, advancing
cursors when needed to prevent unauthorized leakage. `SqliteVectorStore` and
`InMemoryVectorStore` apply camera, site, label, time, and typed JSON attribute
predicates before candidate ranking with matching bool, number, null, string,
object, and array semantics. Legacy semantic search in
`myVision/embeddings/__init__.py` and `myVision/api/event.py` computes eligible
authorized event IDs from the event filters, expands KNN candidate windows
without fixed-top-100 starvation, and retains final event filtering as a
fail-closed boundary.

Semantic search pagination uses keyset cursors over explicit event id tie
breakers for relevance, score, speed, and date sorts. Both vector stores sort
by distance, event id, and modality and return an encoded next cursor, while
`events/search` exposes the cursor through the `X-Next-Cursor` header and keeps
the list response compatible. Candidate expansion is configured by
`semantic_search.candidate_limit` with a default of 500 and resolved through
`semantic_search_candidate_limit`, removing the fixed 100-result truncation for
both legacy KNN queries and vector store candidate windows.

Shared normalization and fusion live in
`myVision/scale/semantic_scoring.py`. `NormalizationStats` stores versioned
Welford statistics per `ModelVersion` and modality, and `FusionWeights` stores
the versioned visual and description weights from
`semantic_search.fusion_version`, `semantic_search.visual_weight`, and
`semantic_search.description_weight`. `SqliteSemanticScoringStore` persists
both in shared model-keyed tables so multiple control-plane replicas read the
same values through `SemanticSearchScoring`, while `InMemorySemanticScoringStore`
provides a process-local fallback. `SharedNormalizationStats` adapts the shared
store to the legacy statistics interface used by `EmbeddingsContext`, semantic
triggers, and chat tools. `fuse_modality_results` handles missing modalities
explicitly: a sole available modality keeps its score and distance unchanged
and the missing requested modalities are reported, while no available modality
returns no fused result. `events/search` returns `search_score`,
`search_sources`, `search_missing_modalities`, and `search_fusion_version` on
fused results, and chat fusion uses the configured weights rather than
hardcoded constants.

Query metadata is exposed by `SemanticIndexStatus`,
`SemanticIndexScopeRegistry`, and `aggregate_semantic_index_status` from
`myVision/scale/semantic_index.py`. `events/search` resolves the narrowest
registered camera, site, or global scope status and returns index state, active
model version, coverage range, backfill progress, data lag, incomplete warning,
and degraded reason through `X-Semantic-*` response headers plus
`X-Semantic-Index-Metadata`. The active model version comes from the configured
model identity or the shadow index manager when present. Vector store query
failures raise `VectorStoreError` and the search API returns HTTP 503 with
`error: vector_store_unavailable` rather than a successful empty list.
The documented `/events/search` request example in the scale configuration guide
uses the same query parameters and fields covered by the semantic search API
regression tests: permission-scoped cameras, comma-separated
`description,thumbnail` modalities, configured limit and relevance sorting,
cursor pagination through `X-Next-Cursor`, fused score fields, and semantic
index metadata headers.

Edge vector delivery is implemented by `myVision/scale/edge_vectors.py`.
`EdgeVectorGenerator` generates thumbnail and description vectors for available
event source data, recording missing modalities without failing event
processing. `vector_record_to_payload` and `vector_record_from_payload` define
the compact JSON record format carried by `EdgeVectorPublisher` through the
persistent outbox using deterministic token-safe item IDs and idempotency keys.
On the center, `VectorIngestApplier` parses vector payloads and upserts them into
the configured vector store, while `IdempotentBatchIngestor` invokes appliers
only for newly applied items so retries remain duplicate-free. In single-node
mode, `SingleNodeVectorIndexer` generates and writes records directly into the
local vector store through the full embedding path and persists
non-vectorizable event reports.

Non-event vector domains live in `myVision/scale/vector_domains.py` with
explicit namespaces isolated from the event vector table. Trigger vectors use
`TriggerVectorConfig` and `TriggerVectorConfigPublisher` for versioned
configuration generation, `EdgeTriggerConfigCache` for persisted edge caching
with stale and conflict rejection, and `EdgeTriggerEvaluator` for local offline
evaluation against thumbnail or description candidates. Face identity vectors
use `FaceIdentityDirectory`, a local manifest directory validated against the
model dimensions and model identity that never writes to the global event
vector store. Agent memory uses `NamespacedAgentMemoryStore`, an independent
SQLite namespace with per-namespace model metadata and dimension validation that
filters every operation by namespace, user, and conversation scope.

## Media Access Adapters

`myVision/scale/media_access.py` provides two adapters that implement the
`MediaAccessAdapter` contract and are selected from
`deployment.media_access.mode`:

- `SignedMediaAccessAdapter` (`direct-signed`) produces short-lived HMAC-SHA256
  signed edge URLs bound to the subject, path, expiry, and direct scope. The
  edge `LocalMediaServer` verifies the grant before applying its local access
  policy when `signing_key` is configured.
- `TunnelGatewayAccessAdapter` (`tunnel-gateway`) produces signed URLs on a
  `ControlledMediaGateway`. The gateway validates the node, media identifier,
  subject, expiry, and gateway scope, then fetches bytes through the fetcher
  registered by the edge node's outbound tunnel. No inbound connection to the
  edge private network is required, and the center stores indexes and grants
  rather than media bytes.

`build_media_access_adapter` selects the adapter from configuration. Direct
signed mode without a signing key returns `None`, keeping the legacy locator
placeholder URL behavior for existing deployments. Tunnel gateway mode requires
`gateway_url` and a shared secret, and the locator uses the selected adapter as
its `url_builder`.

## Compatibility Defaults

Existing configuration files continue to parse without new fields:

- `deployment.mode` defaults to `all-in-one`;
- `deployment.media_access.mode` defaults to `direct-signed` with a
  `grant_ttl_seconds` of `300`;
- `semantic_search.enabled` defaults to `false` and remains the global switch;
- `retention_policy.template` defaults to `90d`;
- `capacity_budget.reserved_ratio` defaults to `0.3`;
- `sites` and `edge_nodes` default to empty maps;
- camera `site`, `retention_policy`, and `capacity_budget` default to unset.

`camera_groups` remains a display-only field. Scheduling, permissions,
retention, and semantic search scope use `site` and camera ownership.

## Migration Constraints

1. Keep the single-node mode working without external databases or message
   systems.
2. Define sites and node capabilities before assigning cameras in cluster mode.
3. Use versioned desired state and leases when moving camera ownership between
   edge nodes.
4. Keep media on edge storage or object storage; the control plane stores only
   indexes and access grants.
5. Do not destroy active vector indexes during a model change. Build a shadow
   generation, validate it, and switch the active alias atomically.

Configuration examples are documented in
[Scale Deployment Configuration](../configuration/scale.md).

## Persistence Data Model

The topology and capacity records are ordinary Peewee models in
`myVision/models.py`, created by the idempotent migration
`migrations/047_create_scale_topology.py`. Both deployment modes use the same
tables: single-node runs them in local SQLite, while cluster mode can map the
same models to PostgreSQL through the metadata repository boundary.

| Model / table | Primary key and fields | Purpose |
| --- | --- | --- |
| `Site` / `site` | `site_id` (PK), `name`, `semantic_search_enabled`, `retention_days`, `created_at`, `updated_at` | First-class site grouping and site-level policy overrides. |
| `EdgeNode` / `edgenode` | `node_id` (PK), `site_id` (indexed), `version`, `capabilities`, `healthy`, `cordoned`, `draining`, `registered_at`, `last_heartbeat_at`, `updated_at` | Registered edge node, advertised capabilities, health, and scheduling state. |
| `CameraPlacement` / `cameraplacement` | `camera_id` (PK), `site_id` (indexed), `node_id` (nullable, indexed), `epoch`, `lease_expires_at`, `created_at`, `updated_at` | Camera site ownership and current edge-node assignment with fencing epoch. |
| `NodeLease` / `nodelease` | `node_id` (PK), `lease_token`, `epoch`, `expires_at` (indexed), `last_heartbeat_at`, `released`, `updated_at` | Control-plane ownership lease and fencing token for an edge node. |
| `CapacityBudget` / `capacitybudget` | `scope_type` + `scope_id` (composite PK), `max_cameras`, `max_event_rate`, `max_embedding_rate`, `max_storage_bytes`, `max_accelerator_slots`, `reserved_ratio`, `updated_at` | Persisted capacity limits for global, site, node, or camera scopes. |

`camera_groups` is deliberately absent from every topology table. It remains a
display-only configuration field and is not part of placement, leases, access
control, retention, or semantic search scope. Existing camera records and
events are untouched when the migration adds these tables, so an upgraded
single-node database keeps existing cameras and event history usable.

Vector records are stored by the `EventVector` / `eventvector` model and created
by the idempotent migration `migrations/048_create_scale_vectors.py`. Each row
stores `event_id`, `site_id`, `camera_id`, `modality`, `model_id`,
`model_version`, `dimensions`, `preprocessing_version`, `embedding`,
`event_time`, `label`, `attributes`, and `time_partition`. The composite primary
key includes event, modality, and model identity so different model versions,
modalities, dimensions, and preprocessing versions never overwrite or compare
against each other. `time_partition` uses the UTC event day (`YYYY-MM-DD`) by
default and has indexes on time partition, scope plus event time, and model
identity for partition cleanup and filtered candidate queries. Vectors are
derived data and can be rebuilt from event source data.



Retention policy resolution is implemented in `myVision/config/scale.py` and
`myVision/scale/config_policy.py`. `RetentionPolicyConfig.asset_overrides`
supports `recordings`, `event_clips`, `event_metadata`, `thumbnails`, and
`semantic_vectors` categories; `ConfigPolicyResolver.retention_assets` resolves
effective values and sources across camera, site, and global scopes, and
`retention_media_metadata_hint` reports differences between media and metadata
retention. The admin `GET /retention/policies` endpoint exposes these values.
`SqliteMediaLocator.describe_location` marks expired indexed media, and
`GET /media/index` returns per-item `expired`, `query_status`, and `query_hint`
fields plus `expired_count` and `retention_hint`.


Capacity admission uses `CapacityAwareScheduler` and `build_node_candidates`.
`NodeRegistry` persists heartbeat runtime status containing degraded reasons,
backpressure state, and drop counters, and derives `storage_pressure` when
reported free disk falls below the required storage headroom. Scheduler
candidates inherit degraded reasons, so strict admission rejects degraded nodes
and `allow_degraded` accepts them with an explicit degraded decision.
`EmbeddingWorkerPool.capacity_status` exposes embedding backlog and
`backpressure_rejections`; `EdgeAgent` reports event outbox and frame pool
backpressure with observable drop counters in its status summary. The
`POST /scheduler/admission` endpoint exposes this check through the control
plane API.


`myVision/scale/capacity_metrics.py` collects scoped node, site, and camera
metrics using grouped aggregate queries for events, recording storage, and
vector rows instead of per-camera queries. `NodeRegistry` runtime reports supply
GPU/NPU utilization, embedding queue latency, and capacity state while
`build_node_candidates` and the scheduler violation helpers provide capacity
headroom. `EmbeddingWorkerPool` tracks average and maximum end-to-end and queue
latency in `EmbeddingPoolStats` and `capacity_status`. The admin
`GET /capacity/metrics` endpoint applies `site_id`, `node_id`, `camera_id`, and
`window_seconds` scope filters consistently across nodes, sites, cameras, and
summary totals.


`myVision/scale/metrics_cache.py` provides `MetricsAggregationCache`, a
thread-safe TTL cache used by `/metrics`, `/stats`, and `/capacity/metrics` so
repeated scrapes within the cache window do not rerun event aggregation queries
or rebuild scoped stats responses. Cache lookups record hits, misses,
refreshes, and evictions exposed by `GET /metrics/cache`. `bound_event_counts`
caps Prometheus event series and per-camera labels by folding overflow counts
into `other`, and `scope_global_stats` trims the cameras map to the selected
site, node, or camera before returning global statistics.


`CapacityAlertThresholdsConfig` is resolved by
`ConfigPolicyResolver.capacity_alert_thresholds_for_site`, merging global
thresholds with site overrides. `myVision/scale/capacity_metrics.py` evaluates
configured thresholds for node, site, and camera payloads, attaches `alerts`,
`alert_count`, and `has_alerts` to each scope, and exposes deterministic
top-level alerts with affected node and site identifiers. The admin
`GET /capacity/summary` and `GET /capacity/alerts` endpoints reuse the cached
`collect_capacity_metrics` result with the same `site_id`, `node_id`,
`camera_id`, and `window_seconds` scope filters.


## Stateless Control-Plane Replicas

Control-plane API replicas are stateless and share state through the SQLite
database at `database.path` (the local fallback for single-node deployments).
`ConfigState` persists the current configuration version, snapshot, and
history in `scale_config_state` and `scale_config_history`; each replica syncs
from the shared row before serving reads, and `swap_runtime_config` writes a
new shared version that other replicas observe on their next request.
`CameraLeaseManager`, `NodeRegistry`, `DesiredStateManager`,
`IdempotentBatchIngestor`, and `SqliteMediaLocator` use the same database path
when it is persistent. `CONTROL_PLANE_REPLICA_ID` optionally names a replica;
otherwise `create_fastapi_app` generates a unique replica identifier.

Background work uses `BackgroundTaskCoordinator` in
`myVision/scale/background_tasks.py`. Each task row stores the owner, fencing
epoch, state, lease expiry, and checkpoint payload/sequence in
`scale_background_tasks`. `BackgroundTaskRunner` acquires the lease before
running a handler, resumes from the persisted checkpoint, and releases the
lease when the handler finishes. `BackgroundTaskService` runs the registered
tasks during the FastAPI lifespan; the default `camera_lease_expiry` task
expires stale camera leases. Replicas that do not hold an active lease skip
the task, and when an owner exits or its lease expires another replica takes
over from the last checkpoint without repeating completed work. Stale owners
are rejected through the fencing epoch when they try to save checkpoints.

Outbound WebSocket broadcasts can use the shared `SqliteEventBus` in
`myVision/scale/bus.py`. `WebSocketClient` publishes to the bus when one is
configured and subscribes to broadcast topics, so a gateway replica can relay
messages published by another replica; topic pattern matching and camera
scope authorization remain fail-closed. In single-node mode the event bus and
all coordinators use local SQLite files without requiring an external database
or message broker.


## Scoped WebSocket Subscriptions

`myVision/scale/ws_subscriptions.py` provides
`WebSocketSubscriptionManager` for scoped WebSocket subscriptions on top of
`SqliteEventBus`. Clients send `{"type": "subscribe", "subscription_id":
"sub-1", "scope": {"cameras": ["front_door"], "sites": ["site-a"],
"topics": ["events/*"]}}` or `{"type": "unsubscribe",
"subscription_id": "sub-1"}`. Within a scope, values in the same dimension are
OR-ed and dimensions are AND-ed. Every subscribe starts with a versioned
`snapshot` message containing the subscription scope, `version`, `cursor`, and
scoped camera and site data, followed by incremental `delta` messages with
`topic`, `payload`, `sequence`, `cursor`, `camera_id`, `site_id`, and
`replayed` fields.

Reconnecting with a `cursor` replays persisted `SqliteEventBus` messages after
that sequence up to the snapshot cursor, marking each replay with
`replayed: true` and advancing `last_sent_sequence` so live deltas are not
delivered twice. When the bus history no longer covers the cursor, the snapshot
sets `replay_gap: true`. Scopes are authorized against configured cameras,
sites, and user roles; unknown scopes return `invalid_scope`, inaccessible
scopes return `forbidden`, and unauthorized cameras are filtered from snapshots
and deltas. Legacy `{topic, payload}` WebSocket messages continue to work, and
`WebSocketClient` forwards both legacy broadcasts and managed subscriptions
over an optional injected `EventBus`.

### Subscription Protocol Messages

A subscribe request contains `type`, `subscription_id`, and a `scope` object
with optional `cameras`, `sites`, and `topics` arrays. At least one scope
dimension must contain a value, and `cameras` and `sites` names must exist in
the configuration. The optional `cursor` field is a non-negative integer from
the previous `snapshot` or `delta` frame:

```json
{
  "type": "subscribe",
  "subscription_id": "sub-1",
  "scope": {
    "cameras": ["front_door"]
  }
}
```

The server replies with a versioned snapshot before any deltas. The `version`
comes from the configured version provider or the snapshot cursor when no
provider is present. The `data` object contains only cameras and sites allowed
for the subscription and authenticated user:

```json
{
  "type": "snapshot",
  "subscription_id": "sub-1",
  "version": 4,
  "cursor": 0,
  "scope": {
    "cameras": ["front_door"],
    "sites": [],
    "topics": []
  },
  "data": {
    "cameras": {
      "front_door": {
        "site": "site-a"
      }
    },
    "sites": ["site-a"]
  },
  "replay_gap": false
}
```

Live updates are sent as delta frames. The `payload` is the unwrapped event
payload, `sequence` and `cursor` are the shared event bus sequence, and
`replayed` is `false` for live delivery:

```json
{
  "type": "delta",
  "subscription_id": "sub-1",
  "topic": "front_door/motion/state",
  "payload": "on",
  "sequence": 1,
  "cursor": 1,
  "camera_id": "front_door",
  "site_id": "site-a",
  "replayed": false
}
```

Site and topic scopes combine dimensions with AND and values within one
dimension with OR. The example below matches both `events` messages whose
payload references `back_yard` and `back_yard/*` messages:

```json
{
  "type": "subscribe",
  "subscription_id": "site-sub",
  "scope": {
    "sites": ["site-b"],
    "topics": ["events", "back_yard/*"]
  }
}
```

Its snapshot filters data to the `site-b` camera and returns the normalized
scope with empty arrays preserved:

```json
{
  "type": "snapshot",
  "subscription_id": "site-sub",
  "version": 0,
  "cursor": 0,
  "scope": {
    "cameras": [],
    "sites": ["site-b"],
    "topics": ["events", "back_yard/*"]
  },
  "data": {
    "cameras": {
      "back_yard": {
        "site": "site-b"
      }
    },
    "sites": ["site-b"]
  },
  "replay_gap": false
}
```

A matching update for that subscription carries the resolved `site_id`:

```json
{
  "type": "delta",
  "subscription_id": "site-sub",
  "topic": "back_yard/motion/state",
  "payload": "on",
  "sequence": 1,
  "cursor": 1,
  "camera_id": "back_yard",
  "site_id": "site-b",
  "replayed": false
}
```

To resume after disconnect, resend `subscribe` with the last observed cursor:

```json
{
  "type": "subscribe",
  "subscription_id": "sub-2",
  "scope": {
    "cameras": ["front_door"]
  },
  "cursor": 1
}
```

The snapshot reports the latest cursor and the server replays matching
persisted messages after the requested cursor up to that snapshot cursor. The
replayed delta has `replayed: true` and `last_sent_sequence` advances to the
snapshot cursor so the same message is not sent twice:

```json
{
  "type": "snapshot",
  "subscription_id": "sub-2",
  "version": 4,
  "cursor": 4,
  "scope": {
    "cameras": ["front_door"],
    "sites": [],
    "topics": []
  },
  "data": {
    "cameras": {
      "front_door": {
        "site": "site-a"
      }
    },
    "sites": ["site-a"]
  },
  "replay_gap": false
}
```

```json
{
  "type": "delta",
  "subscription_id": "sub-2",
  "topic": "front_door/motion/state",
  "payload": "missed-1",
  "sequence": 2,
  "cursor": 2,
  "camera_id": "front_door",
  "site_id": "site-a",
  "replayed": true
}
```

The second missed matching message is replayed next, while the unrelated
`back_yard` message sequence is skipped:

```json
{
  "type": "delta",
  "subscription_id": "sub-2",
  "topic": "front_door/motion/state",
  "payload": "missed-2",
  "sequence": 4,
  "cursor": 4,
  "camera_id": "front_door",
  "site_id": "site-a",
  "replayed": true
}
```

After replay, the next live delta continues from the snapshot cursor:

```json
{
  "type": "delta",
  "subscription_id": "sub-2",
  "topic": "front_door/motion/state",
  "payload": "live",
  "sequence": 5,
  "cursor": 5,
  "camera_id": "front_door",
  "site_id": "site-a",
  "replayed": false
}
```

Clients stop delivery with an unsubscribe frame:

```json
{
  "type": "unsubscribe",
  "subscription_id": "sub-1"
}
```

The server acknowledges removal with the current cursor and then sends no
further deltas for that subscription:

```json
{
  "type": "unsubscribed",
  "subscription_id": "sub-1",
  "cursor": 1
}
```

Protocol failures use a single error envelope with `type`, `subscription_id`,
`code`, and `message`. Empty or malformed scopes return `invalid_scope`:

```json
{
  "type": "error",
  "subscription_id": "bad",
  "code": "invalid_scope",
  "message": "scope must include cameras, sites, or topics"
}
```

Inaccessible cameras or sites return `forbidden` without creating a
subscription:

```json
{
  "type": "error",
  "subscription_id": "sub-denied",
  "code": "forbidden",
  "message": "not authorized for cameras: back_yard"
}
```

Unsubscribing an unknown or already removed subscription returns
`unknown_subscription`:

```json
{
  "type": "error",
  "subscription_id": "missing",
  "code": "unknown_subscription",
  "message": "subscription does not exist"
}
```

Legacy clients continue to send topic payload frames on an unmanaged
connection:

```json
{
  "topic": "stats",
  "payload": {
    "cameras": {}
  }
}
```

A connection that sends a subscription frame becomes managed, and the server
stops legacy wildcard broadcasts to that connection so subscription scope and
authorization remain fail-closed. Client integrations that need both legacy
topics and scoped subscriptions therefore use separate WebSocket connections.
The examples above match the frames asserted by
`myVision/test/test_scale_ws_subscriptions.py`, including camera scope,
site and topic filtering, cursor replay with sequences `[2, 4, 5]`, unsubscribe
acknowledgement, invalid scope, forbidden scope, and unknown subscription
errors.


## Config Versioning, ETag Reads, and Change Notifications

Configuration is exposed as a versioned resource backed by `ConfigState`.
`GET /config` returns the current scoped configuration with an `ETag` header
and `X-Config-Version`, honors `If-None-Match` with a `304 Not Modified`
response when the version is unchanged, and accepts `site` and `camera` scope
filters that trim unrelated sites, edge nodes, and cameras. `GET
/config/version` returns only `version` and `etag`, and `GET /config/changes`
accepts `since`, `site`, and `camera` parameters to return the incremental
`changes`, `full_reload`, and scoped `etag` without reserializing the full
configuration.

When configuration changes, `update_config_state` writes the new version
through `ConfigState.update` and calls `publish_config_change_notification`.
Notifications are published on the `config_changes` topic through the shared
`SqliteEventBus` and contain `version`, `etag`, `full_reload`, `changes`, and
the affected `camera_id` or `site_id`. Camera-scoped notifications are sent to
subscribers of the affected camera, site-scoped notifications cover site and
edge-node changes, and changes that cannot be scoped produce a global
notification matched by every authenticated subscription. `config_changes`
requires a valid authenticated role through `_subscription_topic_allowed` and
is excluded from legacy wildcard broadcasts so unsubscribed clients never
receive configuration deltas.


## List Pagination, Field Trimming, and Query Amplification

The shared helpers in `myVision/scale/list_pagination.py` implement opaque
cursor encoding, cursor validation, field allow-list parsing, and field
projection for list APIs. `GET /events`, `GET /events/summary`,
`GET /review`, `GET /recordings`, `GET /cameras`, `GET /nodes`, and
`GET /stats/history` accept `limit`, `cursor`, and `fields`, and reject invalid
cursors or unsupported fields with HTTP 400 responses that use the
`{"success": false, "message": ...}` error shape. Event, review, recording, and
node lists return the next cursor in the `X-Next-Cursor` response header, while
`/events/summary`, `/cameras`, `/nodes`, and `/stats/history` also expose the
cursor through response metadata. Event and review cursors include explicit
record id tie breakers so keyset paging does not repeat or skip rows.

List responses trim detail fields by default. Events omit `data`, `box`, and
`thumbnail`, recordings omit `segment_size` and `motion_heatmap`, reviews omit
`data`, nodes return only lightweight status fields, cameras return only
`camera`, `site`, `node_id`, and `enabled`, and stats history defaults to
`service.last_updated`, `cameras.camera_fps`, and `detectors.detection_fps`.
Clients request additional details explicitly with `fields`; `/cameras` also
filters by `site`, `node`, and the authenticated user's allowed cameras.

`GET /recordings/summary` and `GET /recordings/unavailable` resolve camera
ranges with single aggregate and membership queries instead of iterating over
each camera. The query count tests in
`myVision/test/http_api/test_http_scale_list_pagination.py` verify that the
number of executed SELECT statements stays constant when the allowed camera
count grows from 2 to 20, confirming that request cost does not scale linearly
with camera count.


## Frontend State Management

The web client keeps existing topic-based WebSocket state while adding a
separate scoped subscription connection and paginated management views. The
shared legacy store in `web/src/api/ws.ts` keeps topic payloads in `wsState`,
notifies topic listeners, and routes incoming frames through
`processWsMessage`. Legacy `{topic, payload}` frames pass through
`dispatchLegacyMessage`: `camera_activity` payloads expand into per-camera
`camera_activity/<camera>` and `<camera>/*/state` topics, and other topics use
`applyTopicUpdate` with equality deduplication. Existing hooks such as `useWs`,
`useInitialCameraState`, and the statistics and review hooks continue to read
from this store.

`web/src/api/WsProvider.tsx` opens two WebSockets to the same `/ws` endpoint.
The legacy connection remains unmanaged and sends `onConnect` plus buffered
legacy topic sends. The dedicated subscription connection is required because
the backend stops legacy broadcasts for connections that become managed. The
provider exposes `WsSubscriptionContext` with `subscribe` and `unsubscribe`
methods, tracks active requests by `subscription_id`, and resends every active
`subscribe` frame after reconnect using `getSubscriptionCursor(id)` or the
request cursor. Cleanup closes both sockets, clears active subscriptions, and
calls `resetWsStore`.

The frontend protocol helpers live in
`web/src/utils/wsSubscriptionProtocol.ts`. `isSubscriptionFrame` recognizes
`snapshot`, `delta`, `error`, and `unsubscribed` frames,
`nextSubscriptionCursor` accepts only finite non-negative integer cursors, and
`buildCameraStatusSubscription` sorts and deduplicates cameras and scopes them
to `CAMERA_STATUS_TOPICS` (`camera_activity`, `camera_activity/*`, and
`*/+/state`). Requesting status for `back_yard` and `front_door` produces:

```json
{
  "type": "subscribe",
  "subscription_id": "camera-status:back_yard,front_door",
  "scope": {
    "cameras": ["back_yard", "front_door"],
    "topics": [
      "camera_activity",
      "camera_activity/*",
      "*/+/state"
    ]
  }
}
```

`processWsMessage` stores the latest cursor per subscription in
`subscriptionCursors`, which `resetWsStore` clears. Snapshot, error, and
unsubscribed frames only update cursor tracking; delta frames update the cursor
and dispatch `topic` and `payload` through `dispatchLegacyMessage` so existing
components receive scoped updates through the same topic store. The
`useCameraStatusSubscription(cameras)` hook creates a sorted unique
camera-status subscription in an effect and unsubscribes on cleanup, so
mounted camera views subscribe only to their current camera set.

Camera rendering pagination is implemented by `web/src/utils/cameraPagination.ts`
with `DEFAULT_CAMERA_PAGE_SIZE = 12`, `clampCameraPage`, and
`paginateCameras`. `paginateCameras` returns the current page `items`, clamped
`page`, `pageCount`, `total`, `startIndex`, `endIndex`, `hasPrevious`, and
`hasNext`. `web/src/views/live/LiveDashboardView.tsx` uses this helper for the
default grid and list layout, renders only the current page of camera cards,
and shows pagination controls with `data-testid="camera-pagination"`. Group
layout keeps all cameras for drag layout, and the existing `IntersectionObserver`
`windowVisible` check remains the lazy preview boundary so offscreen players do
not start streams or load previews. The view subscribes with
`useCameraStatusSubscription` for the current page in default layout or all
group cameras in group layout. Pagination labels use the `views/live`
`pagination` translation keys.

Scale management UI lives in
`web/src/views/system/ScaleManagementMetrics.tsx` and is mounted as the
`scale` tab from `web/src/pages/System.tsx`. It uses SWR with pair keys such as
`["nodes", { site }]` and `["capacity/summary", params]` to load Sites
(`GET /sites`), Nodes (`GET /nodes`), Capacity (`GET /capacity/summary`),
Migrations (`GET /migrations` and `GET /migrations/interruptions`), and Indexes
(`GET /media/index` and `GET /semantic/index/status`). All visible labels and
state text use `useTranslation(["views/system"])` with keys under
`scale.sections`, `scale.filters`, `scale.nodes`, `scale.capacity`,
`scale.migrations`, `scale.indexes`, and `scale.values`, plus
`documentTitle.scale`. The English locale source of truth is
`web/public/locales/en/views/system.json` and
`web/public/locales/en/views/live.json`, kept in sync with
`npm run i18n:extract` and verified with `npm run i18n:extract:ci`.

Frontend unit tests for the pure state and pagination helpers live in
`web/e2e/unit/ws-subscription-protocol.test.ts` and
`web/e2e/unit/camera-pagination.test.ts` and run with
`node --experimental-strip-types --test`. They verify subscription scope
normalization, frame recognition, cursor validation, page boundaries, clamping,
and empty camera lists.

## Deployment Entrypoints

`myVision/scale/entrypoints.py` owns the runtime adapters for the three
deployment modes. `resolve_deployment_mode` applies the explicit CLI mode,
`FRIGATE_DEPLOYMENT_MODE`, `deployment.mode`, and the `all-in-one` fallback in
that order. `run_all_in_one` delegates to the existing
`FrigateApp(config, manager, stop_event).start()` lifecycle without adding
external infrastructure.

`ControlPlaneRuntime` migrates and binds local SQLite, installs the bootstrap
admin row using the single-node auth rules, wires the FastAPI application with
in-process stats and publisher facades, and registers the `/edge/connect`
WebSocket route. The route speaks the same edge protocol as
`EdgeControlPlaneClient`: `register` registers the node and returns `registered`
plus the node's `desired_state` when configured, `heartbeat` updates node
liveness and returns `heartbeat_ack`, `ping` returns `pong`, `ingest_batch` and
`status_summary` return the receiver acknowledgements, and
`desired_state_report` updates convergence status. Desired state is filtered to
the node's active camera leases. After `heartbeat_ack`, the control plane sends
`desired_state` when the reported applied version is behind the current desired
version. The control-plane stats emitter reads fresh edge status summaries for
actively leased cameras and reports their capture frame rate and stream state,
so `/api/stats` keeps unassigned or stale edge cameras offline. Invalid frames
return JSON error frames without closing the connection.

`EdgeAgentRuntime` resolves node, site, local edge storage, and the optional
control-plane URL from CLI arguments, environment variables, or configuration.
It starts the local `EdgeAgent`, applies a desired state built from the local
configuration when offline, records frames locally through the normal edge
media, event, and outbox pipeline, and connects outbound only when a control
plane URL is configured. `myVision/__main__.py` dispatches the CLI flags to
these runtimes, and `deploy/scale/` contains the matching Compose files,
validated example configurations, and deployment README.

Deployment mode inspection and updates are exposed by
`myVision/api/scale_config_write.py` through `deployment_mode_payload` and
`save_deployment_mode`. The payload reports configured, running, and effective
modes, the active override source (`cli` or `environment`) and override mode,
available switchable modes, edge channel readiness, and `restart_required`.
Saving validates that the payload changes only `mode` to `all-in-one` or
`control-plane`, updates the YAML document atomically with configuration-state
versioning and ETag support, swaps the runtime configuration in place, and
returns `restart_required: true` while the saved mode differs from the running
mode. Administrative routes are `GET /deployment/mode` and
`PUT /deployment/mode`.

`myVision/scale/edge_deployment.py` owns control-plane managed edge node
deployment. `build_edge_deployment` generates a validated edge-agent
`config.yml` and `docker-compose.yml` from an `EdgeNodeConfig` and its optional
`deployment` settings, normalizes or derives the `/edge/connect` WebSocket URL,
derives the direct media base URL, and renders the node/site payload without
the deployment target block. `EdgeDeploymentManager` tracks in-memory per-node
state (`not_deployed`, `deploying`, `deployed`, `failed`) under a lock and runs
OpenSSH `ssh` and `scp` commands using key-based authentication or a configured
SSH password supplied through a temporary askpass helper. It creates remote
directories, packages the current `myVision` runtime code, database migrations,
and built web assets into a restricted temporary overlay archive, uploads the
archive, and runs a remote Docker build from the configured base image with a
4-hour timeout, pulling the base image when missing and cleaning up the
temporary build directory and archive afterward. It then uploads the generated
`config.yml` and `docker-compose.yml` through temporary local files with
restricted permissions, sets the remote configuration permissions, and runs
`docker compose up -d --remove-orphans` with a 4-hour image-pull timeout. The
generated Compose file overrides the container health check to probe the edge
media server's `/healthz` endpoint on the configured media port.
`start_deploy` runs the remote work in a background daemon thread and returns
the initial `deploying` status while `deploy` keeps the synchronous wrapper.
When the request URL uses a loopback host, derived control-plane URLs use the
local address that reaches the edge node. Failures retain structured error
details and update the failed status. Administrative routes are
`GET /edge-deployments`, `GET /edge-deployments/{node_id}`, and
`POST /edge-nodes/{node_id}/deploy`; deployment requires the control-plane
runtime to be active with the edge channel enabled. When direct-signed media
access has no `signing_key`, `ensure_deployment_signing_key` writes a newly
generated key to `config.yml` atomically and refreshes the media locator
before deployment. The Scale web UI exposes
the deployment mode switch and direct deployment controls to administrators.



## Single-Node Migration Architecture

`myVision/scale/migration.py` owns the migration boundary from all-in-one to
control-plane plus edge-agent. `migrate_single_node_to_cluster` validates the
source deployment mode, normalizes cameras and sites into the target site, and
merges the normalized camera, site, and edge node records into the control-plane
YAML before writing either configuration. The source host is configured as
`deployment.mode: edge-agent` with `deployment.node_id`,
`deployment.control_plane_url`, and the shared media signing key, and the
control plane is configured as `deployment.mode: control-plane` without an edge
node identity.

Before changing files, the tool writes config and SQLite backups plus a
`manifest.json` under the migration directory. Target SQLite migrations run
first, then source tables are copied by common column name with
`INSERT OR IGNORE`, skipping `sqlite_*`, `migratehistory`, and `scale_*` tables
so target runtime state is not replaced by stale source state. A failure
restores the backups and records a failed-rolled-back manifest. Manifests are
rolled back by `rollback_single_node_migration`, which restores the source and
pre-existing target paths, removes newly created target paths, and is
idempotent for repeated rollback requests. The CLI wrapper is executed with
`python3 -m myVision.scale.migration migrate|rollback` and prints JSON results
used by the deployed runbook.
