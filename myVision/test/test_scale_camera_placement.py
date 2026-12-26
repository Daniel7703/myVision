"""Tests for camera placement config, affinity scheduling, and ownership."""

from __future__ import annotations

import unittest

from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.scale.config_state import ConfigState
from myVision.scale.desired_state import DesiredStateManager
from myVision.scale.leases import CameraLeaseManager, LeaseState
from myVision.scale.node_registry import NodeRegistry
from myVision.scale.ownership import (
    OwnershipCoordinator,
    PlacementApplyError,
    PlacementConflictError,
    PlacementLeaseConflictError,
    PlacementUnavailableError,
)
from myVision.scale.scheduler import (
    CameraDemand,
    CapacityAwareScheduler,
    NodeCandidate,
    NodeCapacity,
    NodeUsage,
    PlacementReason,
    resolve_camera_demand,
)


def camera(
    name: str, site: str | None = "site-a", placement: dict | None = None
) -> dict:
    data: dict = {
        "ffmpeg": {
            "inputs": [
                {
                    "path": f"rtsp://10.0.0.{abs(hash(name)) % 200 + 1}:554/video",
                    "roles": ["detect"],
                }
            ]
        },
        "detect": {"height": 720, "width": 1280, "fps": 5},
    }
    if site is not None:
        data["site"] = site
    if placement is not None:
        data["placement"] = placement
    return data


def config_data() -> dict:
    return {
        "mqtt": {"host": "mqtt"},
        "capacity_budget": {"reserved_ratio": 0.0, "max_cameras": 20},
        "sites": {"site-a": {"name": "Site A"}, "site-b": {"name": "Site B"}},
        "edge_nodes": {
            "edge-1": {
                "site": "site-a",
                "capabilities": ["gpu"],
                "capacity_budget": {"max_cameras": 4},
            },
            "edge-2": {
                "site": "site-a",
                "capabilities": ["gpu", "npu"],
                "capacity_budget": {"max_cameras": 4},
            },
            "edge-3": {
                "site": "site-b",
                "capabilities": ["npu"],
                "capacity_budget": {"max_cameras": 4},
            },
        },
        "cameras": {
            "front": camera("front", "site-a"),
            "garage": camera("garage", "site-a", {"required_node_id": "edge-1"}),
            "yard": camera("yard", "site-a", {"preferred_node_id": "edge-2"}),
            "back": camera("back", "site-b", {"required_node_id": "edge-3"}),
        },
    }


def make_candidate(
    node_id: str,
    *,
    site_id: str = "site-a",
    capabilities: frozenset[str] = frozenset({"gpu", "npu"}),
    healthy: bool = True,
    cordoned: bool = False,
    draining: bool = False,
    usage: NodeUsage | None = None,
    max_cameras: int = 10,
) -> NodeCandidate:
    return NodeCandidate(
        node_id=node_id,
        site_id=site_id,
        capabilities=capabilities,
        capacity=NodeCapacity(
            max_cameras=max_cameras,
            max_event_rate=100.0,
            max_embedding_rate=50.0,
            max_storage_bytes=1000,
            max_accelerator_slots=4,
            reserved_ratio=0.0,
        ),
        usage=usage or NodeUsage(),
        healthy=healthy,
        cordoned=cordoned,
        draining=draining,
    )


class TestPlacementConfigValidation(unittest.TestCase):
    def test_accepts_valid_placement_and_merges_demand_capabilities(self) -> None:
        data = config_data()
        data["cameras"]["front"]["placement"] = {
            "preferred_node_id": "edge-2",
            "required_capabilities": ["gpu"],
        }
        config = FrigateConfig(**data)
        placement = config.cameras["front"].placement
        self.assertIsNotNone(placement)
        self.assertEqual(placement.preferred_node_id, "edge-2")
        demand = resolve_camera_demand(
            "front",
            config.cameras["front"],
            required_capabilities=["npu"],
        )
        self.assertEqual(demand.required_capabilities, frozenset({"gpu", "npu"}))
        self.assertEqual(demand.preferred_node_id, "edge-2")

    def test_rejects_placement_without_site_or_cross_site_node(self) -> None:
        data = config_data()
        data["cameras"]["front"].pop("site")
        data["cameras"]["front"]["placement"] = {"required_node_id": "edge-1"}
        with self.assertRaises(ValidationError):
            FrigateConfig(**data)

        data = config_data()
        data["cameras"]["front"]["placement"] = {"required_node_id": "edge-3"}
        with self.assertRaises(ValidationError):
            FrigateConfig(**data)

    def test_rejects_conflicting_affinity_and_invalid_capabilities(self) -> None:
        data = config_data()
        data["cameras"]["front"]["placement"] = {
            "required_node_id": "edge-1",
            "preferred_node_id": "edge-2",
        }
        with self.assertRaises(ValidationError):
            FrigateConfig(**data)

        data = config_data()
        data["cameras"]["front"]["placement"] = {
            "required_capabilities": ["gpu", " "],
        }
        with self.assertRaises(ValidationError):
            FrigateConfig(**data)


