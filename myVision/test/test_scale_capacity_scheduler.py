"""Unit tests for the capacity-aware node scheduler."""

from __future__ import annotations

import copy
import unittest

from myVision.config import FrigateConfig
from myVision.config.scale import CapacityBudgetConfig
from myVision.scale.scheduler import (
    UNLIMITED_MAX_ACCELERATOR_SLOTS,
    UNLIMITED_MAX_CAMERAS,
    UNLIMITED_MAX_EMBEDDING_RATE,
    UNLIMITED_MAX_EVENT_RATE,
    UNLIMITED_MAX_STORAGE_BYTES,
    CameraDemand,
    CapacityAwareScheduler,
    FirstFitNodeScheduler,
    NodeCandidate,
    NodeCapacity,
    NodeUsage,
    PlacementDecision,
    PlacementReason,
    budget_to_node_capacity,
    build_node_candidates,
    capacity_violations,
    headroom_violations,
    node_has_capacity,
    node_within_hard_capacity,
)


def make_capacity(
    *,
    max_cameras: int = 10,
    max_event_rate: float = 100.0,
    max_embedding_rate: float = 50.0,
    max_storage_bytes: int = 1000,
    max_accelerator_slots: int = 4,
    reserved_ratio: float = 0.3,
) -> NodeCapacity:
    return NodeCapacity(
        max_cameras=max_cameras,
        max_event_rate=max_event_rate,
        max_embedding_rate=max_embedding_rate,
        max_storage_bytes=max_storage_bytes,
        max_accelerator_slots=max_accelerator_slots,
        reserved_ratio=reserved_ratio,
    )


def make_candidate(
    node_id: str = "edge-a",
    *,
    site_id: str | None = "site-a",
    capabilities: frozenset[str] = frozenset({"gpu"}),
    capacity: NodeCapacity | None = None,
    usage: NodeUsage | None = None,
    healthy: bool = True,
    cordoned: bool = False,
    draining: bool = False,
    degraded_reasons: tuple[str, ...] = (),
) -> NodeCandidate:
    return NodeCandidate(
        node_id=node_id,
        site_id=site_id,
        capabilities=capabilities,
        capacity=make_capacity() if capacity is None else capacity,
        usage=NodeUsage() if usage is None else usage,
        healthy=healthy,
        cordoned=cordoned,
        draining=draining,
        degraded_reasons=degraded_reasons,
    )


def make_demand(
    *,
    camera_id: str = "front_door",
    site_id: str = "site-a",
    required_capabilities: frozenset[str] = frozenset({"gpu"}),
    camera_slots: int = 1,
    event_rate: float = 0.0,
    embedding_rate: float = 0.0,
    storage_bytes: int = 0,
    accelerator_slots: int = 0,
) -> CameraDemand:
    return CameraDemand(
        camera_id=camera_id,
        site_id=site_id,
        required_capabilities=required_capabilities,
        camera_slots=camera_slots,
        event_rate=event_rate,
        embedding_rate=embedding_rate,
        storage_bytes=storage_bytes,
        accelerator_slots=accelerator_slots,
    )


def build_config_data() -> dict:
    return {
        "mqtt": {"host": "mqtt"},
        "deployment": {"mode": "all-in-one"},
        "capacity_budget": {
            "max_cameras": 70,
            "max_event_rate": 200,
            "max_embedding_rate": 100,
            "max_storage_bytes": 1000,
            "max_accelerator_slots": 4,
            "reserved_ratio": 0.3,
        },
        "sites": {
            "site-a": {
                "name": "Site A",
                "capacity_budget": {
                    "max_cameras": 120,
                    "max_embedding_rate": 150,
                },
            },
            "site-b": {"name": "Site B"},
        },
        "edge_nodes": {
            "edge-a": {
                "site": "site-a",
                "capabilities": ["gpu"],
                "capacity_budget": {
                    "max_cameras": 60,
                    "reserved_ratio": 0.2,
                },
            },
            "edge-b": {"site": "site-b", "capabilities": ["npu"]},
        },
        "cameras": {
            "front_door": {
                "site": "site-a",
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 720, "width": 1280, "fps": 5},
            }
        },
    }


