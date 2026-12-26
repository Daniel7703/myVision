"""Tests for node capacity runtime status, backpressure, and drop counters."""

from __future__ import annotations

import threading
import time
import unittest

from myVision.config import FrigateConfig
from myVision.scale.embedding_pool import (
    EmbeddingLane,
    EmbeddingPoolBusyError,
    EmbeddingTask,
    EmbeddingWorkerPool,
)
from myVision.scale.node_registry import (
    InvalidNodeRegistrationError,
    NodeHealthState,
    NodeRegistry,
)
from myVision.scale.scheduler import (
    CameraDemand,
    CapacityAwareScheduler,
    PlacementReason,
    build_node_candidates,
)


class TestNodeRuntimeBackpressure(unittest.TestCase):
    def _config(self) -> FrigateConfig:
        return FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "capacity_budget": {
                    "max_cameras": 4,
                    "reserved_ratio": 0.3,
                },
                "sites": {"site-a": {"name": "Site A"}},
                "edge_nodes": {
                    "edge-a": {
                        "site": "site-a",
                        "capabilities": ["gpu"],
                        "capacity_budget": {"max_cameras": 2},
                    }
                },
                "cameras": {
                    "front": {
                        "site": "site-a",
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect"],
                                }
                            ]
                        },
                        "detect": {"height": 720, "width": 1280, "fps": 5},
                    }
                },
            }
        )

    def test_registry_runtime_status_storage_degrade_and_persistence(self) -> None:
        now = [100.0]
        registry = NodeRegistry(":memory:", clock=lambda: now[0], heartbeat_timeout=10)
        self.addCleanup(registry.close)
        registry.register_node(
            "edge-a",
            site_id="site-a",
            capabilities={"gpu": True},
            now=now[0],
        )
        registry.heartbeat(
            "edge-a",
            now=now[0],
            runtime_status={
                "degraded_reasons": ["embedding_backlog"],
                "backpressure": {
                    "state": "backpressure",
                    "embedding": {"pending_tasks": 8},
                },
                "drop_counters": {
                    "embedding_backpressure": 2,
                    "outbox_dropped": 1,
                },
                "disk_free_bytes": 100,
                "storage_headroom_bytes": 500,
            },
        )
        status = registry.require_status("edge-a")
        self.assertTrue(status.healthy)
        self.assertTrue(status.degraded)
        self.assertEqual(status.state, NodeHealthState.DEGRADED)
        self.assertEqual(
            status.degraded_reasons,
            ("embedding_backlog", "storage_pressure"),
        )
        self.assertEqual(status.drop_counters["embedding_backpressure"], 2)
        self.assertEqual(status.backpressure["embedding"]["pending_tasks"], 8)
        self.assertEqual(status.disk_free_bytes, 100)
        serialized = status.to_dict()
        self.assertEqual(serialized["state"], "degraded")
        self.assertTrue(serialized["degraded"])
        self.assertEqual(serialized["storage_headroom_bytes"], 500)
        self.assertEqual(serialized["drop_counters"]["outbox_dropped"], 1)

        registry.heartbeat("edge-a", now=105.0, runtime_status={})
        recovered = registry.require_status("edge-a")
        self.assertFalse(recovered.degraded)
        self.assertEqual(recovered.state, NodeHealthState.HEALTHY)

        with self.assertRaises(InvalidNodeRegistrationError):
            registry.heartbeat("edge-a", runtime_status={"drop_counters": {"bad": -1}})
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.heartbeat("edge-a", runtime_status={"degraded_reasons": "bad"})

    def test_degraded_candidate_rejected_strictly_and_accepted_when_allowed(
        self,
    ) -> None:
        now = [100.0]
        config = self._config()
        registry = NodeRegistry(":memory:", clock=lambda: now[0], heartbeat_timeout=10)
        self.addCleanup(registry.close)
        registry.register_node(
            "edge-a", site_id="site-a", capabilities={"gpu": True}, now=now[0]
        )
        registry.heartbeat(
            "edge-a",
            now=now[0],
            runtime_status={
                "degraded_reasons": ["embedding_backlog"],
                "backpressure": {"state": "backpressure"},
                "drop_counters": {"embedding_backpressure": 3},
            },
        )
        candidates = build_node_candidates(config, node_registry=registry)
        self.assertEqual(candidates[0].degraded_reasons, ("embedding_backlog",))
        demand = CameraDemand(
            camera_id="front",
            site_id="site-a",
            required_capabilities=frozenset({"gpu"}),
        )
        strict = CapacityAwareScheduler(allow_degraded=False).select_node(
            demand, candidates
        )
        self.assertFalse(strict.accepted)
        self.assertEqual(strict.reason, PlacementReason.CAPACITY_EXCEEDED)
        self.assertIn("embedding_backlog", strict.degraded_reasons)

        relaxed = CapacityAwareScheduler(allow_degraded=True).select_node(
            demand, candidates
        )
        self.assertTrue(relaxed.accepted)
        self.assertTrue(relaxed.degraded)
        self.assertIn("embedding_backlog", relaxed.degraded_reasons)

    def test_embedding_backpressure_rejections_and_drop_counters(self) -> None:
        release = threading.Event()
        started = threading.Event()

        def handler(tasks):
            started.set()
            release.wait(timeout=5)
            return [None for _ in tasks]

        pool = EmbeddingWorkerPool(
            handler,
            background_workers=1,
            interactive_workers=1,
            max_pending_tasks=1,
            batch_window=0.0,
        )
        self.addCleanup(pool.shutdown)
        self.addCleanup(release.set)
        covered = pool.submit(
            EmbeddingTask("embed", lane=EmbeddingLane.BACKGROUND), timeout=1
        )
        self.assertTrue(started.wait(timeout=2))
        queued = pool.submit(
            EmbeddingTask("embed", lane=EmbeddingLane.BACKGROUND), timeout=1
        )
        with self.assertRaises(EmbeddingPoolBusyError):
            pool.submit(
                EmbeddingTask("embed", lane=EmbeddingLane.BACKGROUND), timeout=0
            )
        capacity = pool.capacity_status()
        self.assertEqual(capacity["state"], "backpressure")
        self.assertEqual(capacity["pending_tasks"], 1)
        self.assertEqual(capacity["backpressure_rejections"], 1)
        self.assertEqual(pool.stats().backpressure_rejections, 1)
        release.set()
        covered.result(timeout=5)
        queued.result(timeout=5)

    def test_embedding_pool_reports_average_and_queue_latency(self) -> None:
        def handler(tasks):
            time.sleep(0.02)
            return [task.payload for task in tasks]

        pool = EmbeddingWorkerPool(
            handler,
            background_workers=1,
            interactive_workers=1,
            batch_window=0.0,
        )
        self.addCleanup(pool.shutdown)
        future = pool.submit(
            EmbeddingTask("embed", payload="value", lane=EmbeddingLane.INTERACTIVE)
        )
        self.assertEqual(future.result(timeout=5), "value")
        stats = pool.stats()
        self.assertGreater(stats.average_latency_ms, 0.0)
        self.assertGreaterEqual(stats.max_latency_ms, stats.average_latency_ms)
        self.assertGreaterEqual(stats.average_queue_latency_ms, 0.0)
        capacity = pool.capacity_status()
        self.assertEqual(capacity["latency_ms"], stats.average_latency_ms)
        self.assertEqual(capacity["max_latency_ms"], stats.max_latency_ms)
        self.assertGreaterEqual(capacity["queue_latency_ms"], 0.0)


if __name__ == "__main__":
    unittest.main()
