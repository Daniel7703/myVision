# Scale Deployment Assets

These files provide runnable deployment entrypoints for the three supported
deployment modes:

| Directory | Mode | Entrypoint |
| --- | --- | --- |
| `all-in-one` | `all-in-one` | `python3 -u -m myVision --mode all-in-one` or default startup |
| `control-plane` | `control-plane` | `python3 -u -m myVision --mode control-plane` |
| `edge-agent` | `edge-agent` | `python3 -u -m myVision --mode edge-agent` |

The Compose files use the standard Frigate image with `FRIGATE_DEPLOYMENT_MODE`
set for each service. The image's existing s6 startup script runs
`python3 -u -m myVision`, so the environment variable selects the mode. When
launching directly, use the `--mode` CLI flag or `deployment.mode` in
`config.yml`.

See the [Scale Deployment Guide](../../docs/docs/guides/scale_deployment.md) for
prerequisites, network and media access rules, verification, migration,
capacity planning, and the production checklist. The complete field reference is
in [Scale Deployment Configuration](../../docs/docs/configuration/scale.md), and
feature switches, rollback, backup recovery, and legacy compatibility are in the
[Scale Operations Runbook](../../docs/docs/development/scale-operations-runbook.md).

## Before Starting

Validate the configuration before changing mode or topology:

```bash
CONFIG_FILE=deploy/scale/control-plane/config/config.yml \
  python3 -u -m myVision --validate-config
```

Deployment mode resolves in this order: explicit `--mode`, then
`FRIGATE_DEPLOYMENT_MODE`, then `deployment.mode`, with `all-in-one` as the
default. Existing single-node configurations without scale fields remain valid.
Define `sites` before cameras or edge nodes reference them with `site`.

For cluster deployments, the edge agent always initiates the control-plane
connection over `/edge/connect`, and no inbound connection to an edge private
network is required. Choose `direct-signed` media access when clients can reach
the edge media server, or `tunnel-gateway` when playback must pass through a
controlled gateway. Keep signing keys and gateway tokens outside source control.

## All-in-One

The all-in-one mode runs the control plane and local edge runtime in one unit.
It stores configuration, events, and metadata in local SQLite and keeps media
local. It requires no external database, message broker, or metadata service.
MQTT is disabled in the example configuration. To integrate with Home
Assistant, enable the existing MQTT configuration (or use the existing HTTP
API and authentication settings); no scale deployment change is required.

```bash
cd deploy/scale/all-in-one
docker compose up -d
```

Or directly from a checkout:

```bash
python3 -u -m myVision --mode all-in-one
```

## Control Plane

The control plane serves the API, manages sites, edge nodes, desired state, and
metadata using local SQLite. Edge agents connect outbound to `/edge/connect`.

```bash
cd deploy/scale/control-plane
docker compose up -d
```

The control plane API listens on `FRIGATE_API_HOST` (default `0.0.0.0`) and
`FRIGATE_API_PORT` (default `5001`), or on `--host` and `--port`. It does not
require an external database or message system. Keep the signing key, gateway
tokens, and TLS termination outside of source control in production. Put TLS or
a reverse proxy in front of the control-plane WebSocket endpoint and use a
`wss://` control-plane URL for edge agents.

## Edge Agent

The edge agent runs on the site network, records locally, and keeps a durable
outbox under `FRIGATE_EDGE_ROOT_DIR` (defaults to the database directory's
`edge` subdirectory). It always initiates the control-plane connection and
never requires inbound access to the edge private network.

```bash
cd deploy/scale/edge-agent
docker compose up -d
```

The control-plane URL can come from `deployment.control_plane_url`,
`FRIGATE_CONTROL_PLANE_URL`, or the `--control-plane-url` flag. Node and site
identifiers can come from `deployment.node_id`, environment variables
(`FRIGATE_NODE_ID`), or CLI flags (`--node-id` and `--site-id`). Local state,
recordings, and outbox records remain available while the control plane is
unreachable and are delivered when connectivity returns. The runtime
compatibility switch `MYVISION_RUNTIME_COMPATIBILITY` defaults to the pooled
`node-pool` layout; use `legacy-per-camera` only for migration validation and
return to `node-pool` after validation.

## Migrate and Roll Back

Migrate an existing single-node configuration and database with explicit source
and target paths and a dedicated migration directory. The command writes backups
and a manifest before changing files:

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

Verify the manifest backup checksums before starting the migrated deployment.
Restore source and control-plane files with the manifest from the migration
output:

```bash
python3 -m myVision.scale.migration rollback \
  --manifest /config/cluster-migration/run-1/manifest.json
```

Rollback restores the source files byte for byte, restores pre-existing target
files, removes target files created by migration, and is safe to run again
(`already_rolled_back: true`). See the operations runbook for the complete
backup recovery and legacy compatibility procedures.

## Capacity Planning and Verification

Use the development reports and scripts to plan edge node count, retention,
storage, and vector capacity:

- [Single-Node Scale Baseline](../../docs/docs/development/scale-baseline.md):
  planning formulas for 1,000 to 5,000,000 events per day and storage estimates.
- [Scale Capacity Validation](../../docs/docs/development/scale-capacity-validation.md):
  measured 1000-camera report across 16 edge nodes, including deviations from
  design assumptions. GPU and NPU utilization MUST be measured on target
  hardware.
- [Scale Resilience Drills](../../docs/docs/development/scale-resilience-drills.md)
  and [Scale Operations Runbook](../../docs/docs/development/scale-operations-runbook.md):
  reproducible recovery and operations evidence.

Run the operations drill after changing deployment scripts or runbooks:

```bash
.venv/bin/python scripts/run_scale_operations_drill.py \
  --output /tmp/scale-operations-drill.json
```
