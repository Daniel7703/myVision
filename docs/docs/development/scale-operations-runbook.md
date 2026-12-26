---
id: scale-operations-runbook
title: Scale Operations Runbook
---

This runbook covers feature switches, rollback paths, backup recovery, and
legacy data compatibility for scale deployments. The commands below match the
operations drill in `scripts/run_scale_operations_drill.py`. The dedicated test
suite checks the executed command contract against this runbook and repeats
the rollback and backup recovery drill.

## Validated Operations Drill

Run the operations drill from the repository root and keep its JSON report:

```bash
.venv/bin/python scripts/run_scale_operations_drill.py \
  --output /tmp/scale-operations-drill.json
```

Run the dedicated integration tests:

```bash
.venv/bin/python -u -m unittest myVision.test.test_scale_operations_drill
```

The report contains four drills: `feature_switches`, `migration_rollback`,
`backup_recovery`, and `legacy_data_compatibility`. It also records the
`command_contract` used by the drill, including the migration module, flags,
environment variables, and switch values. The script exits with status `0`
when every drill passes and status `1` when any check fails.

## Feature Switches

### Deployment Mode

Deployment mode resolves in this order: the explicit `--mode` argument,
`FRIGATE_DEPLOYMENT_MODE`, `deployment.mode`, and the `all-in-one` default.
The three supported values are `all-in-one`, `control-plane`, and `edge-agent`.
Single-node mode needs no external database or message broker.

```bash
python3 -u -m myVision --mode all-in-one
python3 -u -m myVision --mode control-plane
python3 -u -m myVision --mode edge-agent
FRIGATE_DEPLOYMENT_MODE=edge-agent python3 -u -m myVision
```

The explicit `--mode` argument wins over the environment variable, which wins
over the configuration file. When no value is provided, legacy configurations
resolve to `all-in-one`.

### Semantic Search Master Switch

`semantic_search.enabled` is the global master switch and defaults to `false`.
When the global switch is `false`, every site and camera resolves to disabled
even if a site or camera sets `enabled: true`. With the global switch enabled,
the effective value resolves in this order: camera override, site override,
global value. A site or camera value of `null` inherits the next level.

```yaml
semantic_search:
  enabled: false
```

Use the global switch as an emergency kill switch for semantic search queries
and vector indexing without deleting stored vectors. Existing retention cleanup
continues to run while semantic search is disabled. After changing the switch
and applying the configuration, inspect the semantic index status:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/semantic/index/status"
```

The response reports `enabled`, `enabled_cameras`, and aggregated index status
metadata. To roll back the switch, restore the global or inherited override to
`true` and confirm the expected cameras appear in `enabled_cameras`.

### Runtime Compatibility Switch

`MYVISION_RUNTIME_COMPATIBILITY` selects between the default pooled node
runtime and the legacy per-camera compatibility layout. Unset, empty, and
`node-pool` select the pooled layout where Python process count, worker threads,
and shared frame memory stay fixed as cameras are added. `legacy-per-camera`,
`legacy`, and `per-camera` select the linear per-camera fallback used while
validating migrations. Invalid values fail startup with
`NodeRuntimeConfigError`.

```bash
MYVISION_RUNTIME_COMPATIBILITY=legacy-per-camera \
  python3 -u -m myVision --mode edge-agent
MYVISION_RUNTIME_COMPATIBILITY=node-pool \
  python3 -u -m myVision --mode edge-agent
```

To roll back from the legacy fallback to the pooled layout, set
`MYVISION_RUNTIME_COMPATIBILITY=node-pool` or unset it, then restart the edge
agent. The operations drill verifies that the legacy plan restores one capture
and one tracker Python process per camera plus per-camera shared memory, while
the pooled rollback plan matches the default fixed process and frame budget.

## Rollback and Backup Recovery

### Migrate from Single Node to Cluster

The migration tool converts an existing all-in-one configuration into an edge
agent managed by a control plane while preserving cameras, sites, policies, and
historical metadata. Run the migration with explicit source and target paths
and a dedicated migration directory:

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

The command prints JSON with `status: "migrated"`, the manifest path, merged
table statistics, and skipped internal tables. The migration writes
`manifest.json` plus backups under the migration directory before changing any
file. The manifest records `backups` for the source configuration and source
database, any pre-existing control-plane files, and `before_sha256` checksums
for those backups.

Verify the backup files match the manifest checksums before relying on them:

```bash
python3 -m json.tool /config/cluster-migration/run-1/manifest.json
sha256sum /config/cluster-migration/run-1/backup/source-config.yml \
  /config/cluster-migration/run-1/backup/source-database.sqlite
