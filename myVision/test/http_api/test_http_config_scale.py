"""API tests for versioned, scoped config and node desired state."""

import copy
import json
import time
import unittest
from typing import Any

from myVision.api.config_util import swap_runtime_config
from myVision.config import FrigateConfig
from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.leases import CameraLeaseManager
from myVision.scale.ws_subscriptions import (
    CONFIG_CHANGE_TOPIC,
    WebSocketSubscriptionManager,
)
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


def _wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for config change notification")


class _FakeWebSocket:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def send(self, message: str) -> None:
        self.messages.append(json.loads(message))


class TestHttpConfigScale(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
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
        self.app = super().create_app()

    def test_config_etag_and_conditional_get(self) -> None:
        with AuthTestClient(self.app) as client:
            response = client.get("/config")
            self.assertEqual(response.status_code, 200)
            etag = response.headers["etag"]
            self.assertEqual(response.headers["x-config-version"], "1")
            self.assertIn("front_door", response.json()["cameras"])

            cached = client.get("/config", headers={"If-None-Match": etag})
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(cached.headers["etag"], etag)
            self.assertEqual(cached.content, b"")

    def test_config_scope_trims_resources_and_validates(self) -> None:
        with AuthTestClient(self.app) as client:
            site_response = client.get("/config", params={"site": "site-a"})
            self.assertEqual(site_response.status_code, 200)
            site_body = site_response.json()
            self.assertEqual(set(site_body["cameras"]), {"front_door", "garage"})
            self.assertEqual(set(site_body["sites"]), {"site-a"})
            self.assertEqual(set(site_body["edge_nodes"]), {"edge-a"})

            camera_response = client.get(
                "/config", params={"camera": "front_door", "site": "site-a"}
            )
            self.assertEqual(camera_response.status_code, 200)
            camera_body = camera_response.json()
            self.assertEqual(set(camera_body["cameras"]), {"front_door"})
            self.assertEqual(set(camera_body["sites"]), {"site-a"})
            self.assertEqual(set(camera_body["edge_nodes"]), {"edge-a"})

            self.assertEqual(
                client.get("/config", params={"camera": "missing"}).status_code, 404
            )
            self.assertEqual(
                client.get("/config", params={"site": "missing"}).status_code, 404
            )
            self.assertEqual(
                client.get(
                    "/config", params={"camera": "front_door", "site": "site-b"}
                ).status_code,
                404,
            )

    def test_version_changes_and_conditional_refresh(self) -> None:
        with AuthTestClient(self.app) as client:
            version_one = client.get("/config/version")
            self.assertEqual(version_one.status_code, 200)
            self.assertEqual(version_one.json()["version"], 1)
            etag_one = version_one.json()["etag"]
            self.assertEqual(
                client.get("/config", headers={"If-None-Match": etag_one}).status_code,
                304,
            )

            changed = copy.deepcopy(self.minimal_config)
            changed["cameras"]["back_yard"]["detect"]["fps"] = 10
            changed["sites"]["site-a"]["name"] = "Site A Renamed"
            swap_runtime_config(self.app, FrigateConfig(**changed))

            version_two = client.get("/config/version")
            self.assertEqual(version_two.json()["version"], 2)
            self.assertNotEqual(version_two.json()["etag"], etag_one)

            refreshed = client.get("/config", headers={"If-None-Match": etag_one})
            self.assertEqual(refreshed.status_code, 200)
            self.assertEqual(refreshed.headers["x-config-version"], "2")
            self.assertEqual(
                refreshed.json()["cameras"]["back_yard"]["detect"]["fps"], 10
            )

            changes = client.get("/config/changes", params={"since": 1})
            self.assertEqual(changes.status_code, 200)
            body = changes.json()
            self.assertFalse(body["full_reload"])
            paths = {entry["path"] for entry in body["changes"]}
            self.assertIn("cameras.back_yard.detect.fps", paths)
            self.assertIn("sites.site-a.name", paths)

            scoped = client.get(
                "/config/changes", params={"since": 1, "site": "site-a"}
            ).json()
            scoped_paths = {entry["path"] for entry in scoped["changes"]}
            self.assertIn("sites.site-a.name", scoped_paths)
            self.assertNotIn("cameras.back_yard.detect.fps", scoped_paths)

            full = client.get("/config/changes", params={"since": 0}).json()
            self.assertTrue(full["full_reload"])
            self.assertEqual(full["changes"], [])

    def test_config_change_notification_is_scoped_and_versioned(self) -> None:
        manager = WebSocketSubscriptionManager(
            self.app.frigate_config, self.app.event_bus
        )
        subscription = self.app.event_bus.subscribe("*", manager.handle_bus_message)
        camera_ws = _FakeWebSocket()
        site_ws = _FakeWebSocket()
        other_ws = _FakeWebSocket()
        try:
            manager.handle_message(
                camera_ws,
                {
                    "type": "subscribe",
                    "subscription_id": "camera-sub",
                    "scope": {
                        "cameras": ["back_yard"],
                        "topics": [CONFIG_CHANGE_TOPIC],
                    },
                },
            )
            manager.handle_message(
                site_ws,
                {
                    "type": "subscribe",
                    "subscription_id": "site-sub",
                    "scope": {
                        "sites": ["site-a"],
                        "topics": [CONFIG_CHANGE_TOPIC],
                    },
                },
            )
            manager.handle_message(
                other_ws,
                {
                    "type": "subscribe",
                    "subscription_id": "front-sub",
                    "scope": {
                        "cameras": ["front_door"],
                        "topics": [CONFIG_CHANGE_TOPIC],
                    },
                },
            )
            self.assertEqual(camera_ws.messages[0]["type"], "snapshot")
            self.assertEqual(camera_ws.messages[0]["version"], 0)

            changed = copy.deepcopy(self.minimal_config)
            changed["cameras"]["back_yard"]["detect"]["fps"] = 10
            changed["sites"]["site-a"]["name"] = "Site A Renamed"
            swap_runtime_config(self.app, FrigateConfig(**changed))

            _wait_for(
                lambda: (
                    any(message["type"] == "delta" for message in camera_ws.messages)
                    and any(message["type"] == "delta" for message in site_ws.messages)
                )
            )
            camera_deltas = [
                message for message in camera_ws.messages if message["type"] == "delta"
            ]
            site_deltas = [
                message for message in site_ws.messages if message["type"] == "delta"
            ]
            other_deltas = [
                message for message in other_ws.messages if message["type"] == "delta"
            ]
            self.assertEqual(len(camera_deltas), 1)
            self.assertEqual(camera_deltas[0]["topic"], CONFIG_CHANGE_TOPIC)
            self.assertEqual(camera_deltas[0]["camera_id"], "back_yard")
            self.assertEqual(camera_deltas[0]["site_id"], "site-b")
            camera_payload = camera_deltas[0]["payload"]
            self.assertEqual(camera_payload["version"], 2)
            self.assertTrue(camera_payload["etag"])
            camera_paths = {entry["path"] for entry in camera_payload["changes"]}
            self.assertIn("cameras.back_yard.detect.fps", camera_paths)
            self.assertNotIn("sites.site-a.name", camera_paths)

            self.assertEqual(len(site_deltas), 1)
            site_payload = site_deltas[0]["payload"]
            self.assertEqual(site_payload["version"], 2)
            self.assertEqual(site_payload["site_id"], "site-a")
            site_paths = {entry["path"] for entry in site_payload["changes"]}
            self.assertIn("sites.site-a.name", site_paths)
            self.assertNotIn("cameras.back_yard.detect.fps", site_paths)

            self.assertEqual(len(other_deltas), 1)
            other_payload = other_deltas[0]["payload"]
            self.assertEqual(other_payload["site_id"], "site-a")
            other_paths = {entry["path"] for entry in other_payload["changes"]}
            self.assertNotIn("cameras.back_yard.detect.fps", other_paths)
        finally:
            subscription.close()
            manager.close()

    def test_node_desired_state_api(self) -> None:
        lease_manager = CameraLeaseManager(":memory:")
        self.addCleanup(lease_manager.close)
        self.app.lease_manager = lease_manager
        lease_manager.acquire_lease("front_door", "site-a", "edge-a")
        lease_manager.acquire_lease("garage", "site-a", "edge-a")
        with AuthTestClient(self.app) as client:
            response = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(response.status_code, 200)
            etag = response.headers["etag"]
            self.assertEqual(response.headers["x-config-version"], "1")
            body = response.json()
            self.assertEqual(body["node_id"], "edge-a")
            self.assertEqual(body["site_id"], "site-a")
            self.assertEqual(body["etag"], etag)
            self.assertEqual(
                [camera["camera_id"] for camera in body["cameras"]],
                ["front_door", "garage"],
            )
            self.assertEqual(response.headers["x-desired-version"], "1")
            self.assertEqual(body["desired_version"], 1)
            base = self.app.config_state.render_desired_state("edge-a")
            for key in (
                "node_id",
                "site_id",
                "etag",
                "config_version",
                "node",
                "cameras",
            ):
                self.assertEqual(body[key], base[key])
            self.assertEqual(
                [allocation["camera_id"] for allocation in body["camera_allocations"]],
                ["front_door", "garage"],
            )
            self.assertIn("lease", body)

            cached = client.get(
                "/nodes/edge-a/desired-state",
                headers={"If-None-Match": etag},
            )
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(
                client.get("/nodes/missing/desired-state").status_code, 404
            )
            viewer = client.get(
                "/nodes/edge-a/desired-state",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)


if __name__ == "__main__":
    unittest.main()
