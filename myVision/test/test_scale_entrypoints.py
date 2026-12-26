"""Smoke and integration tests for deployment mode entrypoints."""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from ruamel.yaml import YAML

import myVision.test  # noqa: F401 - installs test labelmap fixtures
from myVision.config import FrigateConfig
from myVision.config.scale import DeploymentModeEnum
from myVision.models import User
from myVision.scale.edge_commands import EdgeCommandBroker
from myVision.scale.entrypoints import (
    ControlPlaneRuntime,
    ControlPlaneStatsEmitter,
    EdgeAgentRuntime,
    resolve_deployment_mode,
)
from myVision.scale.leases import LeaseState

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_ROOT = REPO_ROOT / "deploy" / "scale"
AUTH_HEADERS = {"remote-user": "admin", "remote-role": "admin"}


def _camera_config(site: str = "site-a") -> dict[str, Any]:
    return {
        "site": site,
        "ffmpeg": {
            "inputs": [
                {
                    "path": "rtsp://10.0.0.10:554/stream1",
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {"width": 1280, "height": 720, "fps": 5},
    }


def _build_config(
    directory: str,
    *,
    mode: str = "control-plane",
    auth_enabled: bool = False,
    mqtt: dict[str, Any] | None = None,
    include_control_plane_url: bool = True,
) -> FrigateConfig:
    data: dict[str, Any] = {
        "mqtt": mqtt if mqtt is not None else {"enabled": False},
        "deployment": {
            "mode": mode,
            "media_access": {
                "mode": "direct-signed",
                "signing_key": "test-signing-secret",
                "grant_ttl_seconds": 300,
            },
        },
        "sites": {"site-a": {"name": "Site A"}},
        "edge_nodes": {
            "edge-a": {"site": "site-a", "capabilities": ["gpu"]},
        },
        "retention_policy": {"template": "90d"},
        "cameras": {"front_door": _camera_config()},
        "database": {"path": str(Path(directory) / "frigate.db")},
        "auth": {"enabled": auth_enabled},
    }
    if mode == "edge-agent":
        data["deployment"]["node_id"] = "edge-a"
        if include_control_plane_url:
            data["deployment"]["control_plane_url"] = (
                "ws://control-plane:5001/edge/connect"
            )
    return FrigateConfig(**data)


def _load_yaml(path: Path) -> dict[str, Any]:
    loaded = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise AssertionError(f"{path} did not contain a mapping")
    return loaded


def _person_detector(
    _camera_id: str, _data: bytes, _frame_id: int
) -> list[dict[str, Any]]:
    return [{"label": "person", "confidence": 0.9}]


class TestDeploymentAssets(unittest.TestCase):
    def test_mode_configs_validate_with_expected_modes(self) -> None:
        expected_modes = {
            "all-in-one": DeploymentModeEnum.all_in_one,
            "control-plane": DeploymentModeEnum.control_plane,
            "edge-agent": DeploymentModeEnum.edge_agent,
        }
        for directory, expected in expected_modes.items():
            with self.subTest(directory=directory):
                data = _load_yaml(DEPLOY_ROOT / directory / "config" / "config.yml")
                config = FrigateConfig(**data)
                self.assertEqual(config.deployment.mode, expected)
                self.assertIn("front_gate", config.cameras)
                self.assertFalse(config.mqtt.enabled)

    def test_compose_files_set_modes_and_require_no_external_services(self) -> None:
        for directory in ("all-in-one", "control-plane", "edge-agent"):
            with self.subTest(directory=directory):
                compose = _load_yaml(DEPLOY_ROOT / directory / "docker-compose.yml")
                services = compose["services"]
                self.assertEqual(len(services), 1)
                service = next(iter(services.values()))
                environment = service["environment"]
                self.assertEqual(environment["FRIGATE_DEPLOYMENT_MODE"], directory)
                for forbidden in ("postgres", "redis", "mqtt", "kafka"):
                    self.assertFalse(
                        any(forbidden in name for name in services),
                        f"unexpected external service for {directory}",
                    )
                volumes = " ".join(service["volumes"])
                self.assertIn("/config", volumes)
                self.assertIn("/media/frigate", volumes)

    def test_readme_documents_entrypoints_and_compatibility(self) -> None:
        readme = (DEPLOY_ROOT / "README.md").read_text(encoding="utf-8")
        for token in (
            "python3 -u -m myVision --mode all-in-one",
            "python3 -u -m myVision --mode control-plane",
            "python3 -u -m myVision --mode edge-agent",
            "external database",
            "message broker",
            "Home\nAssistant",
            "/edge/connect",
            "FRIGATE_API_HOST",
            "FRIGATE_EDGE_ROOT_DIR",
        ):
            self.assertIn(token, readme)


class TestDeploymentModeResolution(unittest.TestCase):
    def _clear_mode_env(self) -> dict[str, str | None]:
        return {"FRIGATE_DEPLOYMENT_MODE": os.environ.get("FRIGATE_DEPLOYMENT_MODE")}

    def test_explicit_mode_wins_over_environment_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory, mode="control-plane")
            with patch.dict(
                os.environ,
                {"FRIGATE_DEPLOYMENT_MODE": "edge-agent"},
                clear=False,
            ):
                self.assertEqual(
                    resolve_deployment_mode(config, "all-in-one"),
                    DeploymentModeEnum.all_in_one,
                )

    def test_environment_wins_over_config_and_empty_values_are_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory, mode="control-plane")
            with patch.dict(
                os.environ,
                {"FRIGATE_DEPLOYMENT_MODE": "edge-agent"},
                clear=False,
            ):
                self.assertEqual(
                    resolve_deployment_mode(config),
                    DeploymentModeEnum.edge_agent,
                )
            with patch.dict(
                os.environ,
                {"FRIGATE_DEPLOYMENT_MODE": ""},
                clear=False,
            ):
                self.assertEqual(
                    resolve_deployment_mode(config),
                    DeploymentModeEnum.control_plane,
                )

    def test_config_fallback_and_default_object_resolution(self) -> None:
        self.assertEqual(
            resolve_deployment_mode(object()), DeploymentModeEnum.all_in_one
        )
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory, mode="edge-agent")
            with patch.dict(
                os.environ,
                {"FRIGATE_DEPLOYMENT_MODE": ""},
                clear=False,
            ):
                self.assertEqual(
                    resolve_deployment_mode(config),
                    DeploymentModeEnum.edge_agent,
                )

    def test_invalid_mode_raises_value_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory)
            with self.assertRaises(ValueError):
                resolve_deployment_mode(config, "distributed-quantum")