class TestSchedulerAffinity(unittest.TestCase):
    def test_hard_affinity_never_falls_back(self) -> None:
        demand = CameraDemand(
            camera_id="garage",
            site_id="site-a",
            required_capabilities=frozenset({"gpu"}),
            required_node_id="edge-1",
        )
        scheduler = CapacityAwareScheduler(allow_degraded=True)
        candidates = [
            make_candidate("edge-1", usage=NodeUsage(cameras=10), max_cameras=10),
            make_candidate("edge-2"),
        ]
        decision = scheduler.select_node(demand, candidates)
        self.assertFalse(decision.accepted)
        self.assertIsNone(decision.node_id)
        self.assertEqual(decision.reason, PlacementReason.REQUIRED_NODE_UNAVAILABLE)
        self.assertEqual(decision.blocked_dimensions, ("cameras",))
        self.assertEqual(decision.required_node_id, "edge-1")
        self.assertFalse(decision.preferred_node_honored)

        missing = scheduler.select_node(demand, [make_candidate("edge-2")])
        self.assertEqual(missing.reason, PlacementReason.REQUIRED_NODE_UNAVAILABLE)
        self.assertEqual(missing.blocked_dimensions, ("required_node_missing",))

    def test_preferred_affinity_falls_back_and_reports_unhonored(self) -> None:
        demand = CameraDemand(
            camera_id="yard",
            site_id="site-a",
            preferred_node_id="edge-2",
        )
        scheduler = CapacityAwareScheduler()
        decision = scheduler.select_node(
            demand,
            [make_candidate("edge-1"), make_candidate("edge-2", draining=True)],
        )
        self.assertTrue(decision.accepted)
        self.assertEqual(decision.node_id, "edge-1")
        self.assertFalse(decision.preferred_node_honored)

        honored = scheduler.select_node(
            demand, [make_candidate("edge-1"), make_candidate("edge-2")]
        )
        self.assertTrue(honored.accepted)
        self.assertEqual(honored.node_id, "edge-2")
        self.assertTrue(honored.preferred_node_honored)

    def test_allow_degraded_does_not_bypass_cordon_or_hard_constraints(self) -> None:
        demand = CameraDemand(
            camera_id="front",
            site_id="site-a",
            required_capabilities=frozenset({"gpu"}),
        )
        scheduler = CapacityAwareScheduler(allow_degraded=True)
        decision = scheduler.select_node(
            demand,
            [
                make_candidate("edge-1", cordoned=True),
                make_candidate("edge-2", capabilities=frozenset({"npu"})),
            ],
        )
        self.assertFalse(decision.accepted)
        self.assertEqual(decision.reason, PlacementReason.NO_ELIGIBLE_NODE)


