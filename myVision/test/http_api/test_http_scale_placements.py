"""HTTP API tests for camera placement management."""

from __future__ import annotations

import unittest

from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.desired_state import DesiredStateManager
from myVision.scale.leases import CameraLeaseManager
from myVision.scale.node_registry import NodeRegistry
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScalePlacements(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.now = [1000.0]
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "capacity_budget": {"reserved_ratio": 0.0},
            "sites": {"site-a": {"name": "Site A"}},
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
            },
            "cameras": {
                "front": {
                    "site": "site-a",
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                },
                "garage": {
                    "site": "site-a",
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                    "placement": {"preferred_node_id": "edge-b"},
                },
                "nosource": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.3:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                },
            },
        }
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
        self.desired_manager = DesiredStateManager(
            ":memory:",
            clock=lambda: self.now[0],
            node_registry=self.registry,
        )
        self.addCleanup(self.desired_manager.close)
        self.app = super().create_app()
        self.app.node_registry = self.registry
        self.app.lease_manager = self.leases
        self.app.desired_state_manager = self.desired_manager
        for node_id in ("edge-a", "edge-b"):
            self.registry.register_node(
                node_id,
                site_id="site-a",
                version="1.0.0",
                capabilities=["gpu"],
                now=self.now[0],
            )

    def test_auth_list_assign_idempotency_conflict_and_filters(self) -> None:
        with AuthTestClient(self.app) as client:
            unauthenticated = client.get(
                "/placements",
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauthenticated.status_code, 401)
            self.assertEqual(unauthenticated.json()["error"]["code"], "unauthorized")
            viewer = client.get(
                "/placements",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)

            listed = client.get("/placements")
            self.assertEqual(listed.status_code, 200)
            body = listed.json()
            self.assertEqual(body["total"], 3)
            self.assertEqual(
                [item["camera_id"] for item in body["placements"]],
                ["front", "garage", "nosource"],
            )
            by_site = client.get("/placements", params={"site_id": "site-a"})
            self.assertEqual(by_site.status_code, 200)
            self.assertEqual(
                [item["camera_id"] for item in by_site.json()["placements"]],
                ["front", "garage"],
            )
            garage = next(
                item for item in body["placements"] if item["camera_id"] == "garage"
            )
            self.assertEqual(garage["state"], "unassigned")
            self.assertEqual(garage["preferred_node_id"], "edge-b")
            self.assertIsNone(garage["node_id"])

            assigned = client.post(
                "/placements",
                json={"camera_id": "front", "node_id": "edge-a"},
            )
            self.assertEqual(assigned.status_code, 200)
            assigned_body = assigned.json()
            self.assertTrue(assigned_body["success"])
            self.assertTrue(assigned_body["created"])
            placement = assigned_body["placement"]
            self.assertEqual(placement["state"], "active")
            self.assertEqual(placement["node_id"], "edge-a")
            self.assertEqual(placement["epoch"], 1)

            repeated = client.post(
                "/placements",
                json={"camera_id": "front", "node_id": "edge-a"},
            )
            self.assertEqual(repeated.status_code, 200)
            self.assertFalse(repeated.json()["created"])
            self.assertEqual(repeated.json()["placement"]["epoch"], 1)

            conflict = client.post(
                "/placements",
                json={"camera_id": "front", "node_id": "edge-b"},
            )
            self.assertEqual(conflict.status_code, 409)
            self.assertEqual(conflict.json()["error"]["code"], "placement_conflict")

            active = client.get(
                "/placements", params={"node_id": "edge-a", "state": "active"}
            )
            self.assertEqual(
                [item["camera_id"] for item in active.json()["placements"]], ["front"]
            )
            paged = client.get("/placements", params={"limit": 1})
            self.assertEqual(paged.json()["count"], 1)
            self.assertEqual(paged.json()["total"], 3)
            cursor = paged.json()["next_cursor"]
            self.assertIsNotNone(cursor)
            second = client.get("/placements", params={"limit": 1, "cursor": cursor})
            self.assertEqual(second.json()["placements"][0]["camera_id"], "garage")

            missing_camera = client.post(
                "/placements", json={"camera_id": "missing", "node_id": "edge-a"}
            )
            self.assertEqual(missing_camera.status_code, 404)
            self.assertEqual(missing_camera.json()["error"]["code"], "not_found")
            missing_node = client.post(
                "/placements", json={"camera_id": "garage", "node_id": "missing"}
            )
            self.assertEqual(missing_node.status_code, 404)
            bad_body = client.post("/placements", json={"camera_id": ""})
            self.assertEqual(bad_body.status_code, 400)
            self.assertEqual(bad_body.json()["error"]["code"], "validation_error")
            no_site = client.post("/placements", json={"camera_id": "nosource"})
            self.assertEqual(no_site.status_code, 400)
            self.assertEqual(no_site.json()["error"]["code"], "validation_error")
            bad_state = client.get("/placements", params={"state": "bogus"})
            self.assertEqual(bad_state.status_code, 400)
            self.assertEqual(bad_state.json()["error"]["code"], "validation_error")

    def test_desired_state_release_and_migration_compatibility(self) -> None:
        with AuthTestClient(self.app) as client:
            assigned = client.post(
                "/placements",
                json={"camera_id": "front", "node_id": "edge-a"},
            )
            self.assertEqual(assigned.status_code, 200)
            epoch = assigned.json()["placement"]["epoch"]

            desired = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(desired.status_code, 200)
            self.assertEqual(
                [camera["camera_id"] for camera in desired.json()["cameras"]],
                ["front"],
            )
            self.assertEqual(
                [item["camera_id"] for item in desired.json()["camera_allocations"]],
                ["front"],
            )

            wrong_epoch = client.delete(
                "/placements/front", params={"expected_epoch": epoch + 1}
            )
            self.assertEqual(wrong_epoch.status_code, 409)
            self.assertEqual(wrong_epoch.json()["error"]["code"], "lease_conflict")
            self.assertEqual(wrong_epoch.json()["error"]["current_epoch"], epoch)

            migrated = client.post(
                "/migrations",
                json={"camera_id": "front", "target_node_id": "edge-b"},
            )
            self.assertEqual(migrated.status_code, 200)
            migrated_body = migrated.json()
            self.assertEqual(migrated_body["camera_id"], "front")
            self.assertTrue(migrated_body["migrated"])
            self.assertEqual(migrated_body["to_node_id"], "edge-b")
            self.assertEqual(migrated_body["to_epoch"], 2)
            source_state = client.get("/nodes/edge-a/desired-state").json()
            target_state = client.get("/nodes/edge-b/desired-state").json()
            self.assertEqual(source_state["cameras"], [])
            self.assertEqual(source_state["camera_allocations"], [])
            self.assertEqual(
                [camera["camera_id"] for camera in target_state["cameras"]], ["front"]
            )

            unleased_migration = client.post(
                "/migrations", json={"camera_id": "garage"}
            )
            self.assertEqual(unleased_migration.status_code, 404)

            released = client.delete("/placements/front", params={"expected_epoch": 2})
            self.assertEqual(released.status_code, 200)
            released_body = released.json()
            self.assertTrue(released_body["released"])
            self.assertEqual(released_body["node_id"], "edge-b")
            self.assertEqual(released_body["epoch"], 2)
            self.assertEqual(released_body["placement"]["state"], "released")
            after_release = client.get("/nodes/edge-b/desired-state").json()
            self.assertEqual(after_release["cameras"], [])
            self.assertEqual(after_release["camera_allocations"], [])

            missing = client.delete("/placements/front")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["error"]["code"], "not_found")

            reassign = client.post("/migrations/reassign", json={})
            self.assertEqual(reassign.status_code, 200)
            self.assertEqual(reassign.json()["results"], [])
            self.assertEqual(reassign.json()["unresolved_interruptions"], [])

    def test_service_unavailable_returns_503_structured_error(self) -> None:
        with AuthTestClient(self.app) as client:
            self.leases.close()
            response = client.post(
                "/placements", json={"camera_id": "front", "node_id": "edge-a"}
            )
            self.assertEqual(response.status_code, 503)
            self.assertEqual(
                response.json()["error"]["code"],
                "placement_unavailable_service",
            )


if __name__ == "__main__":
    unittest.main()
