"""Tests for persistent edge node registration, capabilities, and heartbeats."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from myVision.scale.node_registry import (
    InvalidNodeRegistrationError,
    NodeCapabilities,
    NodeHealthState,
    NodeNotFoundError,
    NodeRegistration,
    NodeRegistry,
    NodeRegistryClosedError,
    NodeRegistryError,
    parse_capabilities_payload,
)


class TestNodeRegistry(unittest.TestCase):
    def test_registration_stable_identity_and_capability_update(self) -> None:
        now = [100.0]
        registry = NodeRegistry(":memory:", clock=lambda: now[0], heartbeat_timeout=10)
        self.addCleanup(registry.close)

        capabilities = NodeCapabilities(
            gpu=True,
            npu=False,
            embedding_models=("clip-vit", "siglip"),
            stream_capacity=32,
            cpu_cores=16.0,
            memory_bytes=64 * 1024**3,
            disk_bytes=2 * 1024**4,
            network_mbps=1000.0,
            features=frozenset({"h264", "h265"}),
        )
        record = registry.register(
            NodeRegistration(
                node_id="edge-a",
                site_id="site-1",
                version="1.2.0",
                capabilities=capabilities,
            )
        )
        self.assertEqual(record.identity, "edge-a")
        self.assertEqual(record.site_id, "site-1")
        self.assertEqual(record.version, "1.2.0")
        self.assertEqual(record.registered_at, 100.0)
        self.assertEqual(record.last_heartbeat_at, 100.0)
        self.assertEqual(record.capabilities.labels(), {"gpu", "h264", "h265"})

        status = registry.require_status("edge-a")
        self.assertTrue(status.healthy)
        self.assertFalse(status.heartbeat_timed_out)
        self.assertEqual(status.state, NodeHealthState.HEALTHY)
        self.assertEqual(status.heartbeat_age_seconds, 0.0)
        serialized = status.to_dict()
        self.assertEqual(serialized["identity"], "edge-a")
        self.assertEqual(serialized["capabilities"]["gpu"], True)
        self.assertEqual(
            serialized["capabilities"]["embedding_models"], ["clip-vit", "siglip"]
        )

        now[0] = 105.0
        updated = registry.update_capabilities(
            "edge-a",
            {
                "gpu": False,
                "npu": True,
                "embedding_models": ["siglip"],
                "stream_capacity": 48,
                "cpu_cores": 16,
                "memory_bytes": 64 * 1024**3,
                "disk_bytes": 1024**4,
                "network_mbps": 1200,
            },
            version="1.3.0",
            site_id="site-2",
        )
        self.assertEqual(updated.identity, "edge-a")
        self.assertEqual(updated.registered_at, 100.0)
        self.assertEqual(updated.updated_at, 105.0)
        self.assertEqual(updated.last_heartbeat_at, 100.0)
        self.assertEqual(updated.version, "1.3.0")
        self.assertEqual(updated.site_id, "site-2")
        self.assertFalse(updated.capabilities.gpu)
        self.assertTrue(updated.capabilities.npu)
        self.assertEqual(updated.capabilities.stream_capacity, 48)
        self.assertEqual(updated.capabilities.embedding_models, ("siglip",))
        self.assertEqual(updated.capabilities.disk_bytes, 1024**4)
        self.assertEqual(updated.capabilities.network_mbps, 1200.0)

        now[0] = 108.0
        reregistered = registry.register(
            NodeRegistration(
                node_id="edge-a",
                site_id="site-2",
                version="1.4.0",
                capabilities=NodeCapabilities(gpu=True),
            )
        )
        self.assertEqual(reregistered.registered_at, 100.0)
        self.assertEqual(reregistered.version, "1.4.0")
        self.assertEqual(reregistered.last_heartbeat_at, 108.0)
        self.assertEqual(len(registry.list_records()), 1)

        other = registry.register_node(
            "edge-b",
            site_id="site-1",
            version="2.0.0",
            capabilities=["npu", "rocm"],
        )
        self.assertEqual(other.capabilities.features, {"rocm"})
        self.assertTrue(other.capabilities.npu)
        self.assertEqual(
            [record.node_id for record in registry.list_records(site_id="site-1")],
            ["edge-b"],
        )
        self.assertEqual(
            [record.node_id for record in registry.list_records(site_id="site-2")],
            ["edge-a"],
        )

    def test_heartbeat_timeout_and_recovery(self) -> None:
        now = [50.0]
        registry = NodeRegistry(
            ":memory:", clock=lambda: now[0], heartbeat_timeout=10.0
        )
        self.addCleanup(registry.close)
        registry.register_node("edge-a", capabilities={"gpu": True})
        registry.register_node("edge-b", capabilities={"cpu_cores": 4})

        now[0] = 59.9
        self.assertTrue(registry.require_status("edge-a").healthy)

        now[0] = 60.1
        stale = registry.require_status("edge-a")
        self.assertFalse(stale.healthy)
        self.assertTrue(stale.heartbeat_timed_out)
        self.assertEqual(stale.state, NodeHealthState.STALE)
        self.assertAlmostEqual(stale.heartbeat_age_seconds, 10.1)
        self.assertTrue(registry.require_status("edge-b").heartbeat_timed_out)

        now[0] = 65.0
        heartbeat = registry.heartbeat("edge-a", now=65.0)
        self.assertEqual(heartbeat.last_heartbeat_at, 65.0)
        self.assertEqual(heartbeat.updated_at, 65.0)
        recovered = registry.require_status("edge-a")
        self.assertTrue(recovered.healthy)
        self.assertEqual(recovered.state, NodeHealthState.HEALTHY)
        self.assertEqual(recovered.heartbeat_age_seconds, 0.0)

        unhealthy = registry.heartbeat("edge-a", reported_healthy=False)
        status = registry.require_status("edge-a")
        self.assertFalse(status.healthy)
        self.assertFalse(status.reported_healthy)
        self.assertFalse(status.heartbeat_timed_out)
        self.assertEqual(status.state, NodeHealthState.UNHEALTHY)
        self.assertFalse(unhealthy.reported_healthy)

        healthy_again = registry.heartbeat("edge-a")
        self.assertTrue(healthy_again.reported_healthy)
        self.assertTrue(registry.require_status("edge-a").healthy)

    def test_persistence_reopen_and_restart_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nodes.sqlite3"
            now = [200.0]
            registry = NodeRegistry(path, clock=lambda: now[0], heartbeat_timeout=20.0)
            registry.register(
                NodeRegistration(
                    node_id="edge-persist",
                    site_id="site-a",
                    version="3.1.0",
                    capabilities=NodeCapabilities(
                        gpu=True,
                        embedding_models=("clip",),
                        stream_capacity=24,
                        memory_bytes=1024,
                    ),
                )
            )
            now[0] = 210.0
            registry.heartbeat("edge-persist")
            registry.close()
            self.assertTrue(registry.closed)
            with self.assertRaises(NodeRegistryClosedError):
                registry.get("edge-persist")

            now[0] = 215.0
            reopened = NodeRegistry(path, clock=lambda: now[0], heartbeat_timeout=20.0)
            self.addCleanup(reopened.close)
            record = reopened.require("edge-persist")
            self.assertEqual(record.registered_at, 200.0)
            self.assertEqual(record.last_heartbeat_at, 210.0)
            self.assertEqual(record.version, "3.1.0")
            self.assertEqual(record.capabilities.embedding_models, ("clip",))
            self.assertEqual(record.capabilities.memory_bytes, 1024)
            status = reopened.require_status("edge-persist")
            self.assertTrue(status.healthy)
            self.assertAlmostEqual(status.heartbeat_age_seconds, 5.0)

            now[0] = 231.0
            stale = reopened.require_status("edge-persist")
            self.assertFalse(stale.healthy)
            self.assertTrue(stale.heartbeat_timed_out)

            reopened.update_capabilities(
                "edge-persist",
                NodeCapabilities(gpu=False, stream_capacity=8),
                version="3.2.0",
            )
            reopened.close()
            final = NodeRegistry(path, clock=lambda: now[0], heartbeat_timeout=20.0)
            self.addCleanup(final.close)
            final_record = final.require("edge-persist")
            self.assertEqual(final_record.version, "3.2.0")
            self.assertFalse(final_record.capabilities.gpu)
            self.assertEqual(final_record.capabilities.stream_capacity, 8)
            self.assertEqual(final_record.registered_at, 200.0)

    def test_list_statuses_order_limit_and_validation(self) -> None:
        now = [10.0]
        registry = NodeRegistry(":memory:", clock=lambda: now[0], heartbeat_timeout=5)
        self.addCleanup(registry.close)
        registry.register_node("edge-b", site_id="site-2")
        registry.register_node("edge-a", site_id="site-2")
        registry.register_node("edge-c", site_id="site-1")
        now[0] = 20.0
        registry.register_node("edge-c", site_id="site-1")

        all_statuses = registry.list_statuses()
        self.assertEqual(
            [status.node_id for status in all_statuses],
            ["edge-a", "edge-b", "edge-c"],
        )
        self.assertTrue(all_statuses[2].healthy)
        self.assertFalse(all_statuses[0].healthy)
        self.assertEqual(
            [
                status.node_id
                for status in registry.list_statuses(site_id="site-2", limit=1)
            ],
            ["edge-a"],
        )
        self.assertIsNone(registry.get_status("missing"))
        self.assertIsNone(registry.get("missing"))
        with self.assertRaises(NodeNotFoundError):
            registry.require("missing")
        with self.assertRaises(NodeNotFoundError):
            registry.require_status("missing")
        with self.assertRaises(NodeNotFoundError):
            registry.heartbeat("missing")
        with self.assertRaises(NodeNotFoundError):
            registry.update_capabilities("missing", {"gpu": True})
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.list_statuses(limit=0)

    def test_capability_parsing_and_validation_errors(self) -> None:
        from_mapping = NodeCapabilities.from_mapping(
            {
                "capabilities": ["gpu", "h265"],
                "embedding_models": ["clip"],
                "streams": 16,
                "memory_bytes": 100,
                "disk_bytes": 200,
                "network_mbps": 250.5,
            }
        )
        self.assertTrue(from_mapping.gpu)
        self.assertFalse(from_mapping.npu)
        self.assertEqual(from_mapping.features, {"h265"})
        self.assertEqual(from_mapping.stream_capacity, 16)
        self.assertEqual(from_mapping.memory_bytes, 100)
        self.assertEqual(from_mapping.disk_bytes, 200)
        self.assertEqual(from_mapping.network_mbps, 250.5)
        self.assertEqual(
            NodeCapabilities.from_mapping(["gpu", "npu"]).labels(), {"gpu", "npu"}
        )

        payload = parse_capabilities_payload(
            {
                "node_id": "edge-x",
                "site_id": "site-x",
                "capabilities": ["gpu", "custom"],
                "capacity": {
                    "stream_capacity": 12,
                    "cpu": 4.5,
                    "memory": 500,
                    "disk": 900,
                    "network": 100,
                },
                "version": "1.0.0",
            }
        )
        self.assertTrue(payload.gpu)
        self.assertEqual(payload.features, {"custom"})
        self.assertEqual(payload.stream_capacity, 12)
        self.assertEqual(payload.cpu_cores, 4.5)
        self.assertEqual(payload.memory_bytes, 500)
        self.assertEqual(payload.disk_bytes, 900)
        self.assertEqual(payload.network_mbps, 100.0)

        nested_payload = parse_capabilities_payload(
            {
                "capabilities": {
                    "gpu": False,
                    "npu": True,
                    "embedding_models": ["model-a"],
                    "stream_capacity": 4,
                    "cpu_cores": 2.0,
                    "memory_bytes": 128,
                    "disk_bytes": 256,
                    "network_mbps": 50,
                }
            }
        )
        self.assertTrue(nested_payload.npu)
        self.assertEqual(nested_payload.embedding_models, ("model-a",))

        with self.assertRaises(InvalidNodeRegistrationError):
            NodeCapabilities.from_mapping({"unknown": True})
        with self.assertRaises(InvalidNodeRegistrationError):
            NodeCapabilities.from_mapping({"gpu": "yes"})
        with self.assertRaises(InvalidNodeRegistrationError):
            NodeCapabilities.from_mapping({"stream_capacity": -1})
        with self.assertRaises(InvalidNodeRegistrationError):
            NodeCapabilities.from_mapping({"cpu_cores": float("nan")})
        with self.assertRaises(InvalidNodeRegistrationError):
            NodeCapabilities.from_mapping({"memory_bytes": True})
        with self.assertRaises(InvalidNodeRegistrationError):
            NodeCapabilities.from_mapping({"embedding_models": "clip"})

        registry = NodeRegistry(":memory:", heartbeat_timeout=10)
        self.addCleanup(registry.close)
        for kwargs in (
            {"node_id": ""},
            {"node_id": "edge a"},
            {"node_id": "edge/a"},
            {"node_id": "edge-a", "site_id": ""},
            {"node_id": "edge-a", "version": ""},
        ):
            with self.assertRaises(InvalidNodeRegistrationError):
                NodeRegistration(**kwargs)
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.register(object())  # type: ignore[arg-type]
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.register_node("edge-a", capabilities={"bad": 1})
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.heartbeat("edge-a", reported_healthy="yes")  # type: ignore[arg-type]
        with self.assertRaises(NodeRegistryError):
            registry.register_node("edge-a", now=float("nan"))
        with self.assertRaises(NodeRegistryError):
            NodeRegistry(":memory:", heartbeat_timeout=0)
        with self.assertRaises(InvalidNodeRegistrationError):
            NodeRegistry(":memory:", heartbeat_timeout=float("inf"))

    def test_concurrent_heartbeats_and_registration_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "concurrent.sqlite3"
            registry = NodeRegistry(path, heartbeat_timeout=60.0)
            self.addCleanup(registry.close)
            errors: list[BaseException] = []
            barrier = threading.Barrier(5)

            def worker(index: int) -> None:
                try:
                    barrier.wait(timeout=2)
                    node_id = f"edge-{index}"
                    registry.register_node(
                        node_id,
                        site_id=f"site-{index % 2}",
                        capabilities={"gpu": index % 2 == 0},
                    )
                    for _ in range(25):
                        registry.heartbeat(node_id)
                except BaseException as err:
                    errors.append(err)

            threads = [
                threading.Thread(target=worker, args=(index,)) for index in range(5)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            self.assertEqual(errors, [])
            self.assertEqual(len(registry.list_records()), 5)
            self.assertEqual(
                [status.node_id for status in registry.list_statuses(site_id="site-0")],
                ["edge-0", "edge-2", "edge-4"],
            )
            registry.close()
            reopened = NodeRegistry(path, heartbeat_timeout=60.0)
            self.addCleanup(reopened.close)
            self.assertEqual(len(reopened.list_records()), 5)
            self.assertEqual(reopened.require("edge-3").site_id, "site-1")

    def test_unregister_removes_runtime_record_and_allows_reregistration(self) -> None:
        now = [100.0]
        registry = NodeRegistry(":memory:", clock=lambda: now[0], heartbeat_timeout=10)
        self.addCleanup(registry.close)
        registry.register_node(
            "edge-a",
            site_id="site-1",
            version="1.0.0",
            capabilities=["gpu"],
            now=now[0],
        )
        registry.set_cordoned("edge-a", True, now=now[0])
        registry.register_node("edge-b", site_id="site-1", now=now[0])

        removed = registry.unregister("edge-a")
        self.assertEqual(removed.node_id, "edge-a")
        self.assertIsNone(registry.get("edge-a"))
        self.assertIsNone(registry.get_status("edge-a"))
        self.assertEqual(
            [record.node_id for record in registry.list_records()], ["edge-b"]
        )
        with self.assertRaises(NodeNotFoundError):
            registry.require("edge-a")
        with self.assertRaises(NodeNotFoundError):
            registry.require_status("edge-a")
        with self.assertRaises(NodeNotFoundError):
            registry.unregister("edge-a")
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.unregister("bad node")
        with self.assertRaises(InvalidNodeRegistrationError):
            registry.unregister(123)  # type: ignore[arg-type]

        now[0] = 200.0
        reregistered = registry.register_node(
            "edge-a",
            site_id="site-2",
            version="2.0.0",
            capabilities=["npu"],
            now=now[0],
        )
        self.assertEqual(reregistered.registered_at, 200.0)
        self.assertEqual(reregistered.site_id, "site-2")
        self.assertFalse(reregistered.cordoned)
        self.assertTrue(reregistered.capabilities.npu)
        self.assertEqual(
            [record.node_id for record in registry.list_records()],
            ["edge-a", "edge-b"],
        )

    def test_unregister_persists_and_rejects_closed_registry(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "unregister.sqlite3"
            registry = NodeRegistry(path, heartbeat_timeout=60.0)
            registry.register_node("edge-a", site_id="site-1")
            registry.register_node("edge-b", site_id="site-1")
            registry.unregister("edge-a")
            registry.close()
            with self.assertRaises(NodeRegistryClosedError):
                registry.unregister("edge-b")

            reopened = NodeRegistry(path, heartbeat_timeout=60.0)
            self.addCleanup(reopened.close)
            self.assertEqual(
                [record.node_id for record in reopened.list_records()], ["edge-b"]
            )
            with self.assertRaises(NodeNotFoundError):
                reopened.require("edge-a")


if __name__ == "__main__":
    unittest.main()
