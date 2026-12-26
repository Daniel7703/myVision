---
id: scale-resilience-drills
title: Scale Resilience Drills
---

This report records the reproducible failure and migration drills for the
cluster scale control plane. The drills exercise real scale modules with
temporary SQLite stores and in-memory state, and produce a machine-readable
JSON report. They cover control plane loss, edge node loss, network partition
lease expiry, cordon and drain migration, and model shadow index switch and
rollback.

## Reproduction

Run the drill suite from the repository root and keep the JSON report:

```bash
.venv/bin/python scripts/run_scale_resilience_drills.py \
  --output /tmp/scale-resilience-drills.json
```

Run the dedicated test suite:

```bash
.venv/bin/python -u -m unittest myVision.test.test_scale_resilience_drills
```

The script exits with status `0` when every drill passes and with status `1`
when any drill check fails. Each drill entry contains the scenario name,
executed steps, evidence values, individual checks, and the three required
conclusions. The summary aggregates the conclusions across all drills.

## Results Summary

The latest run passed all five drills with 32 individual checks passing:

| Drill | Scenario | Checks | No silent data loss | Duplicates explainable | Recovery executable |
| --- | --- | --- | --- | --- | --- |
| `control_plane_loss` | Control plane connectivity loss and lost acknowledgement | 6 | Yes | Yes | Yes |
| `edge_node_loss` | Edge node heartbeat timeout and failover | 8 | Yes | Yes | Yes |
| `network_partition_lease_expiry` | Partition with expired lease and grace period | 5 | Yes | Yes | Yes |
| `cordon_drain_migration` | Cordon and drain migration to a target node | 6 | Yes | Yes | Yes |
| `model_shadow_switch_and_rollback` | Model shadow index switch and rollback | 7 | Yes | Yes | Yes |

Summary booleans in the report:

- `summary.passed`: `true`
- `summary.drill_count`: `5`
- `summary.failed_drills`: `[]`
- `summary.no_silent_data_loss`: `true`
- `summary.duplicates_explainable`: `true`
- `summary.recovery_executable`: `true`

## Control Plane Loss

The drill writes five events through `EventOutbox` while the control plane is
unreachable, closes and reopens the outbox database to model an edge restart
during the outage, then reconnects and ingests the batch with
`IdempotentBatchIngestor`. An acknowledgement loss is simulated by submitting
the same batch again with a new batch identifier.

Evidence:

- Five events were buffered without the control plane and all five survived
  the outbox reopen.
- The first delivery applied five items and stored five events.
- The retry returned zero applied items and five duplicates, and was still
  acknowledged so the edge could drain its outbox.
- After acknowledgement the outbox pending count returned to zero.
- Lost events: `0`.

The duplicate is explainable because retries reuse the stable `item_id` and
`idempotency_key` persisted in the outbox. The control plane deduplicates by
those keys, so the duplicate retry causes no second stored event and no silent
loss.

## Edge Node Loss

The drill registers `edge-a` and `edge-b` in `site-a`, grants both camera
leases to `edge-a`, and then stops `edge-a` heartbeats while `edge-b` continues
reporting. `OwnershipCoordinator.check_node_failures` detects the timeout and
records camera interruptions, and `reassign_expired_cameras` moves both cameras
to `edge-b` after the lease grace period.

Evidence:

- `edge-a` was marked unhealthy with a heartbeat timeout while `edge-b`
  remained healthy and eligible.
- Two interruptions were recorded and both cameras migrated to `edge-b`.
- Both migrations advanced the lease epoch from `1` to `2`.
- All recorded interruptions resolved and two migration history entries were
  persisted.
- A formal write from `edge-a` with epoch `1` was rejected with reason
  `stale_epoch`, while a formal write from `edge-b` with epoch `2` succeeded.

The old owner is fenced by the epoch check, so any delayed or partitioned write
from the failed node cannot race with the new owner. Reassignment is explicit
in migration history and interruptions are resolved rather than silently
discarded.

## Network Partition Lease Expiry

The drill grants `edge-a` a lease with a five second TTL and a two second grace
period, leaves the node registered, and simulates a partition where the node
cannot renew the lease. The write path is checked at the expiry boundary, then
after the grace period the coordinator reassigns the camera to `edge-b`.

Evidence:

- At time `2008.0` the initial lease from epoch `1` expired at `2005.0` with
  grace until `2007.0`.
- A formal write from `edge-a` was rejected with reason `lease_expired`.
- One interruption with reason `lease_expired` was recorded.
- After the grace period the camera migrated to `edge-b` at epoch `2`.
- The stale `edge-a` write was rejected with reason `stale_epoch` and the new
  `edge-b` write succeeded.

This confirms that a node which is reachable but partitioned cannot keep
writing after lease expiry, and that reassignment waits for the grace period
before fencing the old epoch.

## Cordon and Drain Migration

The drill cordons `edge-a`, drains it with `edge-b` as the explicit target, and
verifies ownership transfer and epoch fencing for both cameras.

Evidence:

- `edge-a` reported `cordoned: true` with `draining: false` before the drain.
- `drain_node` completed with migrated cameras `front_door` and `garage` and no
  unmigrated cameras.
- Both migration records show `from_node_id: edge-a`, `to_node_id: edge-b`,
  `from_epoch: 1`, and `to_epoch: 2`.
- The old `edge-a` epoch was rejected with reason `stale_epoch` and the new
  `edge-b` epoch was authorized.

The drain status remains consistent after completion, and the node can be
uncordoned through the normal management API once maintenance is finished.

## Model Shadow Index Switch and Rollback

The drill uses `ShadowIndexManager` with `SqliteVectorStore` and an in-memory
shadow state store. It creates and validates a shadow generation for model
`v1`, activates it, creates a `v2` generation with dual writes and backfill,
validates and activates `v2`, rolls back to `v1`, and runs delayed cleanup.

Evidence:

- Generation `embed:v1:3:prep-1` passed validation and became active.
- The `v2` shadow generation received two dual-written vectors for the same
  event and passed validation.
- Generation `embed:v2:3:prep-1` became active and queries returned the `v2`
  matches for events `event-2` and `event-3`.
- Rollback restored `embed:v1:3:prep-1` and `v1` queries returned events
  `event-1` and `event-2` without rewriting vectors.
- Delayed cleanup removed only the retired `embed:v2:3:prep-1` generation,
  leaving two `v1` vectors and zero `v2` vectors.

Because shadow generations are validated before activation and rollback only
switches the active generation pointer, the rollback path is executable
without re-embedding existing history. Delayed cleanup protects the retired
generation during the rollback window and removes it only after the configured
delay.

## Conclusions

- No silent data loss: every drill preserved event or camera ownership state
  through the injected failure, retried duplicate deliveries explicitly, and
  retained vectors across rollback and delayed cleanup.
- Duplicates explainable: duplicate deliveries carry stable outbox identifiers
  and are acknowledged as duplicates by the idempotent ingestor; dual-written
  vectors are tracked by event identity and generation.
- Recovery executable: leases fence stale epochs, expired leases reassign after
  grace, cordon and drain complete with target migration, and shadow index
  switch plus rollback restores the previous generation with queries working.

These drills use deterministic clocks and in-memory or temporary SQLite
stores. They validate control-plane and metadata behavior, not network
hardware faults or camera media continuity; combine them with the deployment
smoke test and the capacity validation report for a full commissioning check.
