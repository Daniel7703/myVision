"""Tests for scale ownership coordinator runtime node unregister protection."""

from __future__ import annotations

import unittest

from myVision.scale.leases import CameraLeaseManager
from myVision.scale.node_registry import NodeNotFoundError, NodeRegistry
from myVision.scale.ownership import (
    InvalidOwnershipError,
    NodeInUseError,
    OwnershipClosedError,
    OwnershipCoordinator,
)


class TestOwnershipUnregisterNode(unittest.TestCase):
    def setUp(self) -> None:
        self.now = [1000.0]
        self.registry = NodeRegistry(
            ":memory:",
            clock=lambda: self.now[0],
            heartbeat_timeout=30.0,
        )
        self.addCleanup(self.registry.close)
        self.leases = CameraLeaseManager(
            ":memory:",
            clock=lambda: self.now[0],
            default_ttl=30.0,
            default_grace=10.0,
        )
        self.addCleanup(self.leases.close)
        self.coordinator = OwnershipCoordinator(
            node_registry=self.registry,
            lease_manager=self.leases,
            clock=lambda: self.now[0],
        )
        self.addCleanup(self.coordinator.close)
        self.registry.register_node("edge-a", site_id="site-a", now=self.now[0])
        self.registry.register_node("edge-b", site_id="site-a", now=self.now[0])

    def test_unregister_idle_node_removes_registration(self) -> None:
        removed = self.coordinator.unregister_node("edge-a")
        self.assertEqual(removed.node_id, "edge-a")
        self.assertIsNone(self.registry.get("edge-a"))
        self.assertEqual(
            [record.node_id for record in self.registry.list_records()],
            ["edge-b"],
        )

    def test_unregister_rejects_active_leases_until_released(self) -> None:
        lease = self.leases.acquire_lease(
            "front_door", "site-a", "edge-a", now=self.now[0]
        )
        with self.assertRaises(NodeInUseError) as caught:
            self.coordinator.unregister_node("edge-a")
        self.assertFalse(caught.exception.draining)
        self.assertEqual(caught.exception.active_cameras, ("front_door",))
        self.assertIsNotNone(self.registry.get("edge-a"))

        self.leases.release_lease("front_door", "edge-a", lease.epoch, now=self.now[0])
        removed = self.coordinator.unregister_node("edge-a")
        self.assertEqual(removed.node_id, "edge-a")
        self.assertIsNone(self.registry.get("edge-a"))

    def test_unregister_rejects_draining_node_until_cancelled(self) -> None:
        self.registry.set_draining("edge-a", True, now=self.now[0])
        with self.assertRaises(NodeInUseError) as caught:
            self.coordinator.unregister_node("edge-a")
        self.assertTrue(caught.exception.draining)
        self.assertEqual(caught.exception.active_cameras, ())
        self.assertIsNotNone(self.registry.get("edge-a"))

        self.registry.set_draining("edge-a", False, now=self.now[0])
        removed = self.coordinator.unregister_node("edge-a")
        self.assertEqual(removed.node_id, "edge-a")

    def test_unregister_ignores_expired_leases_and_reports_sorted_cameras(
        self,
    ) -> None:
        self.leases.acquire_lease(
            "garage", "site-a", "edge-a", now=self.now[0], ttl_seconds=5.0
        )
        self.leases.acquire_lease(
            "front_door", "site-a", "edge-a", now=self.now[0], ttl_seconds=5.0
        )
        with self.assertRaises(NodeInUseError) as caught:
            self.coordinator.unregister_node("edge-a")
        self.assertEqual(caught.exception.active_cameras, ("front_door", "garage"))

        self.now[0] = 1010.0
        removed = self.coordinator.unregister_node("edge-a")
        self.assertEqual(removed.node_id, "edge-a")

    def test_unregister_validates_identity_and_coordinator_state(self) -> None:
        with self.assertRaises(NodeNotFoundError):
            self.coordinator.unregister_node("missing")
        with self.assertRaises(InvalidOwnershipError):
            self.coordinator.unregister_node("bad node")
        self.coordinator.close()
        with self.assertRaises(OwnershipClosedError):
            self.coordinator.unregister_node("edge-a")


if __name__ == "__main__":
    unittest.main()
