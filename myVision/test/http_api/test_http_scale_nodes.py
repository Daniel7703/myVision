"""HTTP API tests for edge node registration, capabilities, and heartbeats."""

from __future__ import annotations

import unittest

from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.leases import CameraLeaseManager, LeaseState
from myVision.scale.node_registry import NodeRegistry
from myVision.scale.ownership import OwnershipCoordinator
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleNodes(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.now = [1000.0]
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
        self.app.lease_manager = self.leases
        self.coordinator = OwnershipCoordinator(
            node_registry=self.registry,
            lease_manager=self.leases,
            config=self.app.frigate_config,
            clock=lambda: self.now[0],
        )
        self.addCleanup(self.coordinator.close)
        self.app.ownership_coordinator = self.coordinator

    def test_register_stable_identity_and_query_node(self) -> None:
        with AuthTestClient(self.app) as client:
            registration = {
                "node_id": "edge-a",
                "site_id": "site-1",
                "version": "1.2.0",
                "capabilities": ["gpu", "h265"],
                "embedding_models": ["clip-vit", "siglip"],
                "stream_capacity": 32,
                "capacity": {
                    "cpu_cores": 16,
                    "memory_bytes": 64 * 1024**3,
                    "disk_bytes": 2 * 1024**4,
                    "network_mbps": 1000,
                },
            }
            response = client.post("/nodes/register", json=registration)
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["node_id"], "edge-a")
            self.assertEqual(body["identity"], "edge-a")
            self.assertEqual(body["site_id"], "site-1")
            self.assertEqual(body["version"], "1.2.0")
            self.assertTrue(body["healthy"])
            self.assertEqual(body["state"], "healthy")
            self.assertFalse(body["heartbeat_timed_out"])
            self.assertEqual(body["registered_at"], 1000.0)
            self.assertEqual(body["last_heartbeat_at"], 1000.0)
            capabilities = body["capabilities"]
            self.assertTrue(capabilities["gpu"])
            self.assertFalse(capabilities["npu"])
            self.assertEqual(capabilities["embedding_models"], ["clip-vit", "siglip"])
            self.assertEqual(capabilities["stream_capacity"], 32)
            self.assertEqual(capabilities["cpu_cores"], 16.0)
            self.assertEqual(capabilities["memory_bytes"], 64 * 1024**3)
            self.assertEqual(capabilities["disk_bytes"], 2 * 1024**4)
            self.assertEqual(capabilities["network_mbps"], 1000.0)
            self.assertEqual(capabilities["features"], ["h265"])

            fetched = client.get("/nodes/edge-a")
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(fetched.json(), body)

            self.now[0] = 1005.0
            refreshed = client.post(
                "/nodes/register",
                json={
                    "node_id": "edge-a",
                    "site_id": "site-1",
                    "version": "1.2.1",
                    "capabilities": {"gpu": True, "stream_capacity": 40},
                },
            )
            self.assertEqual(refreshed.status_code, 200)
            refreshed_body = refreshed.json()
            self.assertEqual(refreshed_body["registered_at"], 1000.0)
            self.assertEqual(refreshed_body["last_heartbeat_at"], 1005.0)
            self.assertEqual(refreshed_body["version"], "1.2.1")
            self.assertEqual(refreshed_body["capabilities"]["stream_capacity"], 40)
            listed = client.get("/nodes")
            self.assertEqual(listed.status_code, 200)
            listed_body = listed.json()
            self.assertEqual(listed_body["total"], 1)
            self.assertEqual(listed_body["count"], 1)
            self.assertEqual(listed_body["nodes"][0]["node_id"], "edge-a")

            self.assertEqual(client.get("/nodes/missing").status_code, 404)

    def test_capability_update_listing_and_validation(self) -> None:
        with AuthTestClient(self.app) as client:
            for node_id, site_id in (
                ("edge-b", "site-2"),
                ("edge-a", "site-1"),
                ("edge-c", "site-2"),
            ):
                response = client.post(
                    "/nodes/register",
                    json={
                        "node_id": node_id,
                        "site_id": site_id,
                        "version": "1.0.0",
                        "capabilities": ["npu"],
                    },
                )
                self.assertEqual(response.status_code, 200)

            updated = client.patch(
                "/nodes/edge-a/capabilities",
                json={
                    "capabilities": {
                        "gpu": False,
                        "npu": True,
                        "embedding_models": ["model-b"],
                        "streams": 12,
                    },
                    "capacity": {"disk": 512, "memory": 2048},
                    "version": "2.0.0",
                    "site_id": "site-2",
                },
            )
            self.assertEqual(updated.status_code, 200)
            updated_body = updated.json()
            self.assertEqual(updated_body["node_id"], "edge-a")
            self.assertEqual(updated_body["version"], "2.0.0")
            self.assertEqual(updated_body["site_id"], "site-2")
            self.assertEqual(updated_body["registered_at"], 1000.0)
            capabilities = updated_body["capabilities"]
            self.assertFalse(capabilities["gpu"])
            self.assertTrue(capabilities["npu"])
            self.assertEqual(capabilities["embedding_models"], ["model-b"])
            self.assertEqual(capabilities["stream_capacity"], 12)
            self.assertEqual(capabilities["disk_bytes"], 512)
            self.assertEqual(capabilities["memory_bytes"], 2048)

            put_update = client.put(
                "/nodes/edge-b/capabilities",
                json={"capabilities": ["gpu"], "cpu_cores": 8},
            )
            self.assertEqual(put_update.status_code, 200)
            self.assertTrue(put_update.json()["capabilities"]["gpu"])
            self.assertEqual(put_update.json()["capabilities"]["cpu_cores"], 8.0)

            filtered = client.get("/nodes", params={"site": "site-2"})
            self.assertEqual(filtered.status_code, 200)
            filtered_body = filtered.json()
            self.assertEqual(filtered_body["total"], 3)
            self.assertEqual(
                [node["node_id"] for node in filtered_body["nodes"]],
                ["edge-a", "edge-b", "edge-c"],
            )
            limited = client.get("/nodes", params={"site": "site-2", "limit": 1})
            self.assertEqual(limited.status_code, 200)
            self.assertEqual(limited.json()["total"], 3)
            self.assertEqual(limited.json()["count"], 1)
            self.assertEqual(
                [node["node_id"] for node in limited.json()["nodes"]],
                ["edge-a"],
            )

            self.assertEqual(
                client.patch(
                    "/nodes/missing/capabilities",
                    json={"capabilities": ["gpu"]},
                ).status_code,
                404,
            )
            self.assertEqual(
                client.post(
                    "/nodes/register",
                    json={"node_id": "edge-bad", "capabilities": {"gpu": "yes"}},
                ).status_code,
                400,
            )
            self.assertEqual(
                client.post(
                    "/nodes/register",
                    json={"node_id": "edge-bad", "capabilities": {"bad": True}},
                ).status_code,
                400,
            )
            self.assertEqual(client.get("/nodes", params={"limit": 0}).status_code, 400)
            viewer = client.get(
                "/nodes",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)

    def test_heartbeat_timeout_recovery_and_unhealthy_report(self) -> None:
        with AuthTestClient(self.app) as client:
            response = client.post(
                "/nodes/register",
                json={
                    "node_id": "edge-heartbeat",
                    "site_id": "site-1",
                    "capabilities": ["cpu"],
                },
            )
            self.assertEqual(response.status_code, 200)

            self.now[0] = 1010.5
            stale = client.get("/nodes/edge-heartbeat")
            self.assertEqual(stale.status_code, 200)
            stale_body = stale.json()
            self.assertTrue(stale_body["heartbeat_timed_out"])
            self.assertFalse(stale_body["healthy"])
            self.assertEqual(stale_body["state"], "stale")
            self.assertAlmostEqual(stale_body["heartbeat_age_seconds"], 10.5)

            heartbeat = client.post(
                "/nodes/edge-heartbeat/heartbeat",
                json={"healthy": True},
            )
            self.assertEqual(heartbeat.status_code, 200)
            heartbeat_body = heartbeat.json()
            self.assertTrue(heartbeat_body["healthy"])
            self.assertFalse(heartbeat_body["heartbeat_timed_out"])
            self.assertEqual(heartbeat_body["state"], "healthy")
            self.assertEqual(heartbeat_body["last_heartbeat_at"], 1010.5)

            unhealthy = client.post(
                "/nodes/edge-heartbeat/heartbeat",
                json={"reported_healthy": False},
            )
            self.assertEqual(unhealthy.status_code, 200)
            self.assertFalse(unhealthy.json()["healthy"])
            self.assertFalse(unhealthy.json()["reported_healthy"])
            self.assertEqual(unhealthy.json()["state"], "unhealthy")

            no_body = client.post("/nodes/edge-heartbeat/heartbeat")
            self.assertEqual(no_body.status_code, 200)
            self.assertTrue(no_body.json()["healthy"])
            self.assertEqual(no_body.json()["state"], "healthy")

            self.assertEqual(
                client.post(
                    "/nodes/missing/heartbeat", json={"healthy": True}
                ).status_code,
                404,
            )
            self.assertEqual(
                client.post(
                    "/nodes/edge-heartbeat/heartbeat",
                    json={"healthy": "yes"},
                ).status_code,
                400,
            )

    def test_heartbeat_renews_active_leases_and_does_not_revive_expired(self) -> None:
        with AuthTestClient(self.app) as client:
            registered = client.post(
                "/nodes/register",
                json={"node_id": "edge-heartbeat", "site_id": "site-1"},
            )
            self.assertEqual(registered.status_code, 200)
            lease = self.leases.acquire_lease(
                "front_door", "site-1", "edge-heartbeat", now=self.now[0]
            )

            self.now[0] = 1020.0
            heartbeat = client.post("/nodes/edge-heartbeat/heartbeat")
            self.assertEqual(heartbeat.status_code, 200)
            renewed = self.leases.get_lease("front_door", now=self.now[0])
            self.assertEqual(renewed.state, LeaseState.ACTIVE)
            self.assertEqual(renewed.epoch, lease.epoch)
            self.assertEqual(renewed.expires_at, 1050.0)

            self.now[0] = 1051.0
            heartbeat = client.post("/nodes/edge-heartbeat/heartbeat")
            self.assertEqual(heartbeat.status_code, 200)
            expired = self.leases.get_lease("front_door", now=self.now[0])
            self.assertEqual(expired.state, LeaseState.EXPIRED)
            self.assertEqual(expired.expires_at, 1050.0)

    def test_delete_node_auth_success_and_reregistration(self) -> None:
        with AuthTestClient(self.app) as client:
            for node_id in ("edge-a", "edge-b"):
                registered = client.post(
                    "/nodes/register",
                    json={
                        "node_id": node_id,
                        "site_id": "site-1",
                        "version": "1.0.0",
                    },
                )
                self.assertEqual(registered.status_code, 200)

            viewer = client.delete(
                "/nodes/edge-a",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            self.assertIsNotNone(self.registry.get("edge-a"))

            unauth = client.delete(
                "/nodes/edge-a",
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)
            self.assertIsNotNone(self.registry.get("edge-a"))

            deleted = client.delete("/nodes/edge-a")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(
                deleted.json(),
                {"success": True, "node_id": "edge-a", "deleted": True},
            )
            self.assertEqual(client.get("/nodes/edge-a").status_code, 404)
            listed = client.get("/nodes")
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(
                [node["node_id"] for node in listed.json()["nodes"]], ["edge-b"]
            )
            self.assertEqual(client.post("/nodes/edge-a/heartbeat").status_code, 404)

            missing = client.delete("/nodes/edge-a")
            self.assertEqual(missing.status_code, 404)
            missing_body = missing.json()
            self.assertFalse(missing_body["success"])
            self.assertEqual(missing_body["error"]["code"], "not_found")

            invalid = client.delete("/nodes/bad%20node")
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(invalid.json()["error"]["code"], "validation_error")

            reregistered = client.post(
                "/nodes/register",
                json={
                    "node_id": "edge-a",
                    "site_id": "site-2",
                    "version": "2.0.0",
                },
            )
            self.assertEqual(reregistered.status_code, 200)
            self.assertEqual(reregistered.json()["site_id"], "site-2")
            self.assertEqual(client.get("/nodes/edge-a").status_code, 200)

    def test_delete_node_conflict_for_leases_and_drain(self) -> None:
        with AuthTestClient(self.app) as client:
            for node_id in ("edge-a", "edge-b"):
                response = client.post(
                    "/nodes/register",
                    json={"node_id": node_id, "site_id": "site-1"},
                )
                self.assertEqual(response.status_code, 200)

            lease = self.leases.acquire_lease(
                "front_door", "site-1", "edge-a", now=self.now[0]
            )
            occupied = client.delete("/nodes/edge-a")
            self.assertEqual(occupied.status_code, 409)
            body = occupied.json()
            self.assertFalse(body["success"])
            self.assertEqual(body["error"]["code"], "node_in_use")
            self.assertEqual(body["error"]["node_id"], "edge-a")
            self.assertFalse(body["error"]["draining"])
            self.assertEqual(body["error"]["active_cameras"], ["front_door"])
            self.assertIsNotNone(self.registry.get("edge-a"))

            self.leases.release_lease(
                "front_door", "edge-a", lease.epoch, now=self.now[0]
            )
            history_before = self.leases.list_history("front_door")
            self.registry.set_draining("edge-a", True, now=self.now[0])
            draining = client.delete("/nodes/edge-a")
            self.assertEqual(draining.status_code, 409)
            draining_body = draining.json()
            self.assertEqual(draining_body["error"]["code"], "node_in_use")
            self.assertTrue(draining_body["error"]["draining"])
            self.assertEqual(draining_body["error"]["active_cameras"], [])
            self.assertIsNotNone(self.registry.get("edge-a"))

            cancelled = client.post("/nodes/edge-a/drain/cancel")
            self.assertEqual(cancelled.status_code, 200)
            deleted = client.delete("/nodes/edge-a")
            self.assertEqual(deleted.status_code, 200)
            self.assertIsNone(self.registry.get("edge-a"))
            self.assertEqual(self.leases.list_history("front_door"), history_before)

    def test_delete_node_unavailable_registry(self) -> None:
        with AuthTestClient(self.app) as client:
            registered = client.post(
                "/nodes/register",
                json={"node_id": "edge-a", "site_id": "site-1"},
            )
            self.assertEqual(registered.status_code, 200)
            self.registry.close()
            failed = client.delete("/nodes/edge-a")
            self.assertEqual(failed.status_code, 503)
            body = failed.json()
            self.assertFalse(body["success"])
            self.assertEqual(body["error"]["code"], "registry_unavailable")


if __name__ == "__main__":
    unittest.main()
