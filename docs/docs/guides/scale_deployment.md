---
id: scale_deployment
title: Scale Deployment Guide
---

This guide walks through deploying and operating Frigate at scale with the
`all-in-one`, `control-plane`, and `edge-agent` modes. For the complete field
reference, defaults, inheritance rules, and API examples, see
[Scale Deployment Configuration](../configuration/scale.md). For feature
switches, rollback, backup recovery, and legacy data procedures, see the
[Scale Operations Runbook](../development/scale-operations-runbook.md).

## Deployment Modes

| Mode | Role | Storage and media | Deployment asset |
| --- | --- | --- | --- |
| `all-in-one` | Control plane and local edge runtime on one host. This is the default for existing single-node configurations. | Local SQLite and local media. No external database, message broker, or metadata service is required. | `deploy/scale/all-in-one` |
| `control-plane` | Serves the API, manages sites, edge nodes, desired state, scheduling, metadata, and semantic search coordination. | Local SQLite metadata and media index. Edge agents connect outbound to `/edge/connect`. | `deploy/scale/control-plane` |
| `edge-agent` | Captures, detects, tracks, records, queues embeddings, and buffers events locally on the site network. | Local state, recordings, media, and durable outbox under the edge root directory. | `deploy/scale/edge-agent` |

`deployment.mode` defaults to `all-in-one`. Existing configurations that do not
set any scale fields remain valid and keep their single-node behavior.

## Prerequisites

- Docker Engine and Docker Compose for the Compose assets, or a Python
  environment that can run `python3 -u -m myVision` directly from a checkout.
- Persistent storage mounted at `/config` for configuration and SQLite
  databases, and at `/media/frigate` for recordings, snapshots, and clips.
- A timezone mount such as `/etc/localtime:/etc/localtime:ro` when timestamps
  must match the host.
