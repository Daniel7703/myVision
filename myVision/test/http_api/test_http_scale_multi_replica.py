"""Multi-replica integration tests for stateless control-plane APIs and leases."""

import copy
import time
import unittest

from myVision.api.config_util import swap_runtime_config
from myVision.config import FrigateConfig
from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.background_tasks import TaskLeaseLostError
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleMultiReplica(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "sites": {
                "site-a": {"name": "Site A"},
                "site-b": {"name": "Site B"},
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
                }
            },
            "edge_nodes": {
                "edge-a": {"site": "site-a", "capabilities": ["gpu"]},
            },
        }
        self.app_a = super().create_app(replica_id="replica-a")
        self.app_b = super().create_app(replica_id="replica-b")

    def test_replicas_serve_consistent_config_events_and_updates(self) -> None:
        self.insert_mock_event(id="event1", camera="front_door")
        client_a = AuthTestClient(self.app_a)
        client_b = AuthTestClient(self.app_b)
        try:
            client_a.__enter__()
            client_b.__enter__()
            try:
                config_a = client_a.get("/config")
                config_b = client_b.get("/config")
                self.assertEqual(config_a.status_code, 200)
                self.assertEqual(config_b.status_code, 200)
                self.assertEqual(config_a.json(), config_b.json())

                version_a = client_a.get("/config/version")
                version_b = client_b.get("/config/version")
                self.assertEqual(version_a.status_code, 200)
                self.assertEqual(version_a.json(), version_b.json())
                self.assertEqual(version_a.json()["version"], 1)
                etag_one = version_a.json()["etag"]

                events_a = client_a.get("/events")
                events_b = client_b.get("/events")
                self.assertEqual(events_a.status_code, 200)
                self.assertEqual(events_b.status_code, 200)
                self.assertEqual(events_a.json(), events_b.json())
                self.assertIn("event1", {event["id"] for event in events_a.json()})

                changed_data = copy.deepcopy(self.minimal_config)
                changed_data["cameras"]["front_door"]["detect"]["fps"] = 10
                changed_data["sites"]["site-a"]["name"] = "Site A Updated"
                swap_runtime_config(self.app_a, FrigateConfig(**changed_data))

                refreshed_version = client_b.get("/config/version")
                self.assertEqual(refreshed_version.status_code, 200)
                self.assertEqual(refreshed_version.json()["version"], 2)
                self.assertNotEqual(refreshed_version.json()["etag"], etag_one)

                refreshed_config = client_b.get("/config")
                self.assertEqual(refreshed_config.status_code, 200)
                self.assertEqual(
                    refreshed_config.json()["cameras"]["front_door"]["detect"]["fps"],
                    10,
                )
                self.assertEqual(
                    refreshed_config.json()["sites"]["site-a"]["name"],
                    "Site A Updated",
                )

                changes = client_b.get("/config/changes", params={"since": 1})
                self.assertEqual(changes.status_code, 200)
                self.assertFalse(changes.json()["full_reload"])
                self.assertIn(
                    "cameras.front_door.detect.fps",
                    {change["path"] for change in changes.json()["changes"]},
                )

                conditional = client_b.get(
                    "/config",
                    headers={"If-None-Match": refreshed_version.json()["etag"]},
                )
                self.assertEqual(conditional.status_code, 304)
            finally:
                client_a.__exit__(None, None, None)
                client_b.__exit__(None, None, None)
        finally:
            client_a.close()
            client_b.close()

        # Replica A exits after writing a lease and checkpoint. Replica B must
        # wait for expiry, take over, and resume without repeating processed work.
        self.app_a = super().create_app(replica_id="replica-a")
        self.app_b = super().create_app(replica_id="replica-b")
        client_a = AuthTestClient(self.app_a)
        client_b = AuthTestClient(self.app_b)
        client_a.__enter__()
        client_b.__enter__()
        try:
            coordinator_a = self.app_a.background_task_coordinator
            lease_a = coordinator_a.acquire("replica_cleanup", "replica-a", ttl=0.2)
            assert lease_a is not None
            coordinator_a.save_checkpoint(
                "replica_cleanup",
                "replica-a",
                lease_a.epoch,
                {"processed": ["a", "b"]},
            )

            processed: list[str] = []

            def cleanup(context) -> list[str]:
                payload = context.checkpoint_payload or {}
                items = list(payload.get("processed", []))
                for item in ("a", "b", "c", "d"):
                    if item in items:
                        continue
                    items.append(item)
                    context.save_checkpoint({"processed": items})
                processed.append("ran")
                return items

            self.app_b.background_task_runner.register("replica_cleanup", cleanup)
            while_active = self.app_b.background_task_runner.run_task("replica_cleanup")
            self.assertFalse(while_active.executed)
            self.assertEqual(processed, [])

            client_a.__exit__(None, None, None)
            time.sleep(0.25)
            takeover = self.app_b.background_task_runner.run_task("replica_cleanup")
            self.assertTrue(takeover.executed)
            self.assertEqual(takeover.result, ["a", "b", "c", "d"])
            self.assertEqual(processed, ["ran"])

            with self.assertRaises(TaskLeaseLostError):
                self.app_b.background_task_coordinator.save_checkpoint(
                    "replica_cleanup",
                    "replica-a",
                    lease_a.epoch,
                    {"processed": ["stale"]},
                )
            checkpoint = self.app_b.background_task_coordinator.load_checkpoint(
                "replica_cleanup"
            )
            self.assertIsNotNone(checkpoint)
            assert checkpoint is not None
            self.assertEqual(checkpoint.payload["processed"], ["a", "b", "c", "d"])
        finally:
            client_b.close()
            try:
                client_a.close()
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