```

Start the control plane with `--mode control-plane` and the edge host with
`--mode edge-agent`, then verify historical events remain available:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/events?limit=10"
```

### Roll Back a Migration

Pass the manifest path returned by the migration command to roll back:

```bash
python3 -m myVision.scale.migration rollback \
  --manifest /config/cluster-migration/run-1/manifest.json
```

Rollback restores the source configuration and database from the manifest
backups, restores pre-existing control-plane configuration and database files,
and removes control-plane configuration and database files created by the
migration. It marks the manifest `rolled-back` and prints JSON with
`status: "rolled-back"`, `restored_paths`, `removed_paths`, and
`already_rolled_back`.

Run the same rollback command again to confirm idempotence:

```bash
python3 -m myVision.scale.migration rollback \
  --manifest /config/cluster-migration/run-1/manifest.json
```

The second invocation returns `already_rolled_back: true` with empty
`restored_paths` and `removed_paths`, and it does not change the restored
files. If the migration fails while it is running, the tool restores the
backups automatically and records `failed-rolled-back` in the manifest.

The operations drill verifies both rollback paths. In the migration rollback
drill, it runs the documented migrate command, verifies configuration changes
and historical event merge, runs the documented rollback command, and verifies
source restoration, created target removal, and an idempotent repeat rollback.
In the backup recovery drill, it validates the backup checksums, deletes the
source database and corrupts the source configuration to simulate accidental
loss, then runs the documented rollback command and verifies both files are
restored from backups and the created control-plane files are removed.

## Legacy Data Compatibility

Existing single-node configurations remain valid without adding scale fields.
When `deployment`, `sites`, `edge_nodes`, or `semantic_search` are omitted, the
parser resolves `deployment.mode` to `all-in-one`, keeps semantic search
disabled, leaves `sites` and `edge_nodes` empty, and leaves camera placement
local.

During migration, target SQLite migrations run first and legacy metadata tables
are copied into tables in the control-plane database by common column name with
`INSERT OR IGNORE`. The copy skips `sqlite_*`, `migratehistory`, and `scale_*`
tables so stale runtime state does not overwrite fresh control-plane state.
Existing camera stream settings and historical events remain intact while the
new topology and `eventvector` tables are created alongside them. Conflicting
camera, site, or edge node definitions are rejected before deployment files are
changed.

After migration, verify both configuration and history:

```bash
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/config"
curl -sS -H "${AUTH_HEADER}" "${FRIGATE_URL}/events?limit=10"
```

## Runbook Verification Summary

The latest operations drill passed all four drills with 29 individual checks:

| Drill | Checks | Result | Covered behavior |
| --- | --- | --- | --- |
| `feature_switches` | 8 | Passed | Legacy defaults, semantic switch inheritance and kill switch, deployment mode precedence, runtime compatibility switch and rollback |
| `migration_rollback` | 8 | Passed | Migration CLI, configuration switch, history merge, rollback CLI, source restoration, target cleanup, idempotent repeat |
| `backup_recovery` | 6 | Passed | Backup files and checksums, simulated source loss, restore from backup, target cleanup, manifest status |
| `legacy_data_compatibility` | 7 | Passed | Legacy config defaults, validated migrated configs, preserved streams and history, stale `scale_*` exclusion, new schema creation |

Report summary values for a passing run:

- `summary.passed`: `true`
- `summary.drill_count`: `4`
- `summary.failed_drills`: `[]`
- `summary.feature_switches_verified`: `true`
- `summary.rollback_drill_passed`: `true`
- `summary.legacy_data_compatible`: `true`

The command contract in the report records the migration module
`myVision.scale.migration`, the `migrate` and `rollback` subcommands, the
`--source-config`, `--source-database`, `--control-plane-config`,
`--control-plane-database`, `--node-id`, `--site-id`, `--control-plane-url`,
`--migration-dir`, and `--capability` migrate flags, the `--manifest` rollback
flag, the `FRIGATE_DEPLOYMENT_MODE` variable with `all-in-one`, `control-plane`,
and `edge-agent` values, the `semantic_search.enabled` switch, and the
`MYVISION_RUNTIME_COMPATIBILITY` variable with `legacy-per-camera` and
`node-pool` values. The runbook alignment test fails if any documented command,
flag, or switch value drifts from that contract.
