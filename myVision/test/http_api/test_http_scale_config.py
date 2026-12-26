"""HTTP API tests for Site and EdgeNode configuration management."""

from __future__ import annotations

import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from filelock import Timeout
from ruamel.yaml import YAML

from myVision.models import Event, Recordings, ReviewSegment
from myVision.scale.config_state import ConfigState
from myVision.scale.desired_state import DesiredStateManager
from myVision.scale.edge_deployment import (
    EdgeDeploymentError,
    EdgeDeploymentManager,
)
from myVision.scale.leases import CameraLeaseManager
from myVision.scale.node_registry import NodeRegistry
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestHttpScaleConfigManagement(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.now = [1000.0]
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "sites": {
                "site-a": {
                    "name": "Site A",
                    "semantic_search": {"enabled": True},
                    "retention_policy": {"template": "30d"},
                    "capacity_budget": {"max_cameras": 8},
                    "capacity_alert_thresholds": {
                        "event_rate": 10.0,
                        "capacity_ratio": 0.8,
                        "embedding_latency_ms": 200.0,
                        "retention_warning_days": 7,
                    },
                },
                "site-b": {"name": "Site B"},
            },
            "edge_nodes": {
                "edge-a": {
                    "site": "site-a",
                    "capabilities": ["gpu"],
                    "capacity_budget": {"max_cameras": 4},
                },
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
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.config_path = Path(self.temp_dir.name) / "config.yml"
        self._write_yaml(self.minimal_config)
        self.find_config_patch = patch(
            "myVision.api.app.find_config_file",
            return_value=str(self.config_path),
        )
        self.find_config_patch.start()
        self.addCleanup(self.find_config_patch.stop)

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
        self.app = super().create_app()
        self.app.node_registry = self.registry
        self.app.desired_state_manager = self.manager

    def _write_yaml(self, data: dict[str, Any]) -> None:
        yaml = YAML()
        yaml.indent(mapping=2, sequence=4, offset=2)
        with open(self.config_path, "w", encoding="utf-8") as handle:
            yaml.dump(data, handle)

    def _read_yaml(self) -> dict[str, Any]:
        with open(self.config_path, encoding="utf-8") as handle:
            return YAML().load(handle)

    def _read_raw(self) -> str:
        return self.config_path.read_text(encoding="utf-8")

    def test_get_sites_full_fields_and_auth(self) -> None:
        with AuthTestClient(self.app) as client:
            response = client.get("/sites")
            self.assertEqual(response.status_code, 200)
            etag = response.headers["etag"]
            self.assertEqual(response.headers["x-config-version"], "1")
            body = response.json()
            self.assertEqual(body["config_version"], 1)
            self.assertEqual(body["etag"], etag)
            self.assertTrue(etag.startswith('"cfg-1-'))
            site_a = next(item for item in body["sites"] if item["site_id"] == "site-a")
            self.assertTrue(site_a["configured"])
            self.assertEqual(
                site_a["capacity_alert_thresholds"],
                {
                    "event_rate": 10.0,
                    "capacity_ratio": 0.8,
                    "embedding_latency_ms": 200.0,
                    "retention_warning_days": 7,
                },
            )
            self.assertEqual(site_a["capacity_budget"]["max_cameras"], 8)
            self.assertEqual(site_a["retention_policy"]["template"], "30d")
            self.assertTrue(site_a["semantic_search"]["enabled"])

            single = client.get("/sites/site-a")
            self.assertEqual(single.status_code, 200)
            self.assertEqual(single.headers["etag"], etag)
            self.assertEqual(single.headers["x-config-version"], "1")
            single_body = single.json()
            self.assertEqual(
                single_body["capacity_alert_thresholds"]["capacity_ratio"], 0.8
            )
            self.assertEqual(single_body["config_version"], 1)
            self.assertEqual(single_body["etag"], etag)
            self.assertEqual(client.get("/sites/missing").status_code, 404)

            viewer = client.get(
                "/sites",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            unauth = client.get(
                "/sites",
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)

    def test_edge_node_config_read_endpoints_and_auth(self) -> None:
        with AuthTestClient(self.app) as client:
            listed = client.get("/edge-nodes")
            self.assertEqual(listed.status_code, 200)
            etag = listed.headers["etag"]
            body = listed.json()
            self.assertEqual(body["count"], 2)
            self.assertEqual(body["total"], 2)
            self.assertEqual(body["etag"], etag)
            self.assertEqual(body["config_version"], 1)
            self.assertEqual(
                [item["node_id"] for item in body["edge_nodes"]],
                ["edge-a", "edge-b"],
            )
            edge_a = body["edge_nodes"][0]
            self.assertEqual(edge_a["site"], "site-a")
            self.assertEqual(edge_a["capabilities"], ["gpu"])
            self.assertEqual(edge_a["capacity_budget"]["max_cameras"], 4)
            self.assertTrue(edge_a["configured"])

            single = client.get("/edge-nodes/edge-a")
            self.assertEqual(single.status_code, 200)
            self.assertEqual(single.headers["etag"], etag)
            self.assertEqual(single.json()["node_id"], "edge-a")
            self.assertEqual(single.json()["config_version"], 1)

            missing = client.get("/edge-nodes/missing")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["error"]["code"], "not_found")

            viewer = client.get(
                "/edge-nodes",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            unauth = client.get(
                "/edge-nodes",
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)

    def test_put_site_create_update_validation_and_auth(self) -> None:
        payload = {
            "name": "Site C",
            "semantic_search": {"enabled": True},
            "retention_policy": {
                "template": "custom",
                "retention_days": 14,
                "asset_overrides": {"recordings": 7},
            },
            "capacity_budget": {"max_cameras": 3, "reserved_ratio": 0.2},
            "capacity_alert_thresholds": {
                "event_rate": 2.5,
                "capacity_ratio": 0.9,
                "embedding_latency_ms": 100.0,
                "retention_warning_days": 3,
            },
        }
        with AuthTestClient(self.app) as client:
            saved = client.put("/sites/site-c", json=payload)
            self.assertEqual(saved.status_code, 200)
            saved_body = saved.json()
            self.assertTrue(saved_body["success"])
            self.assertEqual(saved_body["site_id"], "site-c")
            self.assertEqual(saved_body["config_version"], 2)
            self.assertFalse(saved_body["restart_required"])
            self.assertEqual(saved.headers["x-config-version"], "2")
            self.assertEqual(saved.headers["etag"], saved_body["etag"])
            self.assertEqual(saved_body["name"], "Site C")
            self.assertEqual(
                saved_body["capacity_alert_thresholds"]["capacity_ratio"], 0.9
            )
            self.assertEqual(saved_body["retention_policy"]["retention_days"], 14)

            stored = self._read_yaml()
            self.assertEqual(stored["sites"]["site-c"]["name"], "Site C")
            self.assertEqual(
                stored["sites"]["site-c"]["retention_policy"]["template"],
                "custom",
            )
            self.assertEqual(
                stored["sites"]["site-c"]["capacity_alert_thresholds"][
                    "retention_warning_days"
                ],
                3,
            )
            self.assertEqual(client.get("/sites/site-c").status_code, 200)

            raw_before_invalid = self._read_raw()
            invalid = client.put(
                "/sites/site-c",
                json={"retention_policy": {"template": "custom"}},
            )
            self.assertEqual(invalid.status_code, 400)
            invalid_body = invalid.json()
            self.assertFalse(invalid_body["success"])
            self.assertEqual(invalid_body["error"]["code"], "validation_error")
            self.assertEqual(
                invalid_body["error"]["field_path"],
                "retention_policy.retention_days",
            )
            self.assertIn(
                "retention_policy.retention_days",
                [item["path"] for item in invalid_body["error"]["field_errors"]],
            )
            self.assertEqual(self._read_raw(), raw_before_invalid)
            self.assertEqual(client.get("/sites").json()["config_version"], 2)

            empty = client.put("/sites/site-c", json={})
            self.assertEqual(empty.status_code, 400)
            self.assertEqual(empty.json()["error"]["code"], "empty_update")
            self.assertEqual(self._read_raw(), raw_before_invalid)

            unknown = client.put("/sites/site-c", json={"bogus": True})
            self.assertEqual(unknown.status_code, 400)
            self.assertEqual(unknown.json()["error"]["field_path"], "bogus")

            bad_threshold = client.put(
                "/sites/site-c",
                json={"capacity_alert_thresholds": {"capacity_ratio": 1.5}},
            )
            self.assertEqual(bad_threshold.status_code, 400)
            self.assertEqual(
                bad_threshold.json()["error"]["field_path"],
                "capacity_alert_thresholds.capacity_ratio",
            )

            secret_value = "clear-text-secret-value"
            redacted = client.put(
                "/sites/site-c",
                json={
                    "capacity_alert_thresholds": {
                        "capacity_ratio": secret_value,
                    }
                },
            )
            self.assertEqual(redacted.status_code, 400)
            self.assertNotIn(secret_value, redacted.text)
            self.assertEqual(self._read_raw(), raw_before_invalid)

            viewer = client.put(
                "/sites/site-c",
                json={"name": "Viewer"},
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            self.assertEqual(self._read_raw(), raw_before_invalid)
            unauth = client.put(
                "/sites/site-c",
                json={"name": "Anon"},
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)
            self.assertEqual(self._read_raw(), raw_before_invalid)

            replaced = client.put("/sites/site-c", json={"name": "Site C2"})
            self.assertEqual(replaced.status_code, 200)
            replaced_body = replaced.json()
            self.assertEqual(replaced_body["name"], "Site C2")
            self.assertIsNone(replaced_body["retention_policy"])
            self.assertIsNone(replaced_body["capacity_budget"])
            self.assertIsNone(replaced_body["capacity_alert_thresholds"])
            stored = self._read_yaml()
            self.assertNotIn("retention_policy", stored["sites"]["site-c"])
            self.assertNotIn("capacity_budget", stored["sites"]["site-c"])

    def test_put_site_if_match_conflict_and_version_headers(self) -> None:
        with AuthTestClient(self.app) as client:
            first = client.put(
                "/sites/site-a",
                json={"name": "Site A Updated"},
                headers={"If-Match": '"cfg-1-anything"'},
            )
            self.assertEqual(first.status_code, 409)
            self.assertEqual(first.json()["error"]["code"], "version_conflict")
            self.assertEqual(first.json()["error"]["current_version"], 1)
            self.assertEqual(self._read_yaml()["sites"]["site-a"]["name"], "Site A")

            loaded = client.get("/sites/site-a")
            etag = loaded.headers["etag"]
            saved = client.put(
                "/sites/site-a",
                json={"name": "Site A Updated", "capacity_budget": {"max_cameras": 6}},
                headers={"If-Match": etag},
            )
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["config_version"], 2)
            raw_after_save = self._read_raw()

            stale = client.put(
                "/sites/site-a",
                json={"name": "Stale Update"},
                headers={"If-Match": etag},
            )
            self.assertEqual(stale.status_code, 409)
            stale_body = stale.json()
            self.assertEqual(stale_body["error"]["code"], "version_conflict")
            self.assertEqual(stale_body["error"]["current_version"], 2)
            self.assertEqual(stale_body["error"]["current_etag"], saved.json()["etag"])
            self.assertEqual(self._read_raw(), raw_after_save)

            numeric = client.put(
                "/sites/site-a",
                json={"name": "Site A Numeric Version"},
                headers={"If-Match": "2"},
            )
            self.assertEqual(numeric.status_code, 200)
            self.assertEqual(numeric.json()["config_version"], 3)

    def test_put_edge_node_config_and_reference_validation(self) -> None:
        with AuthTestClient(self.app) as client:
            saved = client.put(
                "/edge-nodes/edge-c",
                json={
                    "site": "site-a",
                    "capabilities": ["gpu", "npu"],
                    "capacity_budget": {"max_cameras": 6, "reserved_ratio": 0.1},
                },
            )
            self.assertEqual(saved.status_code, 200)
            saved_body = saved.json()
            self.assertTrue(saved_body["success"])
            self.assertEqual(saved_body["node_id"], "edge-c")
            self.assertEqual(saved_body["site"], "site-a")
            self.assertEqual(saved_body["capabilities"], ["gpu", "npu"])
            self.assertEqual(saved_body["capacity_budget"]["max_cameras"], 6)
            self.assertEqual(saved_body["config_version"], 2)
            self.assertFalse(saved_body["restart_required"])
            stored = self._read_yaml()
            self.assertEqual(stored["edge_nodes"]["edge-c"]["site"], "site-a")
            self.assertEqual(
                client.get("/edge-nodes/edge-c").json()["capabilities"],
                ["gpu", "npu"],
            )

            raw_before_invalid = self._read_raw()
            missing_site = client.put(
                "/edge-nodes/edge-c",
                json={"site": "missing-site", "capabilities": ["gpu"]},
            )
            self.assertEqual(missing_site.status_code, 400)
            self.assertEqual(missing_site.json()["error"]["field_path"], "site")
            self.assertEqual(self._read_raw(), raw_before_invalid)

            bad_capabilities = client.put(
                "/edge-nodes/edge-c",
                json={"site": "site-a", "capabilities": "gpu"},
            )
            self.assertEqual(bad_capabilities.status_code, 400)
            self.assertEqual(
                bad_capabilities.json()["error"]["field_path"], "capabilities"
            )
            self.assertEqual(self._read_raw(), raw_before_invalid)

            detached = client.put(
                "/edge-nodes/edge-c",
                json={"site": None, "capabilities": []},
            )
            self.assertEqual(detached.status_code, 200)
            self.assertIsNone(detached.json()["site"])
            self.assertEqual(detached.json()["capabilities"], [])
            self.assertIsNone(self._read_yaml()["edge_nodes"]["edge-c"].get("site"))

            viewer = client.put(
                "/edge-nodes/edge-c",
                json={"site": "site-a"},
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)

    def test_edge_node_update_and_delete_blocked_by_placement_reference(self) -> None:
        data = self._read_yaml()
        data["cameras"]["front_door"]["placement"] = {"preferred_node_id": "edge-a"}
        self._write_yaml(data)
        from myVision.config import FrigateConfig

        updated_config = FrigateConfig(**data)
        self.app.frigate_config = updated_config
        self.app.config_state = ConfigState(updated_config, clock=lambda: self.now[0])
        with AuthTestClient(self.app) as client:
            raw_before = self._read_raw()
            blocked_update = client.put(
                "/edge-nodes/edge-a",
                json={"site": "site-a", "capabilities": ["npu"]},
            )
            self.assertEqual(blocked_update.status_code, 409)
            update_body = blocked_update.json()
            self.assertEqual(update_body["error"]["code"], "reference_conflict")
            self.assertEqual(update_body["error"]["field_path"], "placement")
            self.assertEqual(
                update_body["error"]["references"]["cameras"], ["front_door"]
            )
            self.assertEqual(self._read_raw(), raw_before)

            blocked_delete = client.delete("/edge-nodes/edge-a")
            self.assertEqual(blocked_delete.status_code, 409)
            delete_body = blocked_delete.json()
            self.assertEqual(delete_body["error"]["code"], "reference_conflict")
            self.assertEqual(
                delete_body["error"]["references"]["cameras"], ["front_door"]
            )
            self.assertEqual(self._read_raw(), raw_before)

    def test_delete_site_references_and_success(self) -> None:
        with AuthTestClient(self.app) as client:
            raw_before = self._read_raw()
            blocked = client.delete("/sites/site-a")
            self.assertEqual(blocked.status_code, 409)
            blocked_body = blocked.json()
            self.assertEqual(blocked_body["error"]["code"], "reference_conflict")
            self.assertEqual(blocked_body["error"]["field_path"], "site")
            self.assertEqual(
                blocked_body["error"]["references"]["cameras"], ["front_door"]
            )
            self.assertEqual(
                blocked_body["error"]["references"]["edge_nodes"], ["edge-a"]
            )
            self.assertIn("still referenced", blocked_body["message"])
            self.assertEqual(self._read_raw(), raw_before)

            self.assertEqual(client.delete("/sites/missing").status_code, 404)
            created = client.put(
                "/sites/site-temp",
                json={"name": "Temporary Site"},
            )
            self.assertEqual(created.status_code, 200)
            deleted = client.delete("/sites/site-temp")
            self.assertEqual(deleted.status_code, 200)
            deleted_body = deleted.json()
            self.assertTrue(deleted_body["success"])
            self.assertTrue(deleted_body["deleted"])
            self.assertEqual(deleted_body["config_version"], 3)
            self.assertEqual(deleted.headers["x-config-version"], "3")
            self.assertNotIn("site-temp", self._read_yaml()["sites"])
            self.assertEqual(client.get("/sites/site-temp").status_code, 404)

            viewer = client.delete(
                "/sites/site-b",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)

    def test_delete_edge_node_preserves_runtime_registry(self) -> None:
        self.registry.register_node(
            "edge-a",
            site_id="site-a",
            version="1.0.0",
            capabilities=["gpu"],
            now=self.now[0],
        )
        with AuthTestClient(self.app) as client:
            desire_before = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(desire_before.status_code, 200)
            deleted = client.delete("/edge-nodes/edge-a")
            self.assertEqual(deleted.status_code, 200)
            self.assertTrue(deleted.json()["deleted"])
            self.assertEqual(deleted.json()["config_version"], 2)
            self.assertNotIn("edge-a", self._read_yaml().get("edge_nodes", {}))
            self.assertEqual(client.get("/edge-nodes/edge-a").status_code, 404)
            self.assertEqual(client.get("/nodes/edge-a").status_code, 200)
            self.assertIsNotNone(self.registry.get("edge-a"))
            self.assertEqual(client.get("/nodes/edge-a/desired-state").status_code, 404)
            self.assertEqual(client.delete("/edge-nodes/missing").status_code, 404)

            viewer = client.delete(
                "/edge-nodes/edge-b",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)

    def test_delete_runtime_node_preserves_config_and_desired_state(self) -> None:
        self.registry.register_node(
            "edge-a",
            site_id="site-a",
            version="1.0.0",
            capabilities=["gpu"],
            now=self.now[0],
        )
        raw_before = self._read_raw()
        with AuthTestClient(self.app) as client:
            desired_before = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(desired_before.status_code, 200)
            deleted = client.delete("/nodes/edge-a")
            self.assertEqual(deleted.status_code, 200)
            self.assertEqual(
                deleted.json(),
                {"success": True, "node_id": "edge-a", "deleted": True},
            )
            self.assertEqual(client.get("/nodes/edge-a").status_code, 404)
            self.assertEqual(self._read_raw(), raw_before)
            self.assertEqual(client.get("/edge-nodes").json()["config_version"], 1)
            self.assertEqual(client.get("/sites/site-a").status_code, 200)
            self.assertEqual(client.get("/edge-nodes/edge-a").status_code, 200)
            desired_after = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(desired_after.status_code, 200)
            self.assertEqual(
                desired_after.json()["desired_version"],
                desired_before.json()["desired_version"],
            )

    def test_config_write_updates_desired_state_version(self) -> None:
        self.registry.register_node(
            "edge-a",
            site_id="site-a",
            version="1.0.0",
            capabilities=["gpu"],
            now=self.now[0],
        )
        with AuthTestClient(self.app) as client:
            before = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(before.status_code, 200)
            before_body = before.json()
            self.assertEqual(before_body["desired_version"], 1)
            self.assertEqual(before_body["config_version"], 1)

            saved = client.put(
                "/edge-nodes/edge-a",
                json={
                    "site": "site-a",
                    "capabilities": ["gpu", "npu"],
                    "capacity_budget": {"max_cameras": 6},
                },
            )
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["config_version"], 2)
            self.assertEqual(self.app.config_state.version, 2)

            after = client.get("/nodes/edge-a/desired-state")
            self.assertEqual(after.status_code, 200)
            after_body = after.json()
            self.assertGreater(
                after_body["desired_version"], before_body["desired_version"]
            )
            self.assertEqual(after_body["config_version"], 2)
            self.assertNotEqual(after_body["etag"], before_body["etag"])
            status = client.get("/nodes/edge-a/desired-state/status")
            self.assertEqual(status.status_code, 200)
            self.assertEqual(
                status.json()["desired_version"], after_body["desired_version"]
            )

    def test_write_rollback_when_runtime_refresh_fails(self) -> None:
        with AuthTestClient(self.app) as client:
            raw_before = self._read_raw()
            with patch(
                "myVision.api.scale_config_write.swap_runtime_config",
                side_effect=RuntimeError("runtime refresh failed"),
            ):
                response = client.put(
                    "/sites/site-a",
                    json={"name": "Should Roll Back"},
                )
            self.assertEqual(response.status_code, 500)
            body = response.json()
            self.assertEqual(body["error"]["code"], "runtime_refresh_failed")
            self.assertEqual(self._read_raw(), raw_before)
            self.assertEqual(
                self.app.frigate_config.sites["site-a"].name,
                "Site A",
            )
            self.assertEqual(client.get("/sites/site-a").json()["name"], "Site A")

    def test_write_lock_timeout_returns_503(self) -> None:
        with AuthTestClient(self.app) as client:
            raw_before = self._read_raw()
            with patch(
                "myVision.api.scale_config_write.FileLock",
                side_effect=Timeout("locked"),
            ):
                response = client.put(
                    "/sites/site-a",
                    json={"name": "Locked Update"},
                )
            self.assertEqual(response.status_code, 503)
            body = response.json()
            self.assertEqual(body["error"]["code"], "config_locked")
            self.assertFalse(body["success"])
            self.assertEqual(self._read_raw(), raw_before)

    def test_invalid_identifiers_and_no_body(self) -> None:
        with AuthTestClient(self.app) as client:
            raw_before = self._read_raw()
            self.assertEqual(
                client.put("/sites/%20bad%20", json={"name": "Bad"}).status_code,
                400,
            )
            self.assertEqual(
                client.put(
                    "/edge-nodes/%20bad%20", json={"capabilities": []}
                ).status_code,
                400,
            )
            no_body = client.put("/sites/site-a")
            self.assertEqual(no_body.status_code, 400)
            self.assertEqual(no_body.json()["error"]["code"], "empty_update")
            self.assertEqual(self._read_raw(), raw_before)

    def test_config_file_without_scale_sections_is_compatible(self) -> None:
        minimal = copy.deepcopy(self.minimal_config)
        minimal.pop("sites")
        minimal.pop("edge_nodes")
        minimal["cameras"] = {
            "front_door": {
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
        }
        # Ensure a fresh app state matches the config file being edited below.
        self._write_yaml(minimal)
        with AuthTestClient(self.app) as client:
            saved = client.put("/sites/site-new", json={"name": "New Site"})
            self.assertEqual(saved.status_code, 200)
            self.assertIn("site-new", self._read_yaml()["sites"])
            created_node = client.put(
                "/edge-nodes/node-new",
                json={"site": "site-new", "capabilities": ["gpu"]},
            )
            self.assertEqual(created_node.status_code, 200)
            self.assertEqual(
                self._read_yaml()["edge_nodes"]["node-new"]["site"], "site-new"
            )

    def test_update_camera_site_success_errors_and_auth(self) -> None:
        with AuthTestClient(self.app) as client:
            saved = client.put("/cameras/front_door/site", json={"site": "site-b"})
            self.assertEqual(saved.status_code, 200)
            body = saved.json()
            self.assertTrue(body["success"])
            self.assertEqual(body["camera_id"], "front_door")
            self.assertEqual(body["site"], "site-b")
            self.assertEqual(body["config_version"], 2)
            self.assertEqual(saved.headers["etag"], body["etag"])
            self.assertEqual(
                self._read_yaml()["cameras"]["front_door"]["site"], "site-b"
            )

            same = client.put("/cameras/front_door/site", json={"site": "site-b"})
            self.assertEqual(same.status_code, 200)
            self.assertEqual(same.json()["site"], "site-b")

            cleared = client.put("/cameras/back_yard/site", json={"site": None})
            self.assertEqual(cleared.status_code, 200)
            self.assertIsNone(cleared.json()["site"])
            self.assertNotIn("site", self._read_yaml()["cameras"]["back_yard"])

            unknown_site = client.put(
                "/cameras/front_door/site", json={"site": "missing-site"}
            )
            self.assertEqual(unknown_site.status_code, 400)
            self.assertEqual(unknown_site.json()["error"]["code"], "validation_error")
            self.assertEqual(
                unknown_site.json()["error"]["field_path"],
                "cameras.front_door.site",
            )

            missing_camera = client.put(
                "/cameras/missing/site", json={"site": "site-a"}
            )
            self.assertEqual(missing_camera.status_code, 404)
            self.assertEqual(missing_camera.json()["error"]["code"], "not_found")

            for payload in ({}, {"site": " "}, {"site": 123}, []):
                invalid = client.put("/cameras/front_door/site", json=payload)
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(invalid.json()["error"]["code"], "validation_error")

            viewer = client.put(
                "/cameras/front_door/site",
                json={"site": "site-a"},
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            unauth = client.put(
                "/cameras/front_door/site",
                json={"site": "site-a"},
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)

    def test_update_camera_site_rejects_active_lease_and_invalid_placement(
        self,
    ) -> None:
        lease_manager = CameraLeaseManager(":memory:")
        self.addCleanup(lease_manager.close)
        self.app.lease_manager = lease_manager
        lease_manager.acquire_lease("front_door", "site-a", "edge-a")
        with AuthTestClient(self.app) as client:
            blocked = client.put("/cameras/front_door/site", json={"site": "site-b"})
            self.assertEqual(blocked.status_code, 409)
            error = blocked.json()["error"]
            self.assertEqual(error["code"], "placement_conflict")
            self.assertEqual(error["camera_id"], "front_door")
            self.assertEqual(error["node_id"], "edge-a")
            self.assertEqual(error["epoch"], 1)

        data = self._read_yaml()
        data["cameras"]["front_door"]["placement"] = {"required_node_id": "edge-a"}
        self._write_yaml(data)
        from myVision.config import FrigateConfig

        updated_config = FrigateConfig(**data)
        self.app.frigate_config = updated_config
        self.app.config_state = ConfigState(updated_config, clock=lambda: self.now[0])
        replacement_lease_manager = CameraLeaseManager(":memory:")
        self.addCleanup(replacement_lease_manager.close)
        self.app.lease_manager = replacement_lease_manager
        with AuthTestClient(self.app) as client:
            cross_site = client.put("/cameras/front_door/site", json={"site": "site-b"})
            self.assertEqual(cross_site.status_code, 400)
            self.assertEqual(cross_site.json()["error"]["code"], "validation_error")
            self.assertIn(
                "placement.required_node_id",
                cross_site.json()["error"]["field_path"],
            )
            cleared = client.put("/cameras/front_door/site", json={"site": None})
            self.assertEqual(cleared.status_code, 400)
            self.assertEqual(
                cleared.json()["error"]["field_path"], "cameras.front_door.site"
            )

    def test_camera_site_update_refreshes_placement_coordinator(self) -> None:
        lease_manager = CameraLeaseManager(":memory:")
        self.addCleanup(lease_manager.close)
        self.app.lease_manager = lease_manager
        self.registry.register_node(
            "edge-a",
            site_id="site-a",
            version="1.0.0",
            capabilities=["gpu"],
            now=self.now[0],
        )
        with AuthTestClient(self.app) as client:
            cleared = client.put("/cameras/front_door/site", json={"site": None})
            self.assertEqual(cleared.status_code, 200)
            listed = client.get("/placements")
            self.assertEqual(listed.status_code, 200)
            blocked = client.post("/placements", json={"camera_id": "front_door"})
            self.assertEqual(blocked.status_code, 400)
            self.assertEqual(blocked.json()["error"]["code"], "validation_error")

            saved = client.put("/cameras/front_door/site", json={"site": "site-a"})
            self.assertEqual(saved.status_code, 200)
            assigned = client.post("/placements", json={"camera_id": "front_door"})
            self.assertEqual(assigned.status_code, 200)
            placement = assigned.json()["placement"]
            self.assertEqual(placement["state"], "active")
            self.assertEqual(placement["site_id"], "site-a")
            self.assertEqual(placement["node_id"], "edge-a")

    def _load_yaml_into_app(self, data: dict[str, Any]) -> None:
        from myVision.config import FrigateConfig

        self._write_yaml(data)
        updated_config = FrigateConfig(**data)
        self.app.frigate_config = updated_config
        self.app.config_state = ConfigState(updated_config, clock=lambda: self.now[0])

    def test_put_edge_node_deployment_settings_round_trip(self) -> None:
        payload = {
            "site": "site-a",
            "capabilities": ["gpu"],
            "capacity_budget": {"max_cameras": 4},
            "deployment": {
                "host": "edge-c.local",
                "ssh_port": 2222,
                "username": "deploy",
                "identity_file": "/root/.ssh/id_ed25519",
                "password": "edge-secret",
                "remote_dir": "/opt/frigate-edge/edge-c",
                "image": "ghcr.io/example/frigate:edge",
                "control_plane_url": "wss://cp.example.com/edge/connect",
                "media_port": 5010,
                "public_base_url": "https://edge-c.example.com/media",
            },
        }
        with AuthTestClient(self.app) as client:
            saved = client.put("/edge-nodes/edge-c", json=payload)
            self.assertEqual(saved.status_code, 200)
            body = saved.json()
            self.assertEqual(body["deployment"]["host"], "edge-c.local")
            self.assertEqual(body["deployment"]["ssh_port"], 2222)
            self.assertEqual(body["deployment"]["username"], "deploy")
            self.assertEqual(body["deployment"]["password"], "edge-secret")
            self.assertEqual(body["deployment"]["media_port"], 5010)
            self.assertEqual(
                body["deployment"]["public_base_url"],
                "https://edge-c.example.com/media",
            )
            stored = self._read_yaml()
            self.assertEqual(
                stored["edge_nodes"]["edge-c"]["deployment"]["ssh_port"], 2222
            )
            self.assertEqual(
                stored["edge_nodes"]["edge-c"]["deployment"]["identity_file"],
                "/root/.ssh/id_ed25519",
            )
            self.assertEqual(
                stored["edge_nodes"]["edge-c"]["deployment"]["password"],
                "edge-secret",
            )
            fetched = client.get("/edge-nodes/edge-c")
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(
                fetched.json()["deployment"]["control_plane_url"],
                "wss://cp.example.com/edge/connect",
            )

            raw_before = self._read_raw()
            invalid = client.put(
                "/edge-nodes/edge-c",
                json={
                    "site": "site-a",
                    "capabilities": ["gpu"],
                    "deployment": {"host": "bad host"},
                },
            )
            self.assertEqual(invalid.status_code, 400)
            self.assertEqual(invalid.json()["error"]["code"], "validation_error")
            self.assertEqual(invalid.json()["error"]["field_path"], "deployment.host")
            self.assertEqual(self._read_raw(), raw_before)

            cleared = client.put(
                "/edge-nodes/edge-c",
                json={
                    "site": "site-a",
                    "capabilities": ["gpu"],
                    "deployment": None,
                },
            )
            self.assertEqual(cleared.status_code, 200)
            self.assertIsNone(cleared.json()["deployment"])
            self.assertNotIn("deployment", self._read_yaml()["edge_nodes"]["edge-c"])

    def test_deployment_mode_get_put_override_and_auth(self) -> None:
        data = self._read_yaml()
        data["deployment"] = {
            "mode": "all-in-one",
            "media_access": {
                "mode": "direct-signed",
                "signing_key": "keep-this-secret",
                "grant_ttl_seconds": 120,
            },
        }
        self._load_yaml_into_app(data)

        with AuthTestClient(self.app) as client:
            loaded = client.get("/deployment/mode")
            self.assertEqual(loaded.status_code, 200)
            etag = loaded.headers["etag"]
            body = loaded.json()
            self.assertTrue(body["success"])
            self.assertEqual(body["configured_mode"], "all-in-one")
            self.assertEqual(body["running_mode"], "all-in-one")
            self.assertEqual(body["effective_mode"], "all-in-one")
            self.assertIsNone(body["override_source"])
            self.assertIsNone(body["override_mode"])
            self.assertEqual(body["available_modes"], ["all-in-one", "control-plane"])
            self.assertFalse(body["edge_channel_enabled"])
            self.assertFalse(body["restart_required"])
            self.assertEqual(body["config_version"], 1)
            self.assertEqual(body["etag"], etag)
            self.assertEqual(loaded.headers["x-config-version"], "1")

            raw_before = self._read_raw()
            for invalid_payload in (
                {},
                [],
                {"mode": "edge-agent"},
                {"mode": "control-plane", "unexpected": True},
            ):
                invalid = client.put("/deployment/mode", json=invalid_payload)
                self.assertEqual(invalid.status_code, 400)
                self.assertEqual(invalid.json()["error"]["code"], "validation_error")
                self.assertEqual(self._read_raw(), raw_before)

            stale = client.put(
                "/deployment/mode",
                json={"mode": "control-plane"},
                headers={"If-Match": '"cfg-stale"'},
            )
            self.assertEqual(stale.status_code, 409)
            self.assertEqual(stale.json()["error"]["code"], "version_conflict")
            self.assertEqual(self._read_raw(), raw_before)

            viewer = client.get(
                "/deployment/mode",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            viewer_put = client.put(
                "/deployment/mode",
                json={"mode": "control-plane"},
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer_put.status_code, 403)
            unauth = client.get(
                "/deployment/mode",
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)
            self.assertEqual(self._read_raw(), raw_before)

            saved = client.put(
                "/deployment/mode",
                json={"mode": "control-plane"},
                headers={"If-Match": etag},
            )
            self.assertEqual(saved.status_code, 200)
            saved_body = saved.json()
            self.assertTrue(saved_body["success"])
            self.assertEqual(saved_body["mode"], "control-plane")
            self.assertEqual(saved_body["configured_mode"], "control-plane")
            self.assertEqual(saved_body["running_mode"], "all-in-one")
            self.assertEqual(saved_body["effective_mode"], "control-plane")
            self.assertTrue(saved_body["restart_required"])
            self.assertEqual(saved_body["config_version"], 2)
            self.assertEqual(saved.headers["etag"], saved_body["etag"])
            stored = self._read_yaml()
            self.assertEqual(stored["deployment"]["mode"], "control-plane")
            self.assertEqual(
                stored["deployment"]["media_access"]["signing_key"],
                "keep-this-secret",
            )
            self.assertEqual(
                stored["deployment"]["media_access"]["grant_ttl_seconds"],
                120,
            )
            self.assertEqual(
                self.app.frigate_config.deployment.mode.value,
                "control-plane",
            )

            refreshed = client.get("/deployment/mode")
            self.assertEqual(refreshed.status_code, 200)
            refreshed_body = refreshed.json()
            self.assertEqual(refreshed_body["configured_mode"], "control-plane")
            self.assertEqual(refreshed_body["running_mode"], "all-in-one")
            self.assertTrue(refreshed_body["restart_required"])

            self.app.state.running_deployment_mode = "control-plane"
            self.app.state.edge_channel_enabled = True
            self.app.state.deployment_mode_override = "all-in-one"
            self.app.state.deployment_mode_override_source = "cli"
            overridden = client.get("/deployment/mode").json()
            self.assertEqual(overridden["running_mode"], "control-plane")
            self.assertEqual(overridden["effective_mode"], "all-in-one")
            self.assertEqual(overridden["override_source"], "cli")
            self.assertEqual(overridden["override_mode"], "all-in-one")
            self.assertTrue(overridden["restart_required"])
            self.assertTrue(overridden["edge_channel_enabled"])

            self.app.state.deployment_mode_override = None
            self.app.state.deployment_mode_override_source = None
            active = client.get("/deployment/mode").json()
            self.assertEqual(active["effective_mode"], "control-plane")
            self.assertFalse(active["restart_required"])
            self.assertTrue(active["edge_channel_enabled"])

    def _wait_for_edge_deployment(
        self,
        client: AuthTestClient,
        node_id: str,
        expected_state: str,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            response = client.get(f"/edge-deployments/{node_id}")
            self.assertEqual(response.status_code, 200)
            deployment = response.json()["deployment"]
            if deployment["state"] == expected_state:
                return deployment
            if time.monotonic() >= deadline:
                self.fail(
                    f"Edge deployment {node_id} did not reach {expected_state}: "
                    f"{deployment}"
                )
            time.sleep(0.01)

    def test_edge_deployment_generates_signing_key_when_missing(self) -> None:
        data = self._read_yaml()
        data["deployment"] = {
            "mode": "control-plane",
            "media_access": {"mode": "direct-signed"},
        }
        data["edge_nodes"]["edge-a"]["deployment"] = {
            "host": "192.168.1.50",
            "username": "deploy",
            "password": "edge-secret",
        }
        self._load_yaml_into_app(data)
        self.app.state.running_deployment_mode = "control-plane"
        self.app.state.edge_channel_enabled = True

        with AuthTestClient(self.app) as client:
            with patch.object(
                EdgeDeploymentManager, "_run_remote_deployment"
            ) as run_remote:
                deployed = client.post("/edge-nodes/edge-a/deploy")
                self.assertEqual(deployed.status_code, 202)
                self.assertTrue(deployed.json()["success"])
                self.assertEqual(deployed.json()["deployment"]["state"], "deploying")
                deployed_status = self._wait_for_edge_deployment(
                    client, "edge-a", "deployed"
                )
                self.assertIsNotNone(deployed_status["deployed_at"])

            stored = self._read_yaml()
            signing_key = stored["deployment"]["media_access"]["signing_key"]
            self.assertIsInstance(signing_key, str)
            self.assertGreaterEqual(len(signing_key), 32)
            self.assertEqual(
                self.app.frigate_config.deployment.media_access.signing_key,
                signing_key,
            )
            artifacts = run_remote.call_args.args[-1]
            self.assertIn(signing_key, artifacts.config_yaml)
            self.assertNotIn(signing_key, deployed.text)

            with patch.object(
                EdgeDeploymentManager, "_run_remote_deployment"
            ) as second_run:
                again = client.post("/edge-nodes/edge-a/deploy")
                self.assertEqual(again.status_code, 202)
                self._wait_for_edge_deployment(client, "edge-a", "deployed")
            self.assertEqual(
                self._read_yaml()["deployment"]["media_access"]["signing_key"],
                signing_key,
            )
            second_artifacts = second_run.call_args.args[-1]
            self.assertIn(signing_key, second_artifacts.config_yaml)

    def test_edge_deployment_routes_status_and_auth(self) -> None:
        data = self._read_yaml()
        data["deployment"] = {
            "mode": "control-plane",
            "media_access": {
                "mode": "direct-signed",
                "signing_key": "edge-signing-secret",
            },
        }
        data["edge_nodes"]["edge-a"]["deployment"] = {
            "host": "192.168.1.50",
            "ssh_port": 2222,
            "username": "deploy",
            "identity_file": "/root/.ssh/id_ed25519",
            "password": "edge-secret",
            "remote_dir": "/opt/frigate-edge/edge-a",
            "media_port": 5002,
            "public_base_url": "http://edge-a.local:5002",
        }
        self._load_yaml_into_app(data)
        self.app.state.running_deployment_mode = "control-plane"
        self.app.state.edge_channel_enabled = True

        with AuthTestClient(self.app) as client:
            listed = client.get("/edge-deployments")
            self.assertEqual(listed.status_code, 200)
            listed_body = listed.json()
            self.assertEqual(listed_body["running_mode"], "control-plane")
            self.assertTrue(listed_body["edge_channel_enabled"])
            self.assertEqual(listed_body["count"], 2)
            statuses = {
                item["node_id"]: item for item in listed_body["edge_deployments"]
            }
            self.assertEqual(statuses["edge-a"]["state"], "not_deployed")
            self.assertEqual(statuses["edge-a"]["host"], "192.168.1.50")
            self.assertEqual(
                statuses["edge-a"]["remote_dir"], "/opt/frigate-edge/edge-a"
            )
            self.assertEqual(statuses["edge-b"]["state"], "not_deployed")

            single = client.get("/edge-deployments/edge-a")
            self.assertEqual(single.status_code, 200)
            self.assertTrue(single.json()["success"])
            self.assertEqual(single.json()["deployment"]["state"], "not_deployed")
            self.assertEqual(client.get("/edge-deployments/missing").status_code, 404)
            self.assertEqual(client.post("/edge-nodes/missing/deploy").status_code, 404)
            unconfigured = client.post("/edge-nodes/edge-b/deploy")
            self.assertEqual(unconfigured.status_code, 400)
            self.assertEqual(
                unconfigured.json()["error"]["code"],
                "deployment_not_configured",
            )
            self.assertEqual(unconfigured.json()["error"]["field_path"], "deployment")

            viewer = client.get(
                "/edge-deployments",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 403)
            viewer_deploy = client.post(
                "/edge-nodes/edge-a/deploy",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
            self.assertEqual(viewer_deploy.status_code, 403)
            unauth = client.get(
                "/edge-deployments",
                headers={"remote-user": "", "remote-role": ""},
            )
            self.assertEqual(unauth.status_code, 401)

            with patch.object(
                EdgeDeploymentManager, "_run_remote_deployment"
            ) as run_remote:
                deployed = client.post("/edge-nodes/edge-a/deploy")
                self.assertEqual(deployed.status_code, 202)
                deployed_body = deployed.json()
                self.assertTrue(deployed_body["success"])
                deployment = deployed_body["deployment"]
                self.assertEqual(deployment["state"], "deploying")
                self.assertEqual(deployment["node_id"], "edge-a")
                self.assertEqual(deployment["host"], "192.168.1.50")
                self.assertEqual(deployment["remote_dir"], "/opt/frigate-edge/edge-a")
                self.assertEqual(
                    deployment["public_base_url"], "http://edge-a.local:5002"
                )
                self.assertEqual(
                    deployment["control_plane_url"],
                    "ws://testserver/edge/connect",
                )
                self.assertIsNotNone(deployment["started_at"])
                deployed_status = self._wait_for_edge_deployment(
                    client, "edge-a", "deployed"
                )
                self.assertIsNotNone(deployed_status["deployed_at"])
            run_remote.assert_called_once()
            artifacts = run_remote.call_args.args[-1]
            self.assertEqual(artifacts.node_id, "edge-a")
            self.assertEqual(artifacts.ssh_port, 2222)
            self.assertEqual(artifacts.username, "deploy")
            self.assertEqual(artifacts.password, "edge-secret")
            self.assertNotIn("password", deployment)
            self.assertIn("mode: edge-agent", artifacts.config_yaml)
            self.assertNotIn("edge-secret", artifacts.config_yaml)
            self.assertNotIn("edge-secret", artifacts.compose_yaml)
            self.assertIn("ghcr.io/daniel7703/myvision:stable", artifacts.compose_yaml)
            self.assertIn("FRIGATE_NODE_ID: edge-a", artifacts.compose_yaml)
            self.assertIn("5002:5002", artifacts.compose_yaml)
            self.assertIn("/healthz", artifacts.compose_yaml)
            self.assertIn("http://127.0.0.1:5002/healthz", artifacts.compose_yaml)

            after_deploy = client.get("/edge-deployments/edge-a").json()
            self.assertEqual(after_deploy["deployment"]["state"], "deployed")

            with patch.object(
                EdgeDeploymentManager,
                "_run_remote_deployment",
                side_effect=EdgeDeploymentError(
                    502, "remote_command_failed", "ssh command failed"
                ),
            ):
                failed = client.post("/edge-nodes/edge-a/deploy")
                self.assertEqual(failed.status_code, 202)
                self.assertTrue(failed.json()["success"])
                failed_status = self._wait_for_edge_deployment(
                    client, "edge-a", "failed"
                )
            self.assertEqual(failed_status["error"], "ssh command failed")

            self.app.state.running_deployment_mode = "all-in-one"
            not_control_plane = client.post("/edge-nodes/edge-a/deploy")
            self.assertEqual(not_control_plane.status_code, 409)
            self.assertEqual(
                not_control_plane.json()["error"]["code"],
                "control_plane_required",
            )
            self.app.state.running_deployment_mode = "control-plane"
            self.app.state.edge_channel_enabled = False
            missing_channel = client.post("/edge-nodes/edge-a/deploy")
            self.assertEqual(missing_channel.status_code, 409)
            self.assertEqual(
                missing_channel.json()["error"]["code"],
                "control_plane_required",
            )

    def test_edge_deployment_runs_in_background_and_rejects_concurrent(self) -> None:
        data = self._read_yaml()
        data["deployment"] = {
            "mode": "control-plane",
            "media_access": {
                "mode": "direct-signed",
                "signing_key": "edge-signing-secret",
            },
        }
        data["edge_nodes"]["edge-a"]["deployment"] = {
            "host": "192.168.1.50",
            "username": "deploy",
            "password": "edge-secret",
        }
        self._load_yaml_into_app(data)
        self.app.state.running_deployment_mode = "control-plane"
        self.app.state.edge_channel_enabled = True
        started = threading.Event()
        release = threading.Event()

        def slow_remote(artifacts: Any) -> None:
            started.set()
            self.assertTrue(release.wait(5.0))

        with AuthTestClient(self.app) as client:
            with patch.object(
                EdgeDeploymentManager,
                "_run_remote_deployment",
                side_effect=slow_remote,
            ):
                try:
                    response = client.post("/edge-nodes/edge-a/deploy")
                    self.assertEqual(response.status_code, 202)
                    self.assertTrue(started.wait(1.0))
                    running = client.get("/edge-deployments/edge-a")
                    self.assertEqual(running.status_code, 200)
                    self.assertEqual(running.json()["deployment"]["state"], "deploying")

                    concurrent = client.post("/edge-nodes/edge-a/deploy")
                    self.assertEqual(concurrent.status_code, 409)
                    self.assertEqual(
                        concurrent.json()["error"]["code"],
                        "deployment_in_progress",
                    )
                    release.set()
                    final = self._wait_for_edge_deployment(client, "edge-a", "deployed")
                    self.assertEqual(final["state"], "deployed")
                finally:
                    release.set()


if __name__ == "__main__":
    unittest.main()
