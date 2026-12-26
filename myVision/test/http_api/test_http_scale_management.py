"""HTTP API tests for scale management operations, status, and capacity."""

from __future__ import annotations

import struct
import time
import unittest
from unittest.mock import Mock, patch

from myVision.config import CapacityAlertThresholdsConfig
from myVision.models import Event, EventVector, Recordings, ReviewSegment
from myVision.scale.leases import CameraLeaseManager
from myVision.scale.node_registry import NodeRegistry
from myVision.scale.ownership import OwnershipCoordinator
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleManagement(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, EventVector, Recordings, ReviewSegment])
        self.now = [1000.0]
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "capacity_budget": {"reserved_ratio": 0.0},
            "sites": {
                "site-a": {
                    "name": "Site A",
                    "capacity_budget": {"max_cameras": 8},
                },
                "site-b": {"name": "Site B"},
            },
            "edge_nodes": {
                "edge-a": {
                    "site": "site-a",
                    "capabilities": ["gpu"],
                    "capacity_budget": {"max_cameras": 4},
                },
                "edge-b": {
                    "site": "site-a",
                    "capabilities": ["gpu"],
                    "capacity_budget": {"max_cameras": 4},
                },
                "edge-c": {
                    "site": "site-b",
                    "capabilities": ["npu"],
                    "capacity_budget": {"max_cameras": 4},
                },
                "edge-d": {
                    "site": "site-b",
                    "capabilities": ["npu"],
                    "capacity_budget": {"max_cameras": 4},
                },
            },
            "cameras": {
                "front_door": {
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
                },
                "garage": {
                    "site": "site-a",
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.3:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                },
                "back_yard": {
                    "site": "site-b",
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://10.0.0.2:554/video",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                },
            },
        }
        self.registry = NodeRegistry(
            ":memory:",
            clock=lambda: self.now[0],
            heartbeat_timeout=10.0,
        )
        self.addCleanup(self.registry.close)
        self.leases = CameraLeaseManager(
            ":memory:",
            clock=lambda: self.now[0],
            default_ttl=30.0,
            default_grace=10.0,
        )
        self.addCleanup(self.leases.close)
        self.app = super().create_app()
        self.app.node_registry = self.registry
        self.coordinator = OwnershipCoordinator(
            node_registry=self.registry,
            lease_manager=self.leases,
            config=self.app.frigate_config,
            clock=lambda: self.now[0],
        )
        self.addCleanup(self.coordinator.close)
        self.app.ownership_coordinator = self.coordinator

    def _register_all(self) -> None:
        for node_id, site_id, capabilities in (
            ("edge-a", "site-a", ["gpu"]),
            ("edge-b", "site-a", ["gpu"]),
            ("edge-c", "site-b", ["npu"]),
            ("edge-d", "site-b", ["npu"]),
        ):
            self.registry.register_node(
                node_id,
                site_id=site_id,
                version="1.0.0",
                capabilities=capabilities,
                now=self.now[0],
            )

    def test_sites_scheduler_and_capacity_queries(self) -> None:
        self._register_all()
        self.leases.acquire_lease("front_door", "site-a", "edge-a", now=self.now[0])
        with AuthTestClient(self.app) as client:
            sites = client.get("/sites")
            self.assertEqual(sites.status_code, 200)
            body = sites.json()
            self.assertEqual(body["count"], 2)
            site_a = next(item for item in body["sites"] if item["site_id"] == "site-a")
            self.assertEqual(site_a["name"], "Site A")
            self.assertEqual(site_a["node_ids"], ["edge-a", "edge-b"])
            self.assertEqual(site_a["camera_ids"], ["front_door", "garage"])
            self.assertEqual(site_a["node_count"], 2)

            site = client.get("/sites/site-a")
            self.assertEqual(site.status_code, 200)
            self.assertEqual(site.json()["camera_count"], 2)
            self.assertEqual(client.get("/sites/missing").status_code, 404)

            scheduler = client.get("/scheduler/status")
            self.assertEqual(scheduler.status_code, 200)
            scheduler_body = scheduler.json()
            self.assertEqual(scheduler_body["scheduler"]["strategy"], "capacity_aware")
            self.assertEqual(scheduler_body["summary"]["total_nodes"], 4)
            self.assertEqual(scheduler_body["summary"]["healthy_nodes"], 4)
            self.assertEqual(scheduler_body["summary"]["eligible_nodes"], 4)
            edge_a = next(
                item for item in scheduler_body["nodes"] if item["node_id"] == "edge-a"
            )
            self.assertEqual(edge_a["usage"]["cameras"], 1)
            self.assertTrue(edge_a["eligible"])
            filtered = client.get("/scheduler/status?site=site-b")
            self.assertEqual(filtered.status_code, 200)
            self.assertEqual(
                [item["node_id"] for item in filtered.json()["nodes"]],
                ["edge-c", "edge-d"],
            )

            capacity = client.get("/capacity")
            self.assertEqual(capacity.status_code, 200)
            capacity_body = capacity.json()
            self.assertEqual(capacity_body["total_usage"]["cameras"], 1)
            self.assertTrue(capacity_body["within_capacity"])
            site_capacity = next(
                item for item in capacity_body["sites"] if item["site_id"] == "site-a"
            )
            self.assertEqual(site_capacity["usage"]["cameras"], 1)
            self.assertEqual(site_capacity["capacity"]["max_cameras"], 8)
            filtered_capacity = client.get("/capacity?site=site-b")
            self.assertEqual(filtered_capacity.status_code, 200)
            self.assertEqual(
                [item["node_id"] for item in filtered_capacity.json()["nodes"]],
                ["edge-c", "edge-d"],
            )

    def test_cordon_uncordon_drain_and_migration_history(self) -> None:
        self._register_all()
        self.leases.acquire_lease("front_door", "site-a", "edge-a", now=self.now[0])
        self.leases.acquire_lease("garage", "site-a", "edge-a", now=self.now[0])
        with AuthTestClient(self.app) as client:
            cordoned = client.post("/nodes/edge-a/cordon")
            self.assertEqual(cordoned.status_code, 200)
            self.assertTrue(cordoned.json()["cordoned"])
            status = client.get("/scheduler/status").json()
            edge_a = next(
                item for item in status["nodes"] if item["node_id"] == "edge-a"
            )
            self.assertFalse(edge_a["eligible"])
            self.assertEqual(status["summary"]["cordoned_nodes"], 1)

            uncordoned = client.post("/nodes/edge-a/uncordon")
            self.assertEqual(uncordoned.status_code, 200)
            self.assertFalse(uncordoned.json()["cordoned"])

            drained = client.post(
                "/nodes/edge-a/drain",
                json={"target_node_id": "edge-b"},
            )
            self.assertEqual(drained.status_code, 200)
            drain_body = drained.json()
            self.assertTrue(drain_body["completed"])
            self.assertEqual(drain_body["unmigrated_cameras"], [])
            self.assertEqual(drain_body["migrated_cameras"], ["front_door", "garage"])
            progress = client.get("/nodes/edge-a/drain")
            self.assertEqual(progress.status_code, 200)
            self.assertTrue(progress.json()["completed"])

            migrations = client.get("/migrations")
            self.assertEqual(migrations.status_code, 200)
            migration_body = migrations.json()
            self.assertEqual(migration_body["count"], 2)
            self.assertTrue(
                all(
                    item["outcome"] == "migrated"
                    and item["from_node_id"] == "edge-a"
                    and item["to_node_id"] == "edge-b"
                    for item in migration_body["migrations"]
                )
            )
            filtered = client.get(
                "/migrations?from_node_id=edge-a&to_node_id=edge-b"
                "&outcome=migrated&limit=1"
            )
            self.assertEqual(filtered.status_code, 200)
            self.assertEqual(filtered.json()["count"], 1)
            self.assertEqual(filtered.json()["total"], 2)
            self.assertEqual(client.get("/migrations?outcome=bad").status_code, 400)

            camera_history = client.get("/migrations/front_door")
            self.assertEqual(camera_history.status_code, 200)
            self.assertEqual(camera_history.json()["count"], 1)
            self.assertEqual(client.get("/migrations/missing").status_code, 404)

            manual = client.post(
                "/migrations",
                json={"camera_id": "front_door", "target_node_id": "edge-a"},
            )
            self.assertEqual(manual.status_code, 200)
            manual_body = manual.json()
            self.assertTrue(manual_body["migrated"])
            self.assertEqual(manual_body["to_epoch"], 3)
            self.assertEqual(
                client.post("/migrations", json={"camera_id": "missing"}).status_code,
                404,
            )

            self.registry.set_draining("edge-b", True, now=self.now[0])
            cancelled = client.post("/nodes/edge-b/drain/cancel")
            self.assertEqual(cancelled.status_code, 200)
            self.assertFalse(cancelled.json()["draining"])
            self.assertEqual(client.post("/nodes/missing/cordon").status_code, 404)

    def test_interruptions_and_reassignment_operation(self) -> None:
        self._register_all()
        self.leases.acquire_lease(
            "back_yard",
            "site-b",
            "edge-c",
            ttl_seconds=20.0,
            grace_seconds=10.0,
            now=self.now[0],
        )
        self.now[0] = 1025.0
        self.registry.heartbeat("edge-a", now=self.now[0])
        self.registry.heartbeat("edge-b", now=self.now[0])
        self.registry.heartbeat("edge-d", now=self.now[0])
        with AuthTestClient(self.app) as client:
            blocked = client.post(
                "/migrations/reassign",
                json={"target_node_id": "edge-d"},
            )
            self.assertEqual(blocked.status_code, 200)
            self.assertEqual(blocked.json()["reassigned"], 0)
            unresolved = blocked.json()["unresolved_interruptions"]
            self.assertEqual(len(unresolved), 1)
            interruption = unresolved[0]
            self.assertEqual(interruption["camera_id"], "back_yard")
            self.assertFalse(interruption["available"])
            self.assertIn("duplicate_recording_risk", interruption["advisories"])
            self.assertIn("replay_or_backfill_risk", interruption["advisories"])
            listed = client.get(
                "/migrations/interruptions?camera_id=back_yard&unresolved_only=true"
            )
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(listed.json()["count"], 1)

            self.now[0] = 1035.0
            self.registry.heartbeat("edge-a", now=self.now[0])
            self.registry.heartbeat("edge-b", now=self.now[0])
            self.registry.heartbeat("edge-d", now=self.now[0])
            reassigned = client.post(
                "/migrations/reassign",
                json={"target_node_id": "edge-d"},
            )
            self.assertEqual(reassigned.status_code, 200)
            body = reassigned.json()
            self.assertEqual(body["reassigned"], 1)
            self.assertEqual(body["results"][0]["to_node_id"], "edge-d")
            self.assertEqual(body["results"][0]["to_epoch"], 2)
            self.assertEqual(body["unresolved_interruptions"], [])
            history = client.get("/migrations/back_yard")
            self.assertEqual(history.status_code, 200)
            self.assertEqual(history.json()["count"], 1)

    def test_admission_rejects_full_or_degraded_nodes_and_exposes_counters(
        self,
    ) -> None:
        self._register_all()
        with AuthTestClient(self.app) as client:
            heartbeat = client.post(
                "/nodes/edge-b/heartbeat",
                json={
                    "healthy": True,
                    "runtime": {
                        "degraded_reasons": ["embedding_backlog"],
                        "backpressure": {
                            "state": "backpressure",
                            "embedding": {"pending_tasks": 4},
                        },
                        "drop_counters": {
                            "embedding_backpressure": 2,
                            "outbox_dropped": 1,
                        },
                        "disk_free_bytes": 100,
                        "storage_headroom_bytes": 1000,
                    },
                },
            )
            self.assertEqual(heartbeat.status_code, 200)
            node = heartbeat.json()
            self.assertEqual(node["state"], "degraded")
            self.assertTrue(node["degraded"])
            self.assertEqual(
                node["degraded_reasons"],
                ["embedding_backlog", "storage_pressure"],
            )
            self.assertEqual(node["drop_counters"]["embedding_backpressure"], 2)
            self.assertEqual(node["backpressure"]["embedding"]["pending_tasks"], 4)

            rejected = client.post(
                "/scheduler/admission",
                json={
                    "camera_id": "garage",
                    "node_id": "edge-b",
                    "allow_degraded": False,
                },
            )
            self.assertEqual(rejected.status_code, 200)
            body = rejected.json()
            self.assertFalse(body["accepted"])
            self.assertEqual(body["reason"], "capacity_exceeded")
            self.assertIn("embedding_backlog", body["degraded_reasons"])
            self.assertIn("storage_pressure", body["degraded_reasons"])

            degraded = client.post(
                "/scheduler/admission",
                json={
                    "camera_id": "garage",
                    "node_id": "edge-b",
                    "allow_degraded": True,
                },
            )
            self.assertEqual(degraded.status_code, 200)
            body = degraded.json()
            self.assertTrue(body["accepted"])
            self.assertTrue(body["degraded"])
            self.assertEqual(body["node_id"], "edge-b")

            self.registry.heartbeat("edge-b", runtime_status={}, now=self.now[0])
            self.app.frigate_config.edge_nodes["edge-a"].capacity_budget.max_cameras = 1
            self.leases.acquire_lease("front_door", "site-a", "edge-a", now=self.now[0])
            full = client.post(
                "/scheduler/admission",
                json={
                    "camera_id": "garage",
                    "node_id": "edge-a",
                    "allow_degraded": True,
                },
            )
            self.assertEqual(full.status_code, 200)
            body = full.json()
            self.assertFalse(body["accepted"])
            self.assertEqual(body["reason"], "capacity_exceeded")
            self.assertIn("cameras", body["blocked_dimensions"])

        self.registry.heartbeat(
            "edge-a",
            now=self.now[0],
            runtime_status={
                "degraded_reasons": ["event_outbox_backpressure"],
                "backpressure": {"state": "backpressure"},
                "drop_counters": {"outbox_dropped": 3},
            },
        )
        with AuthTestClient(self.app) as client:
            status = client.get("/nodes/edge-a")
            self.assertEqual(status.status_code, 200)
            self.assertEqual(status.json()["drop_counters"]["outbox_dropped"], 3)

    def test_capacity_metrics_fields_and_scope_filters(self) -> None:
        self._register_all()
        self.leases.acquire_lease("front_door", "site-a", "edge-a", now=self.now[0])
        self.registry.heartbeat(
            "edge-a",
            now=self.now[0],
            runtime_status={
                "gpu_utilization": 0.75,
                "embedding_latency_ms": 12.5,
                "embedding_pending_tasks": 2,
                "embedding_backpressure_rejections": 1,
                "disk_free_bytes": 4096,
                "storage_headroom_bytes": 1024,
            },
        )
        now = time.time()
        self.insert_mock_event("metric-evt-1", start_time=now - 20, camera="front_door")
        self.insert_mock_event("metric-evt-2", start_time=now - 10, camera="front_door")
        self.insert_mock_event("metric-evt-3", start_time=now - 5, camera="back_yard")
        self.insert_mock_event(
            "metric-evt-old", start_time=now - 7200, camera="front_door"
        )
        Recordings.insert(
            id="metric-rec-1",
            path="metric-rec-1",
            camera="front_door",
            start_time=now - 100,
            end_time=now - 80,
            duration=20,
            segment_size=100.0,
            motion=0,
        ).execute()
        Recordings.insert(
            id="metric-rec-2",
            path="metric-rec-2",
            camera="back_yard",
            start_time=now - 100,
            end_time=now - 80,
            duration=20,
            segment_size=50.0,
            motion=0,
        ).execute()
        EventVector.create(
            event_id="metric-evt-1",
            site_id="site-a",
            camera_id="front_door",
            modality="thumbnail",
            model_id="clip",
            model_version="1",
            dimensions=4,
            preprocessing_version="prep-1",
            embedding=struct.pack("<4f", 0.1, 0.2, 0.3, 0.4),
            event_time=now,
            label="person",
            attributes={},
            time_partition="2026-12-24",
        )
        with AuthTestClient(self.app) as client:
            response = client.get("/capacity/metrics?window_seconds=3600")
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["filters"]["window_seconds"], 3600.0)
            self.assertEqual(len(body["nodes"]), 4)
            self.assertEqual(len(body["sites"]), 2)
            self.assertEqual(len(body["cameras"]), 3)
            edge_a = next(item for item in body["nodes"] if item["node_id"] == "edge-a")
            self.assertAlmostEqual(edge_a["event_rate"], 2 / 3600)
            self.assertEqual(edge_a["events_in_window"], 2)
            self.assertEqual(edge_a["camera_ids"], ["front_door"])
            self.assertEqual(edge_a["vector_count"], 1)
            self.assertEqual(edge_a["vector_embedding_bytes"], 16)
            self.assertEqual(edge_a["vector_index_bytes"], 80)
            self.assertAlmostEqual(
                edge_a["recording_storage_bytes"], 100.0 * 1024 * 1024
            )
            self.assertAlmostEqual(edge_a["storage_bytes"], 100.0 * 1024 * 1024 + 80)
            self.assertEqual(edge_a["retention_target_days"], 90)
            self.assertGreater(edge_a["estimated_retention_days"], 0.0)
            self.assertAlmostEqual(
                edge_a["required_storage_bytes"],
                100.0 * 1024 * 1024 * 24 * 90,
                delta=2,
            )
            self.assertEqual(edge_a["embedding_latency_ms"], 12.5)
            self.assertEqual(edge_a["embedding_queue_latency_ms"], 12.5)
            self.assertEqual(edge_a["embedding_pending_tasks"], 2)
            self.assertEqual(edge_a["embedding_backpressure_rejections"], 1)
            self.assertEqual(edge_a["gpu_utilization"], 0.75)
            self.assertEqual(edge_a["npu_utilization"], 0.0)
            self.assertTrue(edge_a["within_capacity"])
            self.assertTrue(edge_a["has_headroom"])
            self.assertGreater(edge_a["capacity_headroom"]["cameras"], 0.0)
            self.assertEqual(edge_a["disk_free_bytes"], 4096)
            self.assertEqual(edge_a["storage_headroom_bytes"], 1024)
            site_a = next(item for item in body["sites"] if item["site_id"] == "site-a")
            self.assertEqual(site_a["events_in_window"], 2)
            self.assertEqual(site_a["vector_count"], 1)
            self.assertAlmostEqual(
                site_a["recording_storage_bytes"], 100.0 * 1024 * 1024
            )
            self.assertEqual(site_a["camera_ids"], ["front_door", "garage"])
            self.assertEqual(site_a["gpu_utilization"], 0.375)
            front = next(
                item for item in body["cameras"] if item["camera_id"] == "front_door"
            )
            self.assertEqual(front["node_id"], "edge-a")
            self.assertEqual(front["events_in_window"], 2)
            self.assertEqual(front["embedding_latency_ms"], 12.5)
            self.assertEqual(front["gpu_utilization"], 0.75)

            site_b = client.get("/capacity/metrics?site_id=site-b")
            self.assertEqual(site_b.status_code, 200)
            scoped = site_b.json()
            self.assertEqual([item["site_id"] for item in scoped["sites"]], ["site-b"])
            self.assertEqual(
                sorted(item["node_id"] for item in scoped["nodes"]),
                ["edge-c", "edge-d"],
            )
            self.assertEqual(
                [item["camera_id"] for item in scoped["cameras"]], ["back_yard"]
            )
            self.assertEqual(scoped["cameras"][0]["events_in_window"], 1)
            self.assertAlmostEqual(
                scoped["summary"]["recording_storage_bytes"], 50.0 * 1024 * 1024
            )

            narrow = client.get(
                "/capacity/metrics?node_id=edge-a&camera_id=front_door&window_seconds=3600"
            )
            self.assertEqual(narrow.status_code, 200)
            narrow_body = narrow.json()
            self.assertEqual(
                [item["node_id"] for item in narrow_body["nodes"]], ["edge-a"]
            )
            self.assertEqual(
                [item["site_id"] for item in narrow_body["sites"]], ["site-a"]
            )
            self.assertEqual(
                [item["camera_id"] for item in narrow_body["cameras"]],
                ["front_door"],
            )
            self.assertEqual(narrow_body["nodes"][0]["camera_ids"], ["front_door"])
            self.assertEqual(narrow_body["nodes"][0]["events_in_window"], 2)

            camera_only = client.get("/capacity/metrics?camera_id=back_yard")
            self.assertEqual(camera_only.status_code, 200)
            camera_body = camera_only.json()
            self.assertEqual(camera_body["nodes"], [])
            self.assertEqual(
                [item["camera_id"] for item in camera_body["cameras"]],
                ["back_yard"],
            )
            self.assertEqual(
                [item["site_id"] for item in camera_body["sites"]], ["site-b"]
            )

            self.assertEqual(
                client.get("/capacity/metrics?site_id=missing").status_code, 404
            )
            self.assertEqual(
                client.get("/capacity/metrics?window_seconds=0").status_code, 400
            )

    def test_metrics_and_stats_cache_scope_and_cardinality_controls(self) -> None:
        self._register_all()
        self.leases.acquire_lease("front_door", "site-a", "edge-a", now=self.now[0])
        self.insert_mock_event("cache-evt-1", camera="front_door")
        self.insert_mock_event("cache-evt-2", camera="back_yard")
        stats_emitter = Mock()
        stats_snapshot = {
            "cameras": {
                "front_door": {"camera_fps": 5},
                "garage": {"camera_fps": 1},
                "back_yard": {"camera_fps": 2},
            },
            "service": {"last_updated": 100},
        }
        stats_emitter.get_latest_stats.return_value = stats_snapshot
        self.app.stats_emitter = stats_emitter
        import myVision.api.app as app_module

        with AuthTestClient(self.app) as client:
            event_count_calls = [0]
            original_event_counts = app_module._query_event_metric_counts

            def counting_event_counts() -> list[dict]:
                event_count_calls[0] += 1
                return original_event_counts()

            with patch.object(
                app_module,
                "_query_event_metric_counts",
                side_effect=counting_event_counts,
            ):
                first_metrics = client.get("/metrics")
                self.assertEqual(first_metrics.status_code, 200)
                self.assertEqual(first_metrics.headers["x-metrics-cache"], "miss")
                self.assertIn(
                    'frigate_camera_events{camera="front_door",label="Mock"} 1.0',
                    first_metrics.text,
                )
                second_metrics = client.get("/metrics")
                self.assertEqual(second_metrics.status_code, 200)
                self.assertEqual(second_metrics.headers["x-metrics-cache"], "hit")
            self.assertEqual(event_count_calls[0], 1)
            cache_after_metrics = client.get("/metrics/cache").json()
            self.assertEqual(cache_after_metrics["cache"]["misses"], 1)
            self.assertEqual(cache_after_metrics["cache"]["hits"], 1)
            self.assertEqual(cache_after_metrics["event_metric_series_limit"], 2000)
            self.assertEqual(
                cache_after_metrics["event_metric_labels_per_camera_limit"], 100
            )

            capacity_calls = [0]
            original_capacity = app_module.collect_capacity_metrics

            def counting_capacity(*args, **kwargs):
                capacity_calls[0] += 1
                return original_capacity(*args, **kwargs)

            with patch.object(
                app_module,
                "collect_capacity_metrics",
                side_effect=counting_capacity,
            ):
                first_capacity = client.get("/capacity/metrics")
                self.assertEqual(first_capacity.status_code, 200)
                self.assertEqual(first_capacity.headers["x-metrics-cache"], "miss")
                self.assertFalse(first_capacity.json()["cache_hit"])
                second_capacity = client.get("/capacity/metrics")
                self.assertEqual(second_capacity.status_code, 200)
                self.assertEqual(second_capacity.headers["x-metrics-cache"], "hit")
                self.assertTrue(second_capacity.json()["cache_hit"])
            self.assertEqual(capacity_calls[0], 1)
            cache_after_capacity = client.get("/metrics/cache").json()
            self.assertEqual(cache_after_capacity["cache"]["misses"], 2)
            self.assertEqual(cache_after_capacity["cache"]["hits"], 2)

            all_stats = client.get("/stats")
            self.assertEqual(all_stats.status_code, 200)
            self.assertEqual(all_stats.json(), stats_snapshot)
            site_stats = client.get("/stats?site_id=site-a")
            self.assertEqual(site_stats.status_code, 200)
            site_stats_body = site_stats.json()
            self.assertEqual(
                sorted(site_stats_body["cameras"]), ["front_door", "garage"]
            )
            self.assertEqual(site_stats_body["scope"]["site_id"], "site-a")
            self.assertEqual(
                site_stats_body["scope"]["camera_ids"], ["front_door", "garage"]
            )
            repeated_site_stats = client.get("/stats?site_id=site-a")
            self.assertEqual(repeated_site_stats.headers["x-metrics-cache"], "hit")
            node_stats = client.get("/stats?node_id=edge-a")
            self.assertEqual(sorted(node_stats.json()["cameras"]), ["front_door"])
            camera_stats = client.get("/stats?camera_id=back_yard")
            self.assertEqual(list(camera_stats.json()["cameras"]), ["back_yard"])
            self.assertEqual(client.get("/stats?site_id=missing").status_code, 404)
            self.assertEqual(client.get("/stats?node_id=missing").status_code, 404)
            self.assertEqual(client.get("/stats?camera_id=missing").status_code, 404)

    def test_capacity_summary_alerts_and_scope_filters(self) -> None:
        self._register_all()
        self.app.frigate_config.sites[
            "site-a"
        ].capacity_alert_thresholds = CapacityAlertThresholdsConfig(
            event_rate=0.0001,
            capacity_ratio=0.01,
            embedding_latency_ms=1.0,
            retention_warning_days=90,
        )
        self.leases.acquire_lease("front_door", "site-a", "edge-a", now=self.now[0])
        self.registry.heartbeat(
            "edge-a",
            now=self.now[0],
            runtime_status={"embedding_latency_ms": 25.0, "gpu_utilization": 0.5},
        )
        now = time.time()
        self.insert_mock_event("alert-evt-1", start_time=now - 20, camera="front_door")
        self.insert_mock_event("alert-evt-2", start_time=now - 10, camera="front_door")
        Recordings.insert(
            id="alert-rec-1",
            path="alert-rec-1",
            camera="front_door",
            start_time=now - 100,
            end_time=now - 80,
            duration=20,
            segment_size=100.0,
            motion=0,
        ).execute()
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/capacity/summary?site_id=site-a&window_seconds=3600"
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["x-metrics-cache"], "miss")
            body = response.json()
            self.assertEqual(body["view"], "capacity-retention")
            self.assertEqual(body["filters"]["site_id"], "site-a")
            self.assertEqual([item["site_id"] for item in body["sites"]], ["site-a"])
            self.assertEqual(
                sorted(item["node_id"] for item in body["nodes"]),
                ["edge-a", "edge-b"],
            )
            self.assertEqual(body["cameras"][0]["camera_id"], "front_door")
            alert_types = {item["type"] for item in body["alerts"]}
            self.assertIn("event_rate_exceeded", alert_types)
            self.assertIn("capacity_ratio_exceeded", alert_types)
            self.assertIn("embedding_latency_exceeded", alert_types)
            self.assertIn("retention_below_target", alert_types)
            self.assertGreater(body["alert_count"], 0)
            self.assertGreater(body["alerts_by_severity"]["warning"], 0)
            for alert in body["alerts"]:
                for field in (
                    "alert_id",
                    "type",
                    "severity",
                    "scope",
                    "site_id",
                    "metric",
                    "current",
                    "threshold",
                    "unit",
                    "message",
                    "affected_node_ids",
                    "affected_site_id",
                ):
                    self.assertIn(field, alert)
                self.assertEqual(alert["affected_site_id"], "site-a")
            node_alert = next(
                item for item in body["nodes"] if item["node_id"] == "edge-a"
            )
            self.assertTrue(node_alert["has_alerts"])
            self.assertGreater(node_alert["alert_count"], 0)
            site_alert = body["sites"][0]
            self.assertTrue(site_alert["has_alerts"])
            self.assertIn("edge-a", site_alert["node_ids"])
            retention_alert = next(
                item
                for item in body["alerts"]
                if item["type"] == "retention_below_target"
            )
            self.assertLess(retention_alert["current"], 90.0)
            self.assertEqual(retention_alert["threshold"], 90.0)
            self.assertEqual(retention_alert["unit"], "days")

            alerts_response = client.get(
                "/capacity/alerts?site_id=site-a&window_seconds=3600"
            )
            self.assertEqual(alerts_response.status_code, 200)
            self.assertEqual(alerts_response.headers["x-metrics-cache"], "hit")
            alerts_body = alerts_response.json()
            self.assertTrue(alerts_body["cache_hit"])
            self.assertEqual(alerts_body["alert_count"], body["alert_count"])
            self.assertEqual(alerts_body["count"], body["alert_count"])
            self.assertEqual(alerts_body["total"], body["alert_count"])
            self.assertEqual(
                [item["alert_id"] for item in alerts_body["alerts"]],
                [item["alert_id"] for item in body["alerts"]],
            )

            node_alerts = client.get(
                "/capacity/alerts?node_id=edge-a&window_seconds=3600"
            )
            self.assertEqual(node_alerts.status_code, 200)
            node_body = node_alerts.json()
            self.assertGreater(node_body["alert_count"], 0)
            self.assertTrue(
                all(
                    "edge-a" in alert["affected_node_ids"]
                    and alert["affected_site_id"] == "site-a"
                    for alert in node_body["alerts"]
                )
            )
            self.assertEqual(node_body["filters"]["node_id"], "edge-a")

            site_b_alerts = client.get(
                "/capacity/alerts?site_id=site-b&window_seconds=3600"
            )
            self.assertEqual(site_b_alerts.status_code, 200)
            self.assertEqual(site_b_alerts.json()["alerts"], [])
            self.assertEqual(site_b_alerts.json()["alert_count"], 0)

            self.assertEqual(
                client.get("/capacity/summary?site_id=missing").status_code, 404
            )
            self.assertEqual(
                client.get("/capacity/alerts?camera_id=missing").status_code, 404
            )
            self.assertEqual(
                client.get("/capacity/alerts?window_seconds=0").status_code, 400
            )


if __name__ == "__main__":
    unittest.main()