class TestOwnershipPlacement(unittest.TestCase):
    def setUp(self) -> None:
        self.now = [1000.0]
        self.config = FrigateConfig(**config_data())
        self.registry = NodeRegistry(
            ":memory:", clock=lambda: self.now[0], heartbeat_timeout=30.0
        )
        self.addCleanup(self.registry.close)
        self.leases = CameraLeaseManager(
            ":memory:",
            clock=lambda: self.now[0],
            default_ttl=30.0,
            default_grace=10.0,
        )
        self.addCleanup(self.leases.close)
        self.manager = DesiredStateManager(
            ":memory:",
            clock=lambda: self.now[0],
            node_registry=self.registry,
        )
        self.addCleanup(self.manager.close)
        self.config_state = ConfigState(self.config, clock=lambda: self.now[0])
        self.coordinator = OwnershipCoordinator(
            node_registry=self.registry,
            lease_manager=self.leases,
            config=self.config,
            desired_state_manager=self.manager,
            config_state=self.config_state,
            clock=lambda: self.now[0],
        )
        self.addCleanup(self.coordinator.close)
        for node_id, site_id, caps in (
            ("edge-1", "site-a", ["gpu"]),
            ("edge-2", "site-a", ["gpu", "npu"]),
            ("edge-3", "site-b", ["npu"]),
        ):
            self.registry.register_node(
                node_id,
                site_id=site_id,
                version="1.0.0",
                capabilities=caps,
                now=self.now[0],
            )

    def test_assign_idempotent_conflict_migrate_release_and_desired_state(self) -> None:
        assigned = self.coordinator.assign_camera("front", target_node_id="edge-1")
        self.assertTrue(assigned.created)
        self.assertEqual(assigned.node_id, "edge-1")
        self.assertEqual(assigned.epoch, 1)
        payload = self.manager.get_desired_state("edge-1")
        self.assertIsNotNone(payload)
        self.assertEqual([c["camera_id"] for c in payload["cameras"]], ["front"])
        self.assertEqual(
            [a["camera_id"] for a in payload["camera_allocations"]], ["front"]
        )

        repeat = self.coordinator.assign_camera("front", target_node_id="edge-1")
        self.assertFalse(repeat.created)
        self.assertEqual(repeat.epoch, 1)

        with self.assertRaises(PlacementConflictError):
            self.coordinator.assign_camera("front", target_node_id="edge-2")

        migrated = self.coordinator.migrate_camera("front", target_node_id="edge-2")
        self.assertTrue(migrated.migrated)
        self.assertEqual(migrated.to_epoch, 2)
        source_payload = self.manager.get_desired_state("edge-1")
        target_payload = self.manager.get_desired_state("edge-2")
        self.assertEqual(source_payload["cameras"], [])
        self.assertEqual(source_payload["camera_allocations"], [])
        self.assertEqual([c["camera_id"] for c in target_payload["cameras"]], ["front"])

        with self.assertRaises(PlacementLeaseConflictError):
            self.coordinator.release_camera("front", expected_epoch=1)
        released = self.coordinator.release_camera("front", expected_epoch=2)
        self.assertEqual(released.state, LeaseState.RELEASED)
        after_release = self.manager.get_desired_state("edge-2")
        self.assertEqual(after_release["cameras"], [])
        self.assertEqual(after_release["camera_allocations"], [])
        self.assertEqual(self.coordinator.reassign_expired_cameras(), [])

    def test_heartbeat_renewal_extends_active_leases_without_reviving_expired(
        self,
    ) -> None:
        self.coordinator.assign_camera("front", target_node_id="edge-1")
        self.coordinator.assign_camera("yard", target_node_id="edge-2")

        self.now[0] = 1020.0
        renewed = self.coordinator.renew_node_leases("edge-1")
        self.assertEqual([lease.camera_id for lease in renewed], ["front"])
        front = self.leases.get_lease("front", now=self.now[0])
        self.assertEqual(front.state, LeaseState.ACTIVE)
        self.assertEqual(front.epoch, 1)
        self.assertEqual(front.expires_at, 1050.0)
        yard = self.leases.get_lease("yard", now=self.now[0])
        self.assertEqual(yard.expires_at, 1030.0)

        self.now[0] = 1051.0
        self.assertEqual(self.coordinator.renew_node_leases("edge-1"), [])
        expired = self.leases.get_lease("front", now=self.now[0])
        self.assertEqual(expired.state, LeaseState.EXPIRED)
        self.assertEqual(expired.expires_at, 1050.0)

    def test_reacquire_expired_node_leases_recovers_same_node_ownership(
        self,
    ) -> None:
        self.coordinator.assign_camera("front", target_node_id="edge-1")
        self.now[0] = 1060.0
        self.registry.heartbeat("edge-1", now=self.now[0])
        self.assertEqual(self.coordinator.renew_node_leases("edge-1"), [])

        reacquired = self.coordinator.reacquire_expired_node_leases("edge-1")
        self.assertEqual([result.camera_id for result in reacquired], ["front"])
        self.assertEqual(reacquired[0].node_id, "edge-1")
        self.assertEqual(reacquired[0].epoch, 2)
        lease = self.leases.get_lease("front", now=self.now[0])
        self.assertEqual(lease.state, LeaseState.ACTIVE)
        self.assertEqual(lease.epoch, 2)
        payload = self.manager.get_desired_state("edge-1")
        self.assertEqual([c["camera_id"] for c in payload["cameras"]], ["front"])

    def test_hard_affinity_rejection_does_not_bypass_with_degraded(self) -> None:
        self.registry.unregister("edge-1")
        with self.assertRaises(PlacementUnavailableError) as caught:
            self.coordinator.assign_camera("garage", allow_degraded=True)
        self.assertEqual(
            caught.exception.to_dict()["reason"], "required_node_unavailable"
        )
        self.assertIsNone(self.leases.get_lease("garage", now=self.now[0]))
        self.assertTrue(
            self.manager.get_desired_state("edge-1") is None
            or self.manager.get_desired_state("edge-1")["cameras"] == []
        )

    def test_apply_failure_rolls_back_desired_state_and_lease(self) -> None:
        self.coordinator._target_prepare = lambda node_id, camera_id, state: (
            _ for _ in ()
        ).throw(RuntimeError("prepare exploded"))
        with self.assertRaises(PlacementApplyError):
            self.coordinator.assign_camera("front", target_node_id="edge-1")
        self.assertIsNone(self.leases.get_lease("front", now=self.now[0]))
        payload = self.manager.get_desired_state("edge-1")
        self.assertTrue(payload is None or payload["cameras"] == [])


if __name__ == "__main__":
    unittest.main()