class TestControlPlaneRuntime(unittest.TestCase):
    def _runtime(self, directory: str, **kwargs: Any) -> ControlPlaneRuntime:
        config = _build_config(
            directory,
            auth_enabled=kwargs.pop("auth_enabled", False),
            mqtt=kwargs.pop("mqtt", None),
        )
        runtime = ControlPlaneRuntime(config, **kwargs)
        self.addCleanup(runtime.close)
        return runtime

    def test_single_process_control_plane_api_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            self.assertIsNotNone(runtime.stats_emitter)
            self.assertIsNotNone(runtime.config_publisher)
            with TestClient(app) as client:
                response = client.get("/version", headers=AUTH_HEADERS)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.text.strip())

                config_response = client.get("/config", headers=AUTH_HEADERS)
                self.assertEqual(config_response.status_code, 200)
                self.assertEqual(
                    config_response.json()["deployment"]["mode"], "control-plane"
                )

                for path in (
                    "/stats",
                    "/stats?site_id=site-a",
                    "/stats/history",
                    "/recordings/storage",
                    "/metrics",
                    "/nodes",
                    "/sites",
                    "/events",
                    "/cameras",
                    "/media/index",
                    "/semantic/index/status",
                    "/retention/policies",
                ):
                    with self.subTest(path=path):
                        response = client.get(path, headers=AUTH_HEADERS)
                        self.assertEqual(response.status_code, 200, response.text)

                stats = client.get("/stats", headers=AUTH_HEADERS).json()
                self.assertIn("front_door", stats["cameras"])
                self.assertIn("service", stats)
                self.assertIn("storage", stats["service"])

                history = client.get(
                    "/stats/history?keys=service.last_updated",
                    headers=AUTH_HEADERS,
                )
                self.assertEqual(history.status_code, 200)
                self.assertIsInstance(history.json(), list)

                media = client.get("/media/index", headers=AUTH_HEADERS)
                self.assertEqual(media.json()["locations"], [])
                self.assertEqual(media.json()["count"], 0)

                nodes = client.get("/nodes", headers=AUTH_HEADERS).json()
                self.assertEqual(nodes["nodes"], [])

            runtime.close()

    def test_stats_emitter_history_key_filtering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory)
            emitter = ControlPlaneStatsEmitter(config)
            snapshot = emitter.get_latest_stats()
            self.assertIn("front_door", snapshot["cameras"])
            filtered = emitter.get_stats_history(
                ["service.last_updated", "cameras.camera_fps"]
            )
            self.assertEqual(len(filtered), 1)
            self.assertIn("last_updated", filtered[0]["service"])
            self.assertIn("camera_fps", filtered[0]["cameras"]["front_door"])
            self.assertNotIn("process_fps", filtered[0]["cameras"]["front_door"])

    def test_bootstrap_admin_auth_and_mqtt_config_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(
                directory,
                auth_enabled=True,
                mqtt={
                    "enabled": True,
                    "host": "homeassistant.local",
                    "port": 1883,
                    "topic_prefix": "frigate",
                },
            )
            runtime.build_app()
            users = list(User.select())
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0].username, "admin")
            self.assertEqual(users[0].role, "admin")
            self.assertTrue(users[0].password_hash)
            self.assertTrue(runtime.config.auth.admin_first_time_login)

            with TestClient(runtime.app) as client:
                response = client.get("/config", headers=AUTH_HEADERS)
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                self.assertEqual(payload["mqtt"]["host"], "homeassistant.local")
                self.assertEqual(payload["mqtt"]["topic_prefix"], "frigate")

    def test_edge_channel_registration_desired_state_and_acknowledgements(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            app.lease_manager.acquire_lease(
                "front_door",
                "site-a",
                "edge-a",
                ttl_seconds=60.0,
            )
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {
                                "gpu": True,
                                "embedding_models": ["clip"],
                                "features": ["recording"],
                            },
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    registered = websocket.receive_json()
                    self.assertEqual(registered["type"], "registered")
                    self.assertEqual(registered["node_id"], "edge-a")
                    self.assertTrue(registered["session_id"])

                    desired = websocket.receive_json()
                    self.assertEqual(desired["type"], "desired_state")
                    payload = desired["desired_state"]
                    self.assertEqual(payload["node_id"], "edge-a")
                    self.assertEqual(
                        [camera["camera_id"] for camera in payload["cameras"]],
                        ["front_door"],
                    )

                    websocket.send_json(
                        {
                            "type": "heartbeat",
                            "node_id": "edge-a",
                            "sequence": 1,
                            "sent_at": 11.0,
                            "applied_desired_version": payload["desired_version"],
                        }
                    )
                    heartbeat_ack = websocket.receive_json()
                    self.assertEqual(heartbeat_ack["type"], "heartbeat_ack")
                    self.assertEqual(heartbeat_ack["node_id"], "edge-a")

                    websocket.send_json(
                        {
                            "type": "status_summary",
                            "node_id": "edge-a",
                            "summary": {"online": True},
                            "sent_at": 12.0,
                        }
                    )
                    status_ack = websocket.receive_json()
                    self.assertEqual(status_ack["type"], "status_ack")
                    self.assertEqual(status_ack["node_id"], "edge-a")

                    websocket.send_json(
                        {
                            "type": "desired_state_report",
                            "node_id": "edge-a",
                            "desired_version": payload["desired_version"],
                            "applied_version": payload["desired_version"],
                            "outcome": "applied",
                            "reported_at": 13.0,
                        }
                    )
                    websocket.send_json({"type": "ping", "sent_at": 14.0})
                    pong = websocket.receive_json()
                    self.assertEqual(pong["type"], "pong")
                    manager = getattr(app, "desired_state_manager")
                    status = manager.status("edge-a")
                    self.assertTrue(status.converged)
                    self.assertEqual(status.applied_version, payload["desired_version"])

                node_response = client.get("/nodes", headers=AUTH_HEADERS)
                self.assertEqual(node_response.status_code, 200)
                nodes = node_response.json()["nodes"]
                self.assertEqual(len(nodes), 1)
                self.assertEqual(nodes[0]["node_id"], "edge-a")
                self.assertEqual(nodes[0]["site_id"], "site-a")

    def test_edge_channel_heartbeat_renews_active_leases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            lease = app.lease_manager.acquire_lease(
                "front_door",
                "site-a",
                "edge-a",
                ttl_seconds=2.0,
            )
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {"gpu": True},
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    self.assertEqual(websocket.receive_json()["type"], "desired_state")
                    websocket.send_json(
                        {
                            "type": "heartbeat",
                            "node_id": "edge-a",
                            "sequence": 1,
                            "sent_at": 11.0,
                            "applied_desired_version": 1,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "heartbeat_ack")
                    renewed = app.lease_manager.get_lease("front_door")
                    self.assertEqual(renewed.state, LeaseState.ACTIVE)
                    self.assertEqual(renewed.epoch, lease.epoch)
                    self.assertGreater(renewed.expires_at, lease.expires_at + 10.0)

    def test_edge_channel_heartbeat_reacquires_expired_leases_and_pushes_state(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {"gpu": True},
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    desired = websocket.receive_json()
                    self.assertEqual(desired["type"], "desired_state")
                    initial_version = desired["desired_state"]["desired_version"]
                    self.assertEqual(desired["desired_state"]["cameras"], [])

                    lease = app.lease_manager.acquire_lease(
                        "front_door",
                        "site-a",
                        "edge-a",
                        ttl_seconds=0.01,
                    )
                    time.sleep(0.05)
                    expired = app.lease_manager.expire_leases()
                    self.assertEqual(
                        [item.camera_id for item in expired], ["front_door"]
                    )
                    self.assertEqual(
                        app.lease_manager.get_lease("front_door").state,
                        LeaseState.EXPIRED,
                    )

                    websocket.send_json(
                        {
                            "type": "heartbeat",
                            "node_id": "edge-a",
                            "sequence": 1,
                            "sent_at": 11.0,
                            "applied_desired_version": initial_version,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "heartbeat_ack")
                    pushed = websocket.receive_json()
                    self.assertEqual(pushed["type"], "desired_state")
                    payload = pushed["desired_state"]
                    self.assertGreater(payload["desired_version"], initial_version)
                    self.assertEqual(
                        [camera["camera_id"] for camera in payload["cameras"]],
                        ["front_door"],
                    )
                    recovered = app.lease_manager.get_lease("front_door")
                    self.assertEqual(recovered.state, LeaseState.ACTIVE)
                    self.assertEqual(recovered.node_id, "edge-a")
                    self.assertEqual(recovered.epoch, lease.epoch + 1)

    def test_edge_channel_registration_reacquires_expired_leases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            lease = app.lease_manager.acquire_lease(
                "front_door",
                "site-a",
                "edge-a",
                ttl_seconds=0.01,
            )
            time.sleep(0.05)
            expired = app.lease_manager.expire_leases()
            self.assertEqual([item.camera_id for item in expired], ["front_door"])
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {"gpu": True},
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    desired = websocket.receive_json()
                    self.assertEqual(desired["type"], "desired_state")
                    payload = desired["desired_state"]
                    self.assertEqual(
                        [camera["camera_id"] for camera in payload["cameras"]],
                        ["front_door"],
                    )
                    recovered = app.lease_manager.get_lease("front_door")
                    self.assertEqual(recovered.state, LeaseState.ACTIVE)
                    self.assertEqual(recovered.node_id, "edge-a")
                    self.assertEqual(recovered.epoch, lease.epoch + 1)

    def test_edge_channel_owned_cameras_and_heartbeat_pushes_newer_desired_state(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {"gpu": True},
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    desired = websocket.receive_json()
                    self.assertEqual(desired["type"], "desired_state")
                    payload = desired["desired_state"]
                    self.assertEqual(payload["cameras"], [])
                    initial_version = payload["desired_version"]

                    websocket.send_json(
                        {
                            "type": "heartbeat",
                            "node_id": "edge-a",
                            "sequence": 1,
                            "sent_at": 11.0,
                            "applied_desired_version": initial_version,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "heartbeat_ack")
                    websocket.send_json({"type": "ping", "sent_at": 12.0})
                    self.assertEqual(websocket.receive_json()["type"], "pong")

                    app.lease_manager.acquire_lease(
                        "front_door",
                        "site-a",
                        "edge-a",
                        ttl_seconds=60.0,
                    )
                    websocket.send_json(
                        {
                            "type": "heartbeat",
                            "node_id": "edge-a",
                            "sequence": 2,
                            "sent_at": 13.0,
                            "applied_desired_version": initial_version,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "heartbeat_ack")
                    pushed = websocket.receive_json()
                    self.assertEqual(pushed["type"], "desired_state")
                    pushed_payload = pushed["desired_state"]
                    self.assertGreater(
                        pushed_payload["desired_version"], initial_version
                    )
                    self.assertEqual(
                        [camera["camera_id"] for camera in pushed_payload["cameras"]],
                        ["front_door"],
                    )
                    self.assertEqual(
                        [
                            allocation["camera_id"]
                            for allocation in pushed_payload["camera_allocations"]
                        ],
                        ["front_door"],
                    )

                    websocket.send_json(
                        {
                            "type": "heartbeat",
                            "node_id": "edge-a",
                            "sequence": 3,
                            "sent_at": 14.0,
                            "applied_desired_version": pushed_payload[
                                "desired_version"
                            ],
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "heartbeat_ack")
                    websocket.send_json({"type": "ping", "sent_at": 15.0})
                    self.assertEqual(websocket.receive_json()["type"], "pong")

    def test_stats_reflect_fresh_edge_capture_activity_for_leased_camera(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {"gpu": True},
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    self.assertEqual(websocket.receive_json()["type"], "desired_state")

                    summary: dict[str, Any] = {
                        "online": True,
                        "capture": {
                            "cameras": {
                                "front_door": {
                                    "stats": {"fps": 4.5},
                                    "streams": {
                                        "front_door:frames": {
                                            "phase": "running",
                                            "reconnect_count": 2,
                                        }
                                    },
                                }
                            }
                        },
                    }
                    websocket.send_json(
                        {
                            "type": "status_summary",
                            "node_id": "edge-a",
                            "summary": summary,
                            "sent_at": 20.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "status_ack")

                    stats = client.get("/stats", headers=AUTH_HEADERS).json()
                    camera = stats["cameras"]["front_door"]
                    self.assertEqual(camera["camera_fps"], 0.0)
                    self.assertEqual(camera["connection_quality"], "unusable")

                    app.lease_manager.acquire_lease(
                        "front_door",
                        "site-a",
                        "edge-a",
                        ttl_seconds=60.0,
                    )
                    stats = client.get("/stats", headers=AUTH_HEADERS).json()
                    camera = stats["cameras"]["front_door"]
                    self.assertEqual(camera["camera_fps"], 4.5)
                    self.assertEqual(camera["process_fps"], 4.5)
                    self.assertEqual(camera["detection_fps"], 0.0)
                    self.assertEqual(camera["connection_quality"], "good")
                    self.assertEqual(camera["reconnects_last_hour"], 2)
                    self.assertEqual(stats["camera_fps"], 4.5)

                    summary["capture"]["cameras"]["front_door"]["streams"][
                        "front_door:frames"
                    ]["phase"] = "reconnecting"
                    websocket.send_json(
                        {
                            "type": "status_summary",
                            "node_id": "edge-a",
                            "summary": summary,
                            "sent_at": 21.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "status_ack")
                    stats = client.get("/stats", headers=AUTH_HEADERS).json()
                    camera = stats["cameras"]["front_door"]
                    self.assertEqual(camera["camera_fps"], 0.0)
                    self.assertEqual(camera["connection_quality"], "unusable")

    def test_stats_grace_preserves_recent_edge_activity_across_lease_gap(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {"gpu": True},
                            "applied_desired_version": 0,
                            "request_desired_state": True,
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    self.assertEqual(websocket.receive_json()["type"], "desired_state")

                    websocket.send_json(
                        {
                            "type": "status_summary",
                            "node_id": "edge-a",
                            "summary": {
                                "online": True,
                                "capture": {
                                    "cameras": {
                                        "front_door": {
                                            "stats": {"fps": 4.5},
                                            "streams": {
                                                "front_door:frames": {
                                                    "phase": "running",
                                                }
                                            },
                                        }
                                    }
                                },
                            },
                            "sent_at": 20.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "status_ack")

                    lease = app.lease_manager.acquire_lease(
                        "front_door",
                        "site-a",
                        "edge-a",
                        ttl_seconds=60.0,
                    )
                    stats = client.get("/stats", headers=AUTH_HEADERS).json()
                    self.assertEqual(stats["cameras"]["front_door"]["camera_fps"], 4.5)

                    app.lease_manager.release_lease("front_door", "edge-a", lease.epoch)
                    stats = client.get("/stats", headers=AUTH_HEADERS).json()
                    camera = stats["cameras"]["front_door"]
                    self.assertEqual(camera["camera_fps"], 4.5)
                    self.assertEqual(camera["connection_quality"], "good")

                    emitter = runtime.stats_emitter
                    self.assertIsNotNone(emitter)
                    assert emitter is not None
                    owner, cached_at, cached_stats = emitter._edge_camera_stats_cache[
                        "front_door"
                    ]
                    emitter._edge_camera_stats_cache["front_door"] = (
                        owner,
                        cached_at - 61.0,
                        cached_stats,
                    )
                    stats = client.get("/stats", headers=AUTH_HEADERS).json()
                    camera = stats["cameras"]["front_door"]
                    self.assertEqual(camera["camera_fps"], 0.0)
                    self.assertEqual(camera["connection_quality"], "unusable")

    def test_edge_channel_protocol_errors_do_not_drop_connection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_text("not-json")
                    error = websocket.receive_json()
                    self.assertEqual(error["type"], "error")
                    self.assertEqual(error["code"], "invalid_json")

                    websocket.send_json({"type": "unknown"})
                    error = websocket.receive_json()
                    self.assertEqual(error["type"], "error")
                    self.assertEqual(error["code"], "invalid_message")

                    websocket.send_json({"type": "ping", "sent_at": 1.0})
                    self.assertEqual(websocket.receive_json()["type"], "pong")

    def test_edge_channel_routes_command_results_to_broker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            broker = EdgeCommandBroker()
            self.addCleanup(broker.close)
            app.edge_command_broker = broker
            app.lease_manager.acquire_lease(
                "front_door",
                "site-a",
                "edge-a",
                ttl_seconds=60.0,
            )
            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {},
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    self.assertEqual(websocket.receive_json()["type"], "desired_state")
                    outcomes: dict[str, Any] = {}
                    errors: list[BaseException] = []

                    def send() -> None:
                        try:
                            outcomes.update(
                                broker.send_and_wait(
                                    ["edge-a"],
                                    "media_sync",
                                    {"reset": True, "media_types": ["all"]},
                                    timeout=5.0,
                                )
                            )
                        except BaseException as exc:  # pragma: no cover - test helper
                            errors.append(exc)

                    thread = threading.Thread(target=send)
                    thread.start()
                    command = websocket.receive_json()
                    self.assertEqual(command["type"], "command")
                    self.assertEqual(command["name"], "media_sync")
                    websocket.send_json(
                        {
                            "type": "command_result",
                            "node_id": "edge-a",
                            "command_id": command["command_id"],
                            "name": "media_sync",
                            "status": "ok",
                            "result": {"reset": True, "results": {}},
                            "error": None,
                            "completed_at": 12.0,
                        }
                    )
                    thread.join(timeout=5.0)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(errors, [])
                    outcome = outcomes["edge-a"]
                    self.assertEqual(outcome.status, "ok")
                    self.assertEqual(outcome.result, {"reset": True, "results": {}})

    def test_edge_channel_disconnect_fails_pending_commands(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            broker = EdgeCommandBroker()
            self.addCleanup(broker.close)
            app.edge_command_broker = broker
            app.lease_manager.acquire_lease(
                "front_door",
                "site-a",
                "edge-a",
                ttl_seconds=60.0,
            )
            outcomes: dict[str, Any] = {}

            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {},
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    self.assertEqual(websocket.receive_json()["type"], "desired_state")

                    def send() -> None:
                        outcomes.update(
                            broker.send_and_wait(
                                ["edge-a"], "media_sync", {}, timeout=5.0
                            )
                        )

                    thread = threading.Thread(target=send)
                    thread.start()
                    command = websocket.receive_json()
                    self.assertEqual(command["type"], "command")
                thread.join(timeout=5.0)
                self.assertFalse(thread.is_alive())
                self.assertEqual(outcomes["edge-a"].status, "offline")

    def test_runtime_close_fails_pending_commands_and_clears_broker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            runtime = self._runtime(directory)
            app = runtime.build_app()
            broker = runtime.edge_command_broker
            self.assertIsNotNone(broker)
            self.assertIs(app.edge_command_broker, broker)
            assert broker is not None
            app.lease_manager.acquire_lease(
                "front_door",
                "site-a",
                "edge-a",
                ttl_seconds=60.0,
            )
            outcomes: dict[str, Any] = {}

            with TestClient(app) as client:
                with client.websocket_connect("/edge/connect") as websocket:
                    websocket.send_json(
                        {
                            "type": "register",
                            "protocol": 1,
                            "node_id": "edge-a",
                            "site_id": "site-a",
                            "version": "0.19.0",
                            "capabilities": {},
                            "sent_at": 10.0,
                        }
                    )
                    self.assertEqual(websocket.receive_json()["type"], "registered")
                    self.assertEqual(websocket.receive_json()["type"], "desired_state")
                    self.assertIn("edge-a", broker.online_nodes())

                    def send() -> None:
                        outcomes.update(
                            broker.send_and_wait(
                                ["edge-a"], "media_sync", {}, timeout=30.0
                            )
                        )

                    thread = threading.Thread(target=send)
                    thread.start()
                    command = websocket.receive_json()
                    self.assertEqual(command["type"], "command")

                    runtime.close()
                    thread.join(timeout=5.0)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(outcomes["edge-a"].status, "offline")
                    self.assertTrue(broker.closed)
                    self.assertEqual(broker.online_nodes(), ())
                    self.assertIsNone(runtime.edge_command_broker)


class TestEdgeAgentRuntime(unittest.IsolatedAsyncioTestCase):
    async def test_edge_agent_runtime_starts_offline_and_processes_local_frame(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(
                directory,
                mode="edge-agent",
                include_control_plane_url=False,
            )
            runtime = EdgeAgentRuntime(
                config,
                root_dir=Path(directory) / "edge",
                node_id="edge-a",
                site_id="site-a",
                control_plane_url=None,
                detector=_person_detector,
            )
            self.assertEqual(runtime.node_id, "edge-a")
            self.assertEqual(runtime.site_id, "site-a")
            self.assertIsNone(runtime.control_plane_url)
            agent = runtime.start()
            try:
                self.assertTrue(agent.started)
                status = agent.desired_state_applier.status()
                self.assertEqual(status.applied_version, 1)
                self.assertEqual(status.convergence_state.value, "converged")
                frame = agent.process_frame(
                    "front_door",
                    b"local-frame",
                    timestamp=100.0,
                    duration=0.5,
                    frame_id=1,
                )
                self.assertIsNotNone(frame.event_id)
                self.assertIsNotNone(frame.snapshot_id)
                self.assertEqual(len(agent.list_local_events()), 1)
            finally:
                await runtime.stop()

    async def test_edge_agent_runtime_run_honors_stop_event(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(
                directory,
                mode="edge-agent",
                include_control_plane_url=False,
            )
            runtime = EdgeAgentRuntime(
                config,
                root_dir=Path(directory) / "edge",
                node_id="edge-a",
                site_id="site-a",
                control_plane_url=None,
            )
            stop_event = threading.Event()
            stop_event.set()
            await asyncio.wait_for(runtime.run(stop_event=stop_event), timeout=5.0)
            self.assertFalse(runtime._started)


class TestCliDispatch(unittest.TestCase):
    def _run_main(self, argv: list[str], config: object) -> dict[str, Any]:
        import myVision.__main__ as entrypoint

        old_thread_name = threading.current_thread().name
        self.addCleanup(setattr, threading.current_thread(), "name", old_thread_name)
        mocks: dict[str, Any] = {}
        with (
            patch.dict(os.environ, {"FRIGATE_ROOT_SERVICES": "frigate"}),
            patch.object(sys, "argv", argv),
            patch.object(entrypoint.mp, "get_context") as get_context,
            patch.object(entrypoint.mp, "Event", return_value=object()),
            patch.object(entrypoint.faulthandler, "enable"),
            patch.object(entrypoint, "setup_logging"),
            patch.object(entrypoint, "warn_unknown_root_services"),
            patch.object(entrypoint.signal, "signal"),
            patch.object(entrypoint.FrigateConfig, "load", return_value=config),
        ):
            get_context.return_value.Manager.return_value = object()
            mocks["entrypoint"] = entrypoint
            entrypoint.main()
        return mocks

    def test_control_plane_mode_dispatches_to_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory, mode="control-plane")
            with patch(
                "myVision.scale.entrypoints.run_control_plane"
            ) as run_control_plane:
                self._run_main(
                    [
                        "myVision",
                        "--mode",
                        "control-plane",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        "5101",
                    ],
                    config,
                )
        run_control_plane.assert_called_once_with(
            config,
            host="127.0.0.1",
            port=5101,
            override_mode="control-plane",
            override_source="cli",
        )

    def test_edge_agent_mode_dispatches_to_async_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory, mode="edge-agent")
            fake_run = AsyncMock(return_value=None)
            with patch("myVision.scale.entrypoints.run_edge_agent", new=fake_run):
                self._run_main(
                    [
                        "myVision",
                        "--mode",
                        "edge-agent",
                        "--edge-root",
                        "/tmp/edge-root",
                        "--node-id",
                        "edge-a",
                        "--site-id",
                        "site-a",
                        "--control-plane-url",
                        "ws://cp:5001/edge/connect",
                    ],
                    config,
                )
            fake_run.assert_awaited_once()
            args = fake_run.await_args.args
            self.assertIs(args[0], config)
            kwargs = fake_run.await_args.kwargs
            self.assertEqual(kwargs["root_dir"], "/tmp/edge-root")
            self.assertEqual(kwargs["node_id"], "edge-a")
            self.assertEqual(kwargs["site_id"], "site-a")
            self.assertEqual(kwargs["control_plane_url"], "ws://cp:5001/edge/connect")

    def test_default_mode_keeps_single_node_app_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config = _build_config(directory, mode="all-in-one")
            import myVision.__main__ as entrypoint

            with patch.object(entrypoint, "FrigateApp") as app_cls:
                self._run_main(["myVision"], config)
            app_cls.return_value.start.assert_called_once()


class TestSingleNodeCompatibility(unittest.TestCase):
    def test_all_in_one_config_keeps_config_api_media_mqtt_and_ha_contracts(
        self,
    ) -> None:
        config_data = _load_yaml(DEPLOY_ROOT / "all-in-one" / "config" / "config.yml")
        config_data["database"] = {"path": "/tmp/frigate-all-in-one-compat.db"}
        config_data["mqtt"] = {
            "enabled": True,
            "host": "homeassistant.local",
            "port": 1883,
            "topic_prefix": "frigate",
            "client_id": "frigate-all-in-one",
            "stats_interval": 30,
        }
        config_data["cameras"]["front_gate"]["record"] = {"enabled": True}
        config = FrigateConfig(**config_data)
        self.assertEqual(config.deployment.mode, DeploymentModeEnum.all_in_one)
        self.assertTrue(config.mqtt.enabled)
        self.assertEqual(config.mqtt.topic_prefix, "frigate")
        self.assertIn("front_gate", config.cameras)
        self.assertEqual(config.cameras["front_gate"].record.enabled, True)

        with tempfile.TemporaryDirectory() as directory:
            runtime = ControlPlaneRuntime(
                config,
                database_path=Path(directory) / "compat.db",
            )
            self.addCleanup(runtime.close)
            app = runtime.build_app()
            with TestClient(app) as client:
                config_response = client.get("/config", headers=AUTH_HEADERS)
                self.assertEqual(config_response.status_code, 200)
                payload = config_response.json()
                self.assertTrue(payload["mqtt"]["enabled"])
                self.assertEqual(payload["mqtt"]["topic_prefix"], "frigate")
                self.assertIn("front_gate", payload["cameras"])

                stats_response = client.get("/stats", headers=AUTH_HEADERS)
                self.assertEqual(stats_response.status_code, 200)
                self.assertIn("front_gate", stats_response.json()["cameras"])

                media_response = client.get("/media/index", headers=AUTH_HEADERS)
                self.assertEqual(media_response.status_code, 200)

                storage_response = client.get(
                    "/recordings/storage", headers=AUTH_HEADERS
                )
                self.assertEqual(storage_response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