- Sufficient shared memory. The example edge Compose file sets `shm_size` to
  `256mb`; raise it according to camera count and resolution using the
  [shm-size calculation](../myVision/installation.md#calculating-required-shm-size).
- At least one defined site before any camera or edge node references it with
  `site`.
- For cluster deployments, outbound network access from each edge agent to the
  control-plane WebSocket endpoint. No inbound connection to an edge private
  network is required. Choose a media access mode before production rollout:
  `direct-signed` when clients can reach the edge media server, or
  `tunnel-gateway` when playback must pass through a controlled gateway.
- Shared secrets for signed media URLs or gateway grants, stored outside source
  control in production. Set a unique `signing_key` for `direct-signed` media
  and `gateway_url` plus `gateway_token` for `tunnel-gateway`.

## Validate Configuration and Runtime Overrides

Validate a configuration file before starting a new deployment:

```bash
CONFIG_FILE=/config/config.yml python3 -u -m myVision --validate-config
```

The parser accepts legacy single-node configuration without new scale fields.
Deployment mode resolves in this order:

1. The explicit `--mode` argument.
2. The `FRIGATE_DEPLOYMENT_MODE` environment variable.
3. `deployment.mode` in `config.yml`.
4. The `all-in-one` default.

Supported values are `all-in-one`, `control-plane`, and `edge-agent`. For a
direct checkout launch, the CLI also provides `--host` and `--port` for the
control plane, `--edge-root` for edge local state, and `--node-id`, `--site-id`,
and `--control-plane-url` for edge identity and registration.

Administrators can switch between `all-in-one` and `control-plane` from the
**Deployment mode** card in **System -> Scale -> Nodes** or through
`GET /deployment/mode` and `PUT /deployment/mode`. Saving the switch updates
`deployment.mode` in `config.yml` atomically while preserving other
`deployment` fields, and the UI then shows a restart requirement. The card
reports configured, running, and effective modes so an active `--mode` or
`FRIGATE_DEPLOYMENT_MODE` override is visible; the saved mode takes effect
after restarting without a conflicting override. Edge agents are not switched
from the UI because each edge agent is configured on its own host.

The runtime compatibility switch `MYVISION_RUNTIME_COMPATIBILITY` selects the
default pooled node runtime or the legacy per-camera layout used while
validating a migration. Unset, empty, and `node-pool` select the pooled layout;
`legacy-per-camera`, `legacy`, and `per-camera` select the fallback. Invalid
values fail startup rather than silently choosing a layout.

## All-in-One Deployment

The all-in-one mode runs the control plane and local edge runtime in one
process group. It is the fastest path for a single site and for existing
single-node installations that want the new retention, capacity, and semantic
search controls without a cluster.

```bash
cd deploy/scale/all-in-one
docker compose up -d
```

The example configuration disables MQTT. Enable the existing `mqtt` section
when Home Assistant MQTT discovery or the existing MQTT integration is needed.
Existing cameras, recordings, media endpoints, MQTT topics, and Home Assistant
integration contracts are unchanged.

To launch directly from a checkout:

```bash
python3 -u -m myVision --mode all-in-one
```

Check the container state and startup logs:

```bash
docker compose ps
docker compose logs -f frigate-all-in-one
```

After startup, authenticate to the API and verify the active configuration:

```bash
export FRIGATE_URL="http://127.0.0.1:8971"
export FRIGATE_TOKEN="<admin-token>"
export AUTH_HEADER="Authorization: Bearer ${FRIGATE_TOKEN}"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/config"
```

## Control Plane Deployment

The control plane serves the HTTP API, edge channel, metadata, scheduling, and
desired-state services. It uses local SQLite and does not require an external
database or message system.

```bash
cd deploy/scale/control-plane
docker compose up -d
```

The control-plane API listens on `FRIGATE_API_HOST` (default `0.0.0.0`) and
`FRIGATE_API_PORT` (default `5001`), or on the values passed with `--host` and
`--port`. Persistent volumes should hold the control-plane configuration,
SQLite database, media index state, and desired-state data. In production, put
TLS termination or a reverse proxy in front of the control-plane endpoint and
use a `wss://` URL for edge agents.

The control-plane configuration must include `deployment.mode: control-plane`,
the target `sites`, and an `edge_nodes` entry for each registered edge node.
For `tunnel-gateway` media access, configure `gateway_url` and `gateway_token`
on the control plane and expose only the controlled media gateway to clients.

Verify the API, registered nodes, and capacity view:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/config"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/nodes"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/capacity/summary"
```

The management endpoints require an administrator token. See
[Management API and Operations](../configuration/scale.md#management-api-and-operations)
for node registration, cordon and drain commands, scoped queries, and
pagination.

### Deploy Edge Nodes from the Control Plane

When the control plane is running in `control-plane` mode with the edge channel
enabled, administrators can deploy configured edge nodes directly with OpenSSH
instead of copying configuration files manually. Direct deployment requires:

- The control-plane image and host to provide `ssh` and `scp` on `PATH`, which
  are included in the standard image. SSH authentication supports private keys
  through `identity_file` or agent defaults, or an SSH password configured with
  `password`. Password authentication takes precedence over `identity_file`
  and is stored in `config.yml`.
- SSH reachability from the control plane to each edge node host and a trusted
  host key or non-interactive SSH configuration for the target. Set a private
  key path with `identity_file` when the default SSH agent or key files are not
  used.
- Docker Engine and Docker Compose on the edge node host, plus permission for
  the SSH user to create the remote directory, build images, and run
  `docker compose`.
- An `edge_nodes.<node_id>.deployment` object on the control plane with at
  least `host`. Optional fields configure `ssh_port` (default `22`),
  `username` (default `root`), `identity_file`, `password`, `remote_dir`
  (default `/opt/frigate-edge/<node_id>`), `image` (default
  `ghcr.io/daniel7703/myvision:stable`, which includes edge agent support; the
  legacy `ghcr.io/blakeblackshear/frigate:stable` value is normalized to it),
  `control_plane_url`, `media_port`
  (default `5002`), and `public_base_url`. Before starting the container, the
  control plane packages its current `myVision` code, migrations, and built web
  assets into an overlay archive, uploads it, and builds a derived image on the
  edge node from the configured base image so workspace changes are deployed
  even when the published base image is older.
- Media access readiness for the edge: `direct-signed` uses `signing_key` when
  configured, and the control plane generates and persists one automatically
  before deployment when it is missing. `tunnel-gateway` requires `gateway_url`
  and a gateway token or signing key. When `control_plane_url` is empty, the
  URL is derived from the control-plane request URL as `ws`/`wss` with
  `/edge/connect`; loopback request hosts such as `127.0.0.1` or `localhost`
  are replaced with the control plane address used to reach the edge node,
  keeping the request port. When
  `public_base_url` is empty, direct media playback defaults to
  `http://<host>:<media_port>`.

Configure deployment settings in **System -> Scale -> Nodes** by editing an
edge node and enabling **Configure direct SSH deployment**, or write the fields
in `config.yml`. Then choose **Deploy** on the edge node row and confirm. The
control plane validates the generated edge configuration, creates the remote
configuration and media directories, uploads a generated `config.yml` and
`docker-compose.yml` over `scp`, packages its current runtime code, migrations,
and built web assets into an overlay archive, and builds a derived image on the
edge node from the configured base image. It then restricts the remote config
permissions and runs `docker compose up -d --remove-orphans` over `ssh`. The
generated Compose service overrides the container health check to probe the
edge media `/healthz` endpoint on the configured media port.
Deployments run in the background, so the UI closes the confirmation dialog
after the request is accepted and polls the node list for progress. The remote
build step and the container start step each allow up to 4 hours for pulling
images on slow links. The generated agent
configuration uses `deployment.mode: edge-agent`, the node identifier, the
sites/edge node payload for that node, `cameras: {}`, and the shared media
access settings; it omits the control-plane deployment target settings.

The Nodes panel shows the per-node deployment state as `Not deployed`,
`Deploying`, `Deployed`, or `Failed`, along with the target host and any
error. Deployment state is kept in memory by the control-plane process and is
not persisted across restarts. The same operations are available through
admin-only endpoints:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/deployment/mode"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/edge-deployments"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/edge-deployments/edge-1"
curl -sS -X POST -H "${AUTH_HEADER}" \
  "${FRIGATE_URL}/edge-nodes/edge-1/deploy"
```

`PUT /deployment/mode` accepts `{"mode":"all-in-one"}` or
`{"mode":"control-plane"}` with an optional `If-Match` config `ETag`. Deploy
requests return HTTP 202 with the initial `deploying` status and continue in
the background; poll `GET /edge-deployments/{node_id}` for the final
`deployed` or `failed` status and error details. Deploy requests return HTTP
409 `control_plane_required` when the control plane is not
active, HTTP 400 `deployment_not_configured` when the edge node has no
deployment block, HTTP 409 `deployment_in_progress` while a deployment is
running, and structured validation or remote command errors when SSH, Docker
Compose, or control-plane URL configuration fails.

## Edge Agent Deployment

The edge agent runs on the site network, records locally, queues embeddings
locally, and keeps a durable outbox under `FRIGATE_EDGE_ROOT_DIR` (defaults to
the `edge` subdirectory next to the database). It always initiates the
control-plane connection and never requires inbound access to the edge private
network. It reconnects with bounded exponential backoff.

```bash
cd deploy/scale/edge-agent
docker compose up -d
```

Configure the edge node identity, site, and control-plane endpoint in
`config.yml` under `deployment`, or override them with `FRIGATE_NODE_ID`,
`FRIGATE_CONTROL_PLANE_URL`, `FRIGATE_EDGE_ROOT_DIR`, `--node-id`, `--site-id`,
`--control-plane-url`, and `--edge-root`. `deployment.control_plane_url`
accepts `ws`, `wss`, `http`, or `https`; HTTP and HTTPS are normalized to `ws`
and `wss`.

```yaml
deployment:
  mode: edge-agent
  node_id: edge-1
  control_plane_url: wss://nvr.example.com/edge/connect
  media_access:
    mode: tunnel-gateway
    gateway_url: https://nvr.example.com/media-gateway
    gateway_token: replace-with-shared-secret
```

Each camera that belongs to a site must set `site` to a defined site, and the
edge node entry on the control plane must reference the same site. Confirm the
node registers and reports status:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/nodes"
```

Local state, recordings, and outbox records remain available while the control
plane is unreachable and are delivered when connectivity returns. Monitor
`backpressure_total`, drop counters, outbox depth, and storage headroom on the
node status and capacity endpoints.

## Media Access and Network Rules

| Media access mode | When to use it | Required configuration |
| --- | --- | --- |
| `direct-signed` | Clients can reach the edge media server over HTTP or HTTPS, such as a LAN or a public edge endpoint. | Set the same `signing_key` on the control plane and edge agents. Set `public_base_url` if the client-facing origin differs from the registered URI. |
| `tunnel-gateway` | The edge is behind NAT or a firewall and accepts no inbound connections. | Set `gateway_url` and `gateway_token` on the control plane. Edge nodes initiate outbound tunnel registration. |

Required network rules for an edge deployment:

- Edge to control plane: allow outbound TCP to the control-plane WebSocket
  endpoint, normally `wss://` in production.
- Control plane to edge: no inbound connection is required or assumed. Never
  forward or expose an inbound port on the edge private network.
- Edge to site LAN: cameras and local media clients may use edge private
  addresses.
- Client to media: allow direct access to the signed edge media URL for
  `direct-signed`, or allow access only to the controlled media gateway for
  `tunnel-gateway`.

`deployment.media_access.grant_ttl_seconds` defaults to `300` and bounds
playback URL lifetime. See the
[NAT and Firewall Deployment Example](../configuration/scale.md#nat-and-firewall-deployment-example)
for complete control-plane and edge-agent YAML examples.

## Media Sync Across Edge Nodes

In `control-plane` mode, a media sync or reset started from the Maintenance
pane or `POST /api/media/sync` covers both the control plane and all edge nodes
that are connected at task start. The control plane sends the same media type
selection over the authenticated `/edge/connect` command channel, never over
SSH. All-in-one mode remains local only.

Edge nodes support `recordings`, `event_snapshots`, and `events` (and `all`,
which expands to those types). Other media types are reported as unsupported
with zero counts. Job results keep the existing control-plane fields and add
`edge_nodes` with per-node status and media statistics plus `edge_totals` for
successful edge deletions. Offline, disconnected, timed-out, and erroring nodes
are reported without blocking the control plane or other nodes. See
[Syncing Media Files With Disk](../configuration/record.md#syncing-media-files-with-disk)
for the full result and error behavior.

## Capacity Planning

Capacity planning uses two complementary inputs: the single-node baseline for
the modeled resource formulas and the capacity validation report for measured
benchmark results. Use the [Single-Node Scale Baseline](../development/scale-baseline.md)
and [Scale Capacity Validation](../development/scale-capacity-validation.md)
together with the [Capacity Estimation Method](../configuration/scale.md#capacity-estimation-method).

Run the 1000-camera planning baseline and the full capacity validation report:

```bash
.venv/bin/python scripts/collect_scale_baseline.py --preset scale \
  --output /tmp/scale-baseline-1000.json
.venv/bin/python scripts/collect_scale_capacity_report.py --preset full \
  --output /tmp/scale-capacity-report.json
```

The baseline covers 1,000,000, 2,000,000, and 5,000,000 events per day with
90-day retention, 50 to 70 cameras per edge node, 30 percent headroom, and
recording plus vector storage estimates. At 50 to 70 cameras per edge node,
1,000 cameras require 15 to 20 edge nodes. The validated cluster report uses
1000 cameras across 16 edge nodes and shows that 4 Mbps recording traffic, not
SQLite ingest or media index lookup latency, dominates storage provisioning.
Actual deployment sizing MUST use measured camera bitrates, retained vector
modalities, and host benchmarks. GPU and NPU utilization MUST be measured during
hardware commissioning.

Translate the planning result into configuration and verify it at runtime:

- Set `capacity_budget.max_cameras` within 50 to 70 per edge node and keep the
  default `reserved_ratio` of `0.3` for failover and burst headroom.
- Set `max_event_rate`, `max_embedding_rate`, `max_storage_bytes`, and
  `max_accelerator_slots` from the observed workload and calibrated storage
  growth.
- Choose `retention_policy.template`, `retention_days`, and `asset_overrides`
  for recordings, event clips, event metadata, thumbnails, and semantic
  vectors.
- Set `capacity_alert_thresholds` for event rate, capacity ratio, embedding
  latency, and retention warning days.
- Review `GET /capacity/metrics`, `GET /capacity/summary`, and
  `POST /scheduler/admission` after rollout, and repeat calibration after
  camera, codec, model, or retention changes.

## Migrate from a Single Node

The migration tool in `myVision/scale/migration.py` converts an existing
all-in-one deployment into an edge agent managed by a control plane while
preserving cameras, sites, policies, historical events, recordings, review
items, and other metadata. It writes backups and a manifest before changing any
file. Conflicting camera, site, or edge node definitions are rejected before
deployment files are changed.

Stop or quiesce Frigate on the source before migration, then run the documented
migration command with explicit paths and a dedicated migration directory:

```bash
python3 -m myVision.scale.migration migrate \
  --source-config /config/config.yml \
  --source-database /config/frigate.db \
  --control-plane-config /center/config.yml \
  --control-plane-database /center/frigate.db \
  --node-id edge-1 \
  --site-id site-a \
  --control-plane-url ws://control-plane:5001/edge/connect \
  --migration-dir /config/cluster-migration/run-1 \
  --capability gpu
```

The command returns JSON with `status: "migrated"`, the manifest path, normalized
paths, metadata copy statistics, and skipped internal tables. Verify the backup
checksums in the manifest before starting the control plane and edge agent:

```bash
python3 -m json.tool /config/cluster-migration/run-1/manifest.json
sha256sum /config/cluster-migration/run-1/backup/source-config.yml \
  /config/cluster-migration/run-1/backup/source-database.sqlite
```

Start the control plane with `--mode control-plane` and the original source
host with `--mode edge-agent`, then verify historical events remain available:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/events?limit=10"
```

To roll back, pass the manifest path from the migration output:

```bash
python3 -m myVision.scale.migration rollback \
  --manifest /config/cluster-migration/run-1/manifest.json
```

Rollback restores the source configuration and database byte for byte, restores
any pre-existing control-plane files, removes control-plane files created by the
migration, and marks the manifest `rolled-back`. The response contains
`status: "rolled-back"`, `restored_paths`, `removed_paths`, and
`already_rolled_back`. Running rollback again returns
`already_rolled_back: true` without changing files. If migration fails while
running, it restores backups automatically and records `failed-rolled-back` in
the manifest.

## Backup and Recovery

The migration manifest records `backups` for the source configuration and
database, any pre-existing control-plane files, and `before_sha256` checksums
for those backups. Keep the migration directory on persistent storage and copy
the manifest and backup directory to separate backup storage before making
further changes.

The rollback command restores files from the manifest backups even if the source
configuration is corrupted or the source database is accidentally deleted,
while removing control-plane files created by the migration. Practice the
procedure with the operations drill and review the
[Scale Operations Runbook](../development/scale-operations-runbook.md) before a
production change:

```bash
.venv/bin/python scripts/run_scale_operations_drill.py \
  --output /tmp/scale-operations-drill.json
```

## Operational Verification

Run the reproducible resilience drills for control-plane loss, edge node loss,
network partition lease expiry, cordon and drain migration, and model shadow
switch and rollback. See the
[Scale Resilience Drills](../development/scale-resilience-drills.md) report for
the latest evidence and commands. Use the
[Scale Operations Runbook](../development/scale-operations-runbook.md) for
feature switches, rollback, backup recovery, legacy data compatibility, and the
exact command contract exercised by the operations drill.

## Production Checklist

- Validate `config.yml` with `--validate-config` before changing deployment
  mode or topology.
- Define `sites` before referencing them from cameras or edge nodes.
- Confirm edge agents connect outbound only and clients use either signed direct
  media URLs or the controlled media gateway.
- Choose explicit retention policies and capacity budgets for each site, edge
  node, and camera that differs from the global defaults.
- Record the control-plane and edge node identities, site identifiers, media
  access mode, and shared secret rotation owner.
- Test backup checksums, rollback, and restore before rollout, and store the
  migration manifest and backups separately.
- Verify `/nodes`, `/events`, `/capacity/summary`, and `/capacity/metrics`
  after startup and after changes to cameras, codecs, models, or retention.
- Monitor outbox depth, backpressure counters, storage headroom, embedding
  latency, and capacity alerts.

## Related Documentation

- [Scale Deployment Configuration](../configuration/scale.md)
- [Scale Operations Runbook](../development/scale-operations-runbook.md)
- [Single-Node Scale Baseline](../development/scale-baseline.md)
- [Scale Capacity Validation](../development/scale-capacity-validation.md)
- [Scale Resilience Drills](../development/scale-resilience-drills.md)
- [Scale Architecture](../development/scale-architecture.md)
- [Scale Deployment Assets](https://github.com/blakeblackshear/frigate/tree/dev/deploy/scale)
