"""Run reproducible scale failure and migration drills.

Usage from the repository root:

    .venv/bin/python scripts/run_scale_resilience_drills.py \
      --output /tmp/scale-resilience-drills.json

The drills use real scale modules with in-memory or temporary SQLite stores.
They verify that control-plane loss preserves edge outbox data with explainable
duplicates, edge node loss and lease expiry reassign ownership with fencing,
cordon and drain migrate cameras safely, and model shadow index switch and
rollback keep queries consistent.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from myVision.scale.ingest import IdempotentBatchIngestor  # noqa: E402
from myVision.scale.leases import (  # noqa: E402
    CameraLeaseManager,
    FormalWriteRejectedError,
)
from myVision.scale.node_registry import NodeCapabilities, NodeRegistry  # noqa: E402
from myVision.scale.outbox import EventOutbox  # noqa: E402
from myVision.scale.ownership import OwnershipCoordinator  # noqa: E402
from myVision.scale.scheduler import CameraDemand  # noqa: E402
from myVision.scale.shadow_index import (  # noqa: E402
    MemoryShadowIndexStateStore,
    ShadowIndexManager,
)
from myVision.scale.vector import (  # noqa: E402
    ModelVersion,
    VectorFilter,
    VectorQuery,
    VectorRecord,
)
from myVision.scale.vector_store import SqliteVectorStore  # noqa: E402


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _drill_record(
    scenario: str,
    steps: list[str],
    evidence: dict[str, Any],
    checks: dict[str, bool],
    *,
    no_silent_data_loss: bool,
    duplicates_explainable: bool,
    recovery_executable: bool,
) -> dict[str, Any]:
    passed = bool(checks) and all(checks.values())
    return {
        "scenario": scenario,
        "steps": steps,
        "evidence": evidence,
        "checks": checks,
        "no_silent_data_loss": no_silent_data_loss,
        "duplicates_explainable": duplicates_explainable,
        "recovery_executable": recovery_executable,
        "passed": passed,
    }


def _control_plane_loss_drill() -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory:
        outbox_path = str(Path(directory) / "edge-outbox.db")
        clock = _Clock(100.0)
        outbox = EventOutbox(outbox_path, clock=clock)
        try:
            for index in range(1, 6):
                outbox.enqueue(
                    "event",
                    {
                        "event_id": f"event-{index}",
                        "camera": "front_door",
                        "label": "person",
                    },
                    item_id=f"item-{index}",
                    idempotency_key=f"idem-{index}",
                    now=100.0 + index,
                )
            pending_during_outage = outbox.metrics().pending_count
        finally:
            outbox.close()

        reopened = EventOutbox(outbox_path, clock=clock)
        try:
            pending_after_restart = reopened.metrics().pending_count
            records = reopened.next_batch(limit=10)
            items = [
                {
                    "item_id": record.item_id,
                    "idempotency_key": record.idempotency_key,
                    "kind": record.kind,
                    "payload": record.payload,
                    "sequence": record.sequence,
                }
                for record in records
            ]
            ingestor = IdempotentBatchIngestor(":memory:", clock=clock)
            try:
                first = ingestor.ingest_batch(
                    "edge-1", items, batch_id="batch-1", now=200.0
                )
                # Simulate an acknowledgement lost after the control plane
                # committed the batch, so the edge retries the same items.
                retry = ingestor.ingest_batch(
                    "edge-1", items, batch_id="batch-2", now=201.0
                )
                stored = ingestor.stats().total_items
            finally:
                ingestor.close()
            acknowledged = reopened.acknowledge(records[-1].sequence, now=202.0)
            final_pending = reopened.metrics().pending_count
        finally:
            reopened.close()

    checks = {
        "edge_buffered_without_control_plane": pending_during_outage == 5,
        "outbox_survived_restart": pending_after_restart == 5,
        "first_delivery_applied": first.applied == 5 and first.failed == 0,
        "retry_acknowledged_as_duplicates": (
            retry.applied == 0 and retry.duplicates == 5 and retry.acknowledged
        ),
        "all_events_present_once": stored == 5,
        "outbox_drained_after_ack": final_pending == 0 and acknowledged == 5,
    }
    return _drill_record(
        "control_plane_loss",
        [
            "stop control plane connectivity while edge writes events",
            "persist five events in the durable edge outbox",
            "reopen the outbox to model edge restart during the outage",
            "reconnect and ingest the batch once",
            "simulate a lost acknowledgement and retry the same batch",
            "acknowledge the outbox after the duplicate retry ack",
        ],
        {
            "buffered_events": pending_during_outage,
            "pending_after_restart": pending_after_restart,
            "first_attempt_applied": first.applied,
            "retry_duplicates": retry.duplicates,
            "stored_events": stored,
            "acknowledged_outbox_records": acknowledged,
            "final_pending": final_pending,
            "lost_events": max(0, 5 - stored),
            "duplicate_explanation": (
                "Retry reused stable item_id and idempotency_key values, so the "
                "control plane acknowledged duplicates without a second insert."
            ),
        },
        checks,
        no_silent_data_loss=stored == 5 and final_pending == 0,
        duplicates_explainable=True,
        recovery_executable=True,
    )


def _register_pair(
    registry: NodeRegistry,
    now: float,
    *,
    heartbeat_timeout: float = 10.0,
) -> None:
    capabilities = NodeCapabilities(gpu=True, stream_capacity=10)
    for node_id in ("edge-a", "edge-b"):
        registry.register_node(
            node_id,
            site_id="site-a",
            version="1.0.0",
            capabilities=capabilities,
            now=now,
        )
        registry.heartbeat(node_id, now=now)


def _edge_node_loss_drill() -> dict[str, Any]:
    clock = _Clock(1000.0)
    registry = NodeRegistry(":memory:", clock=clock, heartbeat_timeout=10.0)
    leases = CameraLeaseManager(
        ":memory:",
        clock=clock,
        default_ttl=5.0,
        default_grace=2.0,
    )
    coordinator = OwnershipCoordinator(
        node_registry=registry,
        lease_manager=leases,
        clock=clock,
    )
    try:
        _register_pair(registry, 1000.0, heartbeat_timeout=10.0)
        initial_lease = leases.acquire_lease(
            "front_door", "site-a", "edge-a", now=1000.0
        )
        leases.acquire_lease("garage", "site-a", "edge-a", now=1000.0)
        # Edge A stops heartbeating. Edge B stays alive and reports at 1016.
        clock.now = 1016.0
        registry.heartbeat("edge-b", now=1016.0)
        edge_a_status = registry.get_status("edge-a", now=1016.0)
        edge_b_status = registry.get_status("edge-b", now=1016.0)
        interruptions = coordinator.check_node_failures(now=1016.0)
        reassigned = coordinator.reassign_expired_cameras(now=1016.0)
        unresolved = coordinator.list_interruptions(unresolved_only=True)
        migrations = coordinator.list_migrations()
        old_rejection_reason: str | None = None
        try:
            leases.validate_formal_write(
                "front_door",
                "edge-a",
                initial_lease.epoch,
                now=1016.0,
            )
        except FormalWriteRejectedError as err:
            old_rejection_reason = err.reason
        new_lease = leases.get_lease("garage", now=1016.0)
        new_write_ok = False
        if new_lease is not None:
            try:
                leases.validate_formal_write(
                    "garage", new_lease.node_id, new_lease.epoch, now=1016.0
                )
                new_write_ok = True
            except FormalWriteRejectedError:
                new_write_ok = False
    finally:
        coordinator.close()
        leases.close()
        registry.close()

    checks = {
        "dead_node_marked_unhealthy": edge_a_status is not None
        and not edge_a_status.healthy
        and edge_a_status.heartbeat_timed_out,
        "healthy_node_remains_eligible": edge_b_status is not None
        and edge_b_status.healthy,
        "interruptions_recorded": len(interruptions) == 2,
        "all_cameras_reassigned": len(reassigned) == 2
        and all(item.migrated and item.to_node_id == "edge-b" for item in reassigned),
        "no_unresolved_interruptions": len(unresolved) == 0,
        "migration_history_recorded": len(migrations) == 2,
        "old_owner_fenced": old_rejection_reason == "stale_epoch",
        "new_owner_authorized": new_write_ok,
    }
    return _drill_record(
        "edge_node_loss",
        [
            "register edge-a and edge-b in site-a",
            "grant camera leases to edge-a",
            "stop edge-a heartbeats while edge-b continues reporting",
            "detect unhealthy node and camera interruptions",
            "reassign expired cameras to healthy edge-b after grace",
            "verify edge-a writes are fenced and edge-b writes are accepted",
        ],
        {
            "dead_node": "edge-a",
            "healthy_node": "edge-b",
            "interruptions": [item.to_dict() for item in interruptions],
            "reassigned": [item.to_dict() for item in reassigned],
            "migration_count": len(migrations),
            "unresolved_interruptions": len(unresolved),
            "old_owner_rejection": old_rejection_reason,
            "new_owner": None if new_lease is None else new_lease.node_id,
            "new_owner_epoch": None if new_lease is None else new_lease.epoch,
            "new_write_authorized": new_write_ok,
        },
        checks,
        no_silent_data_loss=len(reassigned) == 2,
        duplicates_explainable=True,
        recovery_executable=True,
    )


def _network_partition_lease_expiry_drill() -> dict[str, Any]:
    clock = _Clock(2000.0)
    registry = NodeRegistry(":memory:", clock=clock, heartbeat_timeout=100.0)
    leases = CameraLeaseManager(
        ":memory:",
        clock=clock,
        default_ttl=5.0,
        default_grace=2.0,
    )
    coordinator = OwnershipCoordinator(
        node_registry=registry,
        lease_manager=leases,
        clock=clock,
    )
    try:
        _register_pair(registry, 2000.0)
        initial = leases.acquire_lease("front_door", "site-a", "edge-a", now=2000.0)
        clock.now = 2008.0
        expired_rejections: list[str] = []
        try:
            leases.validate_formal_write(
                "front_door", "edge-a", initial.epoch, now=2008.0
            )
        except FormalWriteRejectedError as err:
            expired_rejections.append(err.reason)
        interruptions = coordinator.check_node_failures(now=2008.0)
        reassigned = coordinator.reassign_expired_cameras(now=2008.0)
        final_lease = leases.get_lease("front_door", now=2008.0)
        stale_rejections: list[str] = []
        try:
            leases.validate_formal_write(
                "front_door", "edge-a", initial.epoch, now=2008.0
            )
        except FormalWriteRejectedError as err:
            stale_rejections.append(err.reason)
        new_write_ok = False
        if final_lease is not None:
            try:
                leases.validate_formal_write(
                    "front_door",
                    final_lease.node_id,
                    final_lease.epoch,
                    now=2008.0,
                )
                new_write_ok = True
            except FormalWriteRejectedError:
                new_write_ok = False
    finally:
        coordinator.close()
        leases.close()
        registry.close()

    checks = {
        "lease_expired_during_partition": expired_rejections == ["lease_expired"],
        "partition_interruption_recorded": len(interruptions) == 1
        and interruptions[0].reason == "lease_expired",
        "camera_reassigned_after_grace": len(reassigned) == 1
        and reassigned[0].migrated
        and reassigned[0].to_node_id == "edge-b"
        and reassigned[0].to_epoch == initial.epoch + 1,
        "stale_owner_fenced_after_reassignment": stale_rejections == ["stale_epoch"],
        "new_owner_write_accepted": new_write_ok,
    }
    return _drill_record(
        "network_partition_lease_expiry",
        [
            "grant edge-a a lease with a five second ttl and two second grace",
            "simulate a partition where edge-a is alive but cannot renew",
            "reject formal writes after lease expiry",
            "reassign after grace to edge-b with a new epoch",
            "verify the old edge-a epoch is fenced and edge-b writes succeed",
        ],
        {
            "camera_id": "front_door",
            "initial_epoch": initial.epoch,
            "grace_until": initial.grace_until,
            "expired_write_rejections": expired_rejections,
            "interruptions": [item.to_dict() for item in interruptions],
            "reassigned": [item.to_dict() for item in reassigned],
            "final_owner": None if final_lease is None else final_lease.node_id,
            "final_epoch": None if final_lease is None else final_lease.epoch,
            "stale_write_rejections": stale_rejections,
            "new_write_authorized": new_write_ok,
        },
        checks,
        no_silent_data_loss=len(reassigned) == 1,
        duplicates_explainable=True,
        recovery_executable=True,
    )


def _cordon_drain_drill() -> dict[str, Any]:
    clock = _Clock(3000.0)
    registry = NodeRegistry(":memory:", clock=clock, heartbeat_timeout=100.0)
    leases = CameraLeaseManager(
        ":memory:",
        clock=clock,
        default_ttl=30.0,
        default_grace=10.0,
    )
    demands = {
        camera_id: CameraDemand(camera_id=camera_id, site_id="site-a")
        for camera_id in ("front_door", "garage")
    }
    coordinator = OwnershipCoordinator(
        node_registry=registry,
        lease_manager=leases,
        demands=demands,
        clock=clock,
    )
    try:
        _register_pair(registry, 3000.0)
        leases.acquire_lease("front_door", "site-a", "edge-a", now=3000.0)
        leases.acquire_lease("garage", "site-a", "edge-a", now=3000.0)
        registry.set_cordoned("edge-a", True, now=3000.0)
        cordoned_status = registry.get_status("edge-a", now=3000.0)
        drain = coordinator.drain_node("edge-a", target_node_id="edge-b", now=3010.0)
        drain_status = coordinator.get_drain_status("edge-a", now=3010.0)
        migrations = coordinator.list_migrations()
        old_lease = leases.get_lease("front_door", now=3010.0)
        stale_reason: str | None = None
        if old_lease is not None:
            try:
                leases.validate_formal_write("front_door", "edge-a", 1, now=3010.0)
            except FormalWriteRejectedError as err:
                stale_reason = err.reason
        new_lease = leases.get_lease("garage", now=3010.0)
        new_write_ok = False
        if new_lease is not None:
            try:
                leases.validate_formal_write(
                    "garage", new_lease.node_id, new_lease.epoch, now=3010.0
                )
                new_write_ok = True
            except FormalWriteRejectedError:
                new_write_ok = False
    finally:
        coordinator.close()
        leases.close()
        registry.close()

    checks = {
        "node_cordoned": cordoned_status is not None
        and cordoned_status.cordoned
        and not cordoned_status.draining,
        "drain_completed": drain.completed
        and drain.migrated_cameras == ("front_door", "garage")
        and drain.unmigrated_cameras == (),
        "drain_status_consistent": drain_status.completed
        and drain_status.unmigrated_cameras == (),
        "migrations_use_target": len(migrations) == 2
        and all(
            item.outcome.value == "migrated"
            and item.from_node_id == "edge-a"
            and item.to_node_id == "edge-b"
            for item in migrations
        ),
        "old_epoch_fenced": stale_reason == "stale_epoch",
        "new_epoch_authorized": new_write_ok,
    }
    return _drill_record(
        "cordon_drain_migration",
        [
            "cordon edge-a and confirm it is no longer schedulable",
            "drain edge-a with target edge-b",
            "verify both cameras move to edge-b with new epochs",
            "verify the old edge-a epoch is rejected and edge-b writes succeed",
        ],
        {
            "drained_node": "edge-a",
            "target_node": "edge-b",
            "cordoned": cordoned_status is not None and cordoned_status.cordoned,
            "migrated_cameras": list(drain.migrated_cameras),
            "unmigrated_cameras": list(drain.unmigrated_cameras),
            "drain_completed": drain.completed,
            "migrations": [item.to_dict() for item in migrations],
            "old_epoch_rejection": stale_reason,
            "new_owner": None if new_lease is None else new_lease.node_id,
            "new_owner_epoch": None if new_lease is None else new_lease.epoch,
            "new_write_authorized": new_write_ok,
        },
        checks,
        no_silent_data_loss=len(migrations) == 2,
        duplicates_explainable=True,
        recovery_executable=True,
    )


def _vector_record(
    event_id: str,
    model: ModelVersion,
    embedding: tuple[float, ...],
) -> VectorRecord:
    return VectorRecord(
        event_id=event_id,
        site_id="site-a",
        camera_id="front_door",
        modality="thumbnail",
        model=model,
        embedding=embedding,
        event_time=1_700_000_000.0,
        label="person",
        attributes={"drill": True},
    )


def _query(model: ModelVersion) -> VectorQuery:
    return VectorQuery(
        embedding=(1.0, 0.0, 0.0),
        model=model,
        modalities=frozenset({"thumbnail"}),
        filters=VectorFilter(),
        limit=10,
    )


def _shadow_index_drill() -> dict[str, Any]:
    model_v1 = ModelVersion("embed", "v1", 3, "prep-1")
    model_v2 = ModelVersion("embed", "v2", 3, "prep-1")
    store = SqliteVectorStore(":memory:")
    manager = ShadowIndexManager(
        store,
        state_store=MemoryShadowIndexStateStore(),
        cleanup_delay_seconds=60.0,
    )
    try:
        generation_v1 = manager.create_shadow_generation(model_v1)
        manager.upsert([_vector_record("event-1", model_v1, (1.0, 0.0, 0.0))])
        validation_v1 = manager.validate_generation(
            generation_v1.generation_id,
            expected_event_ids={"event-1"},
            quality_score=0.95,
            min_quality_score=0.8,
        )
        switch_v1 = manager.activate(
            generation_v1.generation_id, now=100.0, cleanup_delay_seconds=60.0
        )
        generation_v2 = manager.create_shadow_generation(model_v2)
        dual_write = manager.dual_write(
            [
                _vector_record("event-2", model_v1, (0.9, 0.1, 0.0)),
                _vector_record("event-2", model_v2, (0.8, 0.2, 0.0)),
            ]
        )
        manager.upsert([_vector_record("event-3", model_v2, (0.7, 0.3, 0.0))])
        validation_v2 = manager.validate_generation(
            generation_v2.generation_id,
            expected_event_ids={"event-2", "event-3"},
            quality_score=0.9,
            min_quality_score=0.8,
        )
        switch_v2 = manager.activate(
            generation_v2.generation_id, now=200.0, cleanup_delay_seconds=60.0
        )
        active_v2 = manager.search_with_metadata(_query(model_v2))
        rollback = manager.rollback(now=300.0, cleanup_delay_seconds=60.0)
        active_v1 = manager.search_with_metadata(_query(model_v2))
        old_v2_cleanup = manager.cleanup_expired(now=360.0)
        v1_count_after_cleanup = store.count(model=model_v1)
        v2_count_after_cleanup = store.count(model=model_v2)
    finally:
        manager.close()
        store.close()

    checks = {
        "v1_validated_and_activated": validation_v1.passed
        and switch_v1.active_generation_id == generation_v1.generation_id,
        "v2_dual_write_and_backfill": dual_write.vector_count == 2
        and dual_write.event_ids == ("event-2",)
        and validation_v2.passed,
        "v2_activated": switch_v2.active_generation_id == generation_v2.generation_id
        and switch_v2.active_model == model_v2,
        "queries_switch_to_v2": active_v2.model == model_v2
        and {match.event_id for match in active_v2.result.matches}
        == {"event-2", "event-3"},
        "rollback_restores_v1_without_rewriting": rollback.rollback
        and rollback.active_generation_id == generation_v1.generation_id
        and active_v1.model == model_v1,
        "queries_return_after_rollback": {
            match.event_id for match in active_v1.result.matches
        }
        == {"event-1", "event-2"},
        "cleanup_only_removes_retired_v2": v1_count_after_cleanup == 2
        and v2_count_after_cleanup == 0
        and len(old_v2_cleanup.cleaned) == 1,
    }
    return _drill_record(
        "model_shadow_switch_and_rollback",
        [
            "create and validate shadow generation for model v1",
            "activate model v1",
            "create shadow generation for model v2 with dual writes and backfill",
            "validate model v2 coverage and quality",
            "atomically activate model v2 and verify queries use v2",
            "rollback to model v1 without rewriting vectors",
            "verify queries use v1 and delayed cleanup removes only retired v2",
        ],
        {
            "v1_generation": generation_v1.generation_id,
            "v2_generation": generation_v2.generation_id,
            "dual_write_vectors": dual_write.vector_count,
            "active_before_rollback": None
            if switch_v2.active_model is None
            else switch_v2.active_model.model_version,
            "active_after_rollback": None
            if rollback.active_model is None
            else rollback.active_model.model_version,
            "query_events_after_rollback": sorted(
                match.event_id for match in active_v1.result.matches
            ),
            "cleaned_generations": [
                entry.generation_id for entry in old_v2_cleanup.cleaned
            ],
            "v1_vectors_after_cleanup": v1_count_after_cleanup,
            "v2_vectors_after_cleanup": v2_count_after_cleanup,
        },
        checks,
        no_silent_data_loss=v1_count_after_cleanup == 2,
        duplicates_explainable=True,
        recovery_executable=rollback.rollback,
    )


def run_drills() -> dict[str, Any]:
    """Run all failure and migration drills and return a JSON-safe report."""
    started = time.perf_counter()
    drills = {
        "control_plane_loss": _control_plane_loss_drill(),
        "edge_node_loss": _edge_node_loss_drill(),
        "network_partition_lease_expiry": _network_partition_lease_expiry_drill(),
        "cordon_drain_migration": _cordon_drain_drill(),
        "model_shadow_switch_and_rollback": _shadow_index_drill(),
    }
    failed = [name for name, result in drills.items() if not result["passed"]]
    return {
        "report": "scale-resilience-drills",
        "version": 1,
        "drills": drills,
        "summary": {
            "passed": not failed,
            "drill_count": len(drills),
            "failed_drills": failed,
            "no_silent_data_loss": all(
                result["no_silent_data_loss"] for result in drills.values()
            ),
            "duplicates_explainable": all(
                result["duplicates_explainable"] for result in drills.values()
            ),
            "recovery_executable": all(
                result["recovery_executable"] for result in drills.values()
            ),
            "wall_seconds": round(time.perf_counter() - started, 6),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run scale failure and migration drills."
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Write the JSON report to this path instead of stdout.",
    )
    args = parser.parse_args(argv)
    report = run_drills()
    serialized = json.dumps(report, indent=2, sort_keys=True)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(serialized + "\n", encoding="utf-8")
    else:
        print(serialized)
    return 0 if report["summary"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
