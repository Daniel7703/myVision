"""HTTP API tests for versioned desired state, acknowledgements, and status."""

from __future__ import annotations

import copy
import unittest

from myVision.api.config_util import swap_runtime_config
from myVision.config import FrigateConfig
from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.desired_state import DesiredStateManager
from myVision.scale.leases import CameraLeaseManager
from myVision.scale.node_registry import NodeRegistry
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleDesiredState(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.now = [1000.0]
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "sites": {
                "site-a": {"name": "Site A", "semantic_search": {"enabled": True}},
                "site-b": {"name": "Site B"},
            },
            "edge_nodes": {
                "edge-a": {"site": "site-a", "capabilities": ["gpu"]},
                "edge-b": {"site": "site-b", "capabilities": ["npu"]},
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
        self.manager = DesiredStateManager(
            ":memory:",
            clock=lambda: self.now[0],
            node_registry=self.registry,
        )
        self.addCleanup(self.manager.close)
        self.lease_manager = CameraLeaseManager(":memory:")
        self.addCleanup(self.lease_manager.close)
        self.app = super().create_app()
        self.app.node_registry = self.registry
        self.app.desired_state_manager = self.manager
        self.app.lease_manager = self.lease_manager

    def test_delivery_apply_ack_stale_rejection_and_failure_status(self) -> None:
        with AuthTestClient(self.app) as client:
            registered = client.post(
                "/nodes/register",
                json={
                    "node_id": "edge-a",
                    "site_id": "site-a",
                    "version": "1.0.0",
                    "capabilities": ["gpu"],
                },
            )
            self.assertEqual(registered.status_code, 200)
            self.lease_manager.acquire_lease("front_door", "site-a", "edge-a")
            self.lease_manager.acquire_lease("garage", "site-a", "edge-a")

            desired = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(desired.status_code, 200)
            etag = desired.headers["etag"]
            self.assertEqual(desired.headers["x-config-version"], "1")
            self.assertEqual(desired.headers["x-desired-version"], "1")
            payload = desired.json()
            self.assertEqual(payload["desired_version"], 1)
            self.assertEqual(
                [camera["camera_id"] for camera in payload["cameras"]],
                ["front_door", "garage"],
            )
            self.assertEqual(
                [
                    allocation["camera_id"]
                    for allocation in payload["camera_allocations"]
                ],
                ["front_door", "garage"],
            )
            self.assertIsNone(payload["lease"])

            cached = client.get(
                "/nodes/edge-a/desired-state",
                headers={"If-None-Match": etag},
            )
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(cached.headers["x-desired-version"], "1")

            pending = client.get("/nodes/edge-a/desired-state/status")
            self.assertEqual(pending.status_code, 200)
            pending_body = pending.json()
            self.assertEqual(pending_body["desired_version"], 1)
            self.assertIsNone(pending_body["applied_version"])
            self.assertEqual(pending_body["convergence_state"], "pending")
            self.assertFalse(pending_body["converged"])
            self.assertEqual(
                pending_body["pending_changes"],
                ["cameras", "node", "node_id", "site_id"],
            )
            conditions = {
                condition["type"]: condition for condition in pending_body["conditions"]
            }
            self.assertEqual(conditions["Converged"]["status"], "False")
            self.assertEqual(conditions["Converged"]["reason"], "pending")
            self.assertEqual(conditions["NodeConnected"]["status"], "True")
            self.assertEqual(conditions["NodeConnected"]["reason"], "HeartbeatActive")

            applying = client.post(
                "/nodes/edge-a/desired-state/report",
                json={"version": 1, "state": "applying"},
            )
            self.assertEqual(applying.status_code, 200)
            self.assertEqual(applying.json()["convergence_state"], "applying")
            self.assertFalse(applying.json()["converged"])

            acknowledged = client.post(
                "/nodes/edge-a/desired-state/ack",
                json={"applied_version": 1},
            )
            self.assertEqual(acknowledged.status_code, 200)
            ack_body = acknowledged.json()
            self.assertEqual(ack_body["desired_version"], 1)
            self.assertEqual(ack_body["applied_version"], 1)
            self.assertEqual(ack_body["convergence_state"], "converged")
            self.assertTrue(ack_body["converged"])
            self.assertEqual(ack_body["pending_changes"], [])
            ack_conditions = {
                condition["type"]: condition for condition in ack_body["conditions"]
            }
            self.assertEqual(ack_conditions["Converged"]["status"], "True")

            changed = copy.deepcopy(self.minimal_config)
            changed["cameras"]["garage"]["detect"]["fps"] = 10
            swap_runtime_config(self.app, FrigateConfig(**changed))

            desired_v2 = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(desired_v2.status_code, 200)
            self.assertEqual(desired_v2.headers["x-config-version"], "2")
            self.assertEqual(desired_v2.headers["x-desired-version"], "2")
            self.assertEqual(desired_v2.json()["desired_version"], 2)
            pending_v2 = client.get("/nodes/edge-a/desired-state/status").json()
            self.assertEqual(pending_v2["desired_version"], 2)
            self.assertEqual(pending_v2["applied_version"], 1)
            self.assertEqual(pending_v2["convergence_state"], "pending")
            self.assertEqual(pending_v2["pending_changes"], ["cameras"])
            self.assertFalse(pending_v2["converged"])

            stale = client.post(
                "/nodes/edge-a/desired-state/report",
                json={"version": 1, "state": "converged"},
            )
            self.assertEqual(stale.status_code, 409)
            self.assertIn("older than desired version 2", stale.json()["detail"])

            failed = client.post(
                "/nodes/edge-a/desired-state/report",
                json={
                    "version": 2,
                    "state": "apply_failed",
                    "applied_version": 1,
                    "error": "camera config rejected by supervisor",
                },
            )
            self.assertEqual(failed.status_code, 200)
            failed_body = failed.json()
            self.assertEqual(failed_body["convergence_state"], "apply_failed")
            self.assertEqual(failed_body["applied_version"], 1)
            self.assertEqual(
                failed_body["error"], "camera config rejected by supervisor"
            )
            self.assertEqual(failed_body["pending_changes"], ["cameras"])
            failed_conditions = {
                condition["type"]: condition for condition in failed_body["conditions"]
            }
            self.assertEqual(failed_conditions["Converged"]["status"], "False")
            self.assertEqual(failed_conditions["Converged"]["reason"], "apply_failed")

            rejected = client.post(
                "/nodes/edge-a/desired-state/report",
                json={
                    "desired_version": 2,
                    "convergence_state": "config_rejected",
                    "error": "invalid policy",
                },
            )
            self.assertEqual(rejected.status_code, 200)
            self.assertEqual(rejected.json()["convergence_state"], "config_rejected")
            self.assertEqual(rejected.json()["error"], "invalid policy")

            ack_v2 = client.post(
                "/nodes/edge-a/desired-state/report",
                json={"desired_version": 2},
            )
            self.assertEqual(ack_v2.status_code, 200)
            self.assertEqual(ack_v2.json()["applied_version"], 2)
            self.assertEqual(ack_v2.json()["convergence_state"], "converged")
            self.assertTrue(ack_v2.json()["converged"])

            self.now[0] = 1020.0
            lost = client.get("/nodes/edge-a/desired-state/status")
            self.assertEqual(lost.status_code, 200)
            lost_body = lost.json()
            self.assertEqual(lost_body["convergence_state"], "node_lost")
            self.assertFalse(lost_body["converged"])
            lost_conditions = {
                condition["type"]: condition for condition in lost_body["conditions"]
            }
            self.assertEqual(lost_conditions["NodeConnected"]["status"], "False")
            self.assertEqual(
                lost_conditions["NodeConnected"]["reason"], "HeartbeatTimeout"
            )
            self.assertEqual(lost_conditions["Converged"]["reason"], "node_lost")

            heartbeat = client.post("/nodes/edge-a/heartbeat", json={"healthy": True})
            self.assertEqual(heartbeat.status_code, 200)
            recovered = client.get("/nodes/edge-a/desired-state/status").json()
            self.assertEqual(recovered["convergence_state"], "converged")
            self.assertTrue(recovered["converged"])

            self.assertEqual(
                client.post(
                    "/nodes/edge-a/desired-state/report",
                    json={"version": 99, "state": "converged"},
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/nodes/edge-a/desired-state/report",
                    json={"version": 2, "state": "not-a-state"},
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/nodes/edge-a/desired-state/ack",
                    json={},
                ).status_code,
                400,
            )
            self.assertEqual(
                client.get("/nodes/missing/desired-state/status").status_code, 404
            )
            self.assertEqual(
                client.post(
                    "/nodes/missing/desired-state/ack",
                    json={"applied_version": 1},
                ).status_code,
                404,
            )
            viewer = client.get(
                "/nodes/edge-a/desired-state/status",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)


if __name__ == "__main__":
    unittest.main()