class TestCapacityAwareScheduler(unittest.TestCase):
    def test_full_load_rejected_strictly_and_headroom_boundary(self) -> None:
        demand = make_demand()
        strict = CapacityAwareScheduler()
        degraded_allowed = CapacityAwareScheduler(allow_degraded=True)

        headroom_full = make_candidate(usage=NodeUsage(cameras=7))
        rejected = strict.select_node(demand, [headroom_full])
        self.assertFalse(rejected.accepted)
        self.assertIsNone(rejected.node_id)
        self.assertEqual(rejected.reason, PlacementReason.CAPACITY_EXCEEDED)
        self.assertFalse(rejected.degraded)
        self.assertEqual(rejected.blocked_dimensions, ("cameras",))
        self.assertIn("camera_capacity_headroom_exceeded", rejected.degraded_reasons)

        # Exactly at the usable boundary (10 * 0.7) is accepted.
        boundary = make_candidate(usage=NodeUsage(cameras=6))
        accepted = strict.select_node(demand, [boundary])
        self.assertTrue(accepted.accepted)
        self.assertEqual(accepted.node_id, "edge-a")
        self.assertEqual(accepted.reason, PlacementReason.ACCEPTED)
        self.assertFalse(accepted.degraded)
        self.assertTrue(node_has_capacity(boundary, demand))

        # Hard capacity violations are rejected even with degradation enabled.
        hard_full = make_candidate(usage=NodeUsage(cameras=10))
        hard_rejected = degraded_allowed.select_node(demand, [hard_full])
        self.assertFalse(hard_rejected.accepted)
        self.assertEqual(hard_rejected.reason, PlacementReason.CAPACITY_EXCEEDED)
        self.assertEqual(hard_rejected.blocked_dimensions, ("cameras",))
        self.assertEqual(hard_rejected.degraded_reasons, ())
        self.assertFalse(node_within_hard_capacity(hard_full, demand))
        self.assertEqual(
            capacity_violations(hard_full.capacity, hard_full.usage, demand),
            ("cameras",),
        )
        self.assertEqual(
            headroom_violations(headroom_full.capacity, headroom_full.usage, demand),
            ("cameras",),
        )

        zero_capacity = make_candidate(capacity=make_capacity(max_cameras=0))
        zero_rejected = degraded_allowed.select_node(demand, [zero_capacity])
        self.assertFalse(zero_rejected.accepted)
        self.assertEqual(zero_rejected.blocked_dimensions, ("cameras",))

        no_candidates = strict.select_node(demand, [])
        self.assertEqual(
            no_candidates,
            PlacementDecision(False, None, PlacementReason.NO_CANDIDATES),
        )

    def test_scale_out_assigns_empty_or_least_loaded_node(self) -> None:
        scheduler = CapacityAwareScheduler()
        demand = make_demand()

        full_node = make_candidate("edge-a", usage=NodeUsage(cameras=7))
        new_node = make_candidate("edge-b")
        scale_out = scheduler.select_node(demand, [full_node, new_node])
        self.assertTrue(scale_out.accepted)
        self.assertEqual(scale_out.node_id, "edge-b")
        self.assertFalse(scale_out.degraded)

        busy_node = make_candidate("edge-a", usage=NodeUsage(cameras=6))
        idle_node = make_candidate("edge-b", usage=NodeUsage(cameras=0))
        spread = scheduler.select_node(demand, [busy_node, idle_node])
        self.assertTrue(spread.accepted)
        self.assertEqual(spread.node_id, "edge-b")

        idle_tie_b = make_candidate("edge-b")
        idle_tie_c = make_candidate("edge-c")
        tie = scheduler.select_node(demand, [idle_tie_c, idle_tie_b])
        self.assertEqual(tie.node_id, "edge-b")

        # The reference first-fit scheduler keeps deterministic node_id order.
        first_fit = FirstFitNodeScheduler()
        decision = first_fit.select_node(demand, [full_node, new_node])
        self.assertEqual(decision, PlacementDecision(True, "edge-b"))

    def test_site_affinity_eligibility_and_site_budgets(self) -> None:
        scheduler = CapacityAwareScheduler()
        demand = make_demand(site_id="site-a")
        wrong_site = make_candidate("edge-b", site_id="site-b")
        no_eligible = scheduler.select_node(demand, [wrong_site])
        self.assertFalse(no_eligible.accepted)
        self.assertEqual(no_eligible.reason, PlacementReason.NO_ELIGIBLE_NODE)

        site_a_node = make_candidate("edge-a", site_id="site-a")
        accepted = scheduler.select_node(demand, [wrong_site, site_a_node])
        self.assertTrue(accepted.accepted)
        self.assertEqual(accepted.node_id, "edge-a")

        for flagged in (
            make_candidate("edge-a", healthy=False),
            make_candidate("edge-a", cordoned=True),
            make_candidate("edge-a", draining=True),
            make_candidate(
                "edge-a",
                capabilities=frozenset({"npu"}),
            ),
        ):
            with self.subTest(candidate=flagged):
                rejected = scheduler.select_node(demand, [flagged])
                self.assertFalse(rejected.accepted)
                self.assertEqual(rejected.reason, PlacementReason.NO_ELIGIBLE_NODE)

        site_budget = make_capacity(max_cameras=10, reserved_ratio=0.3)
        site_scheduler = CapacityAwareScheduler(site_budgets={"site-a": site_budget})
        node_one = make_candidate(
            "edge-a1", site_id="site-a", usage=NodeUsage(cameras=4)
        )
        node_two = make_candidate(
            "edge-a2", site_id="site-a", usage=NodeUsage(cameras=3)
        )
        # Aggregate 7 + 1 exceeds the site headroom (7) but not hard limit (10).
        rejected_site_headroom = site_scheduler.select_node(
            demand, [node_one, node_two]
        )
        self.assertFalse(rejected_site_headroom.accepted)
        self.assertEqual(
            rejected_site_headroom.reason, PlacementReason.CAPACITY_EXCEEDED
        )
        self.assertIn(
            "site_camera_capacity_headroom_exceeded",
            rejected_site_headroom.degraded_reasons,
        )
        self.assertEqual(rejected_site_headroom.blocked_dimensions, ("cameras",))

        degraded_site_scheduler = CapacityAwareScheduler(
            allow_degraded=True,
            site_budgets={"site-a": site_budget},
        )
        degraded_site = degraded_site_scheduler.select_node(
            demand, [node_one, node_two]
        )
        self.assertTrue(degraded_site.accepted)
        self.assertTrue(degraded_site.degraded)
        self.assertIn(
            "site_camera_capacity_headroom_exceeded", degraded_site.degraded_reasons
        )
        self.assertEqual(degraded_site.node_id, "edge-a2")

        # Hard site budget overcommit is always rejected, even when degradation
        # is allowed.
        node_full_one = make_candidate(
            "edge-a1", site_id="site-a", usage=NodeUsage(cameras=6)
        )
        node_full_two = make_candidate(
            "edge-a2", site_id="site-a", usage=NodeUsage(cameras=4)
        )
        site_full = degraded_site_scheduler.select_node(
            demand, [node_full_one, node_full_two]
        )
        self.assertFalse(site_full.accepted)
        self.assertEqual(site_full.reason, PlacementReason.SITE_CAPACITY_EXCEEDED)
        self.assertEqual(site_full.blocked_dimensions, ("cameras",))
        self.assertIsNone(site_full.node_id)

        # Aggregate site usage includes non-eligible nodes in the same site.
        cordoned_heavy = make_candidate(
            "edge-a2",
            site_id="site-a",
            usage=NodeUsage(cameras=7),
            cordoned=True,
        )
        idle_site_node = make_candidate("edge-a1", site_id="site-a")
        aggregate_headroom = site_scheduler.select_node(
            demand, [idle_site_node, cordoned_heavy]
        )
        self.assertFalse(aggregate_headroom.accepted)
        self.assertEqual(aggregate_headroom.reason, PlacementReason.CAPACITY_EXCEEDED)

    def test_degradation_markers_and_storage_pressure(self) -> None:
        storage_demand = make_demand(storage_bytes=100)
        storage_pressure_node = make_candidate(usage=NodeUsage(storage_bytes=650))
        strict = CapacityAwareScheduler()
        rejected = strict.select_node(storage_demand, [storage_pressure_node])
        self.assertFalse(rejected.accepted)
        self.assertEqual(rejected.reason, PlacementReason.CAPACITY_EXCEEDED)
        self.assertEqual(rejected.blocked_dimensions, ("storage_bytes",))
        self.assertIn("storage_pressure", rejected.degraded_reasons)

        degrading = CapacityAwareScheduler(allow_degraded=True)
        degraded = degrading.select_node(storage_demand, [storage_pressure_node])
        self.assertTrue(degraded.accepted)
        self.assertEqual(degraded.node_id, "edge-a")
        self.assertTrue(degraded.degraded)
        self.assertIn("storage_pressure", degraded.degraded_reasons)

        # Normal candidates are always preferred over degraded candidates.
        preferred = degrading.select_node(
            make_demand(),
            [
                make_candidate("edge-a", usage=NodeUsage(cameras=7)),
                make_candidate("edge-b"),
            ],
        )
        self.assertTrue(preferred.accepted)
        self.assertEqual(preferred.node_id, "edge-b")
        self.assertFalse(preferred.degraded)

        flagged_degraded = make_candidate(
            "edge-b",
            degraded_reasons=("disk_smart_warning",),
        )
        flagged_strict = strict.select_node(make_demand(), [flagged_degraded])
        self.assertFalse(flagged_strict.accepted)
        self.assertEqual(flagged_strict.reason, PlacementReason.CAPACITY_EXCEEDED)
        self.assertEqual(flagged_strict.degraded_reasons, ("disk_smart_warning",))
        flagged_accepted = degrading.select_node(make_demand(), [flagged_degraded])
        self.assertTrue(flagged_accepted.accepted)
        self.assertTrue(flagged_accepted.degraded)
        self.assertEqual(flagged_accepted.degraded_reasons, ("disk_smart_warning",))

    def test_build_candidates_from_config_and_budget_helpers(self) -> None:
        config = FrigateConfig(**copy.deepcopy(build_config_data()))
        candidates = build_node_candidates(
            config,
            usages={"edge-a": NodeUsage(cameras=5)},
        )
        self.assertEqual([c.node_id for c in candidates], ["edge-a", "edge-b"])
        edge_a, edge_b = candidates
        self.assertEqual(edge_a.site_id, "site-a")
        self.assertEqual(edge_a.capabilities, frozenset({"gpu"}))
        self.assertEqual(edge_a.usage, NodeUsage(cameras=5))
        self.assertEqual(edge_a.capacity.max_cameras, 60)
        self.assertEqual(edge_a.capacity.max_event_rate, 200.0)
        self.assertEqual(edge_a.capacity.max_embedding_rate, 150.0)
        self.assertEqual(edge_a.capacity.max_storage_bytes, 1000)
        self.assertEqual(edge_a.capacity.max_accelerator_slots, 4)
        self.assertAlmostEqual(edge_a.capacity.reserved_ratio, 0.2)
        self.assertEqual(edge_b.site_id, "site-b")
        self.assertEqual(edge_b.capabilities, frozenset({"npu"}))
        self.assertEqual(edge_b.capacity.max_cameras, 70)
        self.assertEqual(edge_b.capacity.max_embedding_rate, 100.0)
        self.assertAlmostEqual(edge_b.capacity.reserved_ratio, 0.3)

        unlimited = budget_to_node_capacity({})
        self.assertEqual(unlimited.max_cameras, UNLIMITED_MAX_CAMERAS)
        self.assertEqual(unlimited.max_event_rate, UNLIMITED_MAX_EVENT_RATE)
        self.assertEqual(unlimited.max_embedding_rate, UNLIMITED_MAX_EMBEDDING_RATE)
        self.assertEqual(unlimited.max_storage_bytes, UNLIMITED_MAX_STORAGE_BYTES)
        self.assertEqual(
            unlimited.max_accelerator_slots, UNLIMITED_MAX_ACCELERATOR_SLOTS
        )
        self.assertAlmostEqual(unlimited.reserved_ratio, 0.3)

        from_config_model = budget_to_node_capacity(
            CapacityBudgetConfig(max_cameras=5, reserved_ratio=0.25)
        )
        self.assertEqual(from_config_model.max_cameras, 5)
        self.assertAlmostEqual(from_config_model.reserved_ratio, 0.25)
        self.assertEqual(
            from_config_model.max_storage_bytes, UNLIMITED_MAX_STORAGE_BYTES
        )
        merged = budget_to_node_capacity(
            {"max_cameras": 15},
            base=CapacityBudgetConfig(max_cameras=5, reserved_ratio=0.25),
        )
        self.assertEqual(merged.max_cameras, 15)
        self.assertAlmostEqual(merged.reserved_ratio, 0.25)

        minimal_data = copy.deepcopy(build_config_data())
        minimal_data["capacity_budget"] = {}
        for site_data in minimal_data["sites"].values():
            site_data.pop("capacity_budget", None)
        for node_data in minimal_data["edge_nodes"].values():
            node_data.pop("capacity_budget", None)
        minimal_config = FrigateConfig(**minimal_data)
        minimal_candidates = build_node_candidates(minimal_config)
        self.assertEqual([c.node_id for c in minimal_candidates], ["edge-a", "edge-b"])
        minimal = minimal_candidates[0]
        self.assertEqual(minimal.capacity.max_cameras, UNLIMITED_MAX_CAMERAS)
        self.assertEqual(
            minimal.capacity.max_storage_bytes, UNLIMITED_MAX_STORAGE_BYTES
        )
        self.assertAlmostEqual(minimal.capacity.reserved_ratio, 0.3)

        with self.assertRaises(ValueError):
            budget_to_node_capacity({"max_cameras": -1})
        with self.assertRaises(ValueError):
            budget_to_node_capacity({"max_cameras": 1.5})
        with self.assertRaises(ValueError):
            budget_to_node_capacity({"reserved_ratio": 1.0})
        with self.assertRaises(ValueError):
            budget_to_node_capacity({"max_cameras": "5"})
        with self.assertRaises(ValueError):
            budget_to_node_capacity(object())
        with self.assertRaises(ValueError):
            CapacityAwareScheduler(site_budgets={"": make_capacity()})
        with self.assertRaises(TypeError):
            CapacityAwareScheduler(site_budgets={"site-a": object()})  # type: ignore[dict-item]


if __name__ == "__main__":
    unittest.main()
