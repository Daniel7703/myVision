"""Tests for the admin local camera device APIs."""

import os
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

from joserfc.jwk import OctKey
from ruamel.yaml import YAML

from myVision.local_camera.config import LocalCameraConfigError, LocalCameraGo2rtcError
from myVision.local_camera.devices import LocalCameraDeviceError, VideoDevice
from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.local_camera.tokens import validate_publish_token
from myVision.models import Event, Recordings, ReviewSegment, User
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

DEVICES = "myVision.local_camera.devices"
API = "myVision.api.local_camera"


class TestLocalCameraDeviceApi(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, ReviewSegment, Recordings, User])
        self.minimal_config["models"] = [
            {"devices": ["cpu"], "labelmap_path": "labelmap.txt"}
        ]
        self.app = super().create_app()
        self.app.state.local_camera_devices = None
        self.client = AuthTestClient(self.app)

    def _patch_enumeration(self, entries, names=None, readable=None):
        names = names or {entry: f"Camera {entry}" for entry in entries}
        readable = readable or {entry: True for entry in entries}

        patches = [
            patch(f"{DEVICES}._sysfs_entries", return_value=list(entries)),
            patch(
                f"{DEVICES}._read_sysfs_name", side_effect=lambda entry: names[entry]
            ),
            patch(f"{DEVICES}._exists", return_value=True),
            patch(
                f"{DEVICES}._readable",
                side_effect=lambda path: readable[path.removeprefix("/dev/")],
            ),
        ]

        started = [item.start() for item in patches]
        for item in patches:
            self.addCleanup(item.stop)
        return started

    def _probe_payload(self, **overrides):
        payload = {
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "pixel_format": "mjpeg",
            "codec": "mjpeg",
        }
        payload.update(overrides)
        return payload

    def test_lists_available_devices(self):
        self._patch_enumeration(["video0", "video1"])
        with (
            patch(
                f"{DEVICES}.query_device",
                side_effect=[
                    (True, "USB Camera", ["MJPG", "YUYV"]),
                    (True, "Built-in Camera", ["YUYV"]),
                ],
            ),
            patch(f"{DEVICES}.probe_details", return_value=self._probe_payload()),
            patch("os.path.isdir", return_value=True),
        ):
            response = self.client.get("/local_cameras/devices")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["sysfs_available"] is True
        assert [device["path"] for device in body["devices"]] == [
            "/dev/video0",
            "/dev/video1",
        ]
        first = body["devices"][0]
        assert first["name"] == "USB Camera"
        assert first["available"] is True
        assert first["width"] == 1920
        assert first["height"] == 1080
        assert first["fps"] == 30.0
        assert first["formats"] == ["MJPG", "YUYV"]

    def test_unreadable_device_does_not_hide_others(self):
        self._patch_enumeration(
            ["video0", "video1"],
            readable={"video0": False, "video1": True},
        )
        with (
            patch(
                f"{DEVICES}.query_device",
                return_value=(True, "Camera", ["YUYV"]),
            ) as query,
            patch(f"{DEVICES}.probe_details", return_value=self._probe_payload()),
        ):
            response = self.client.get("/local_cameras/devices")

        assert response.status_code == 200, response.text
        devices = response.json()["devices"]
        assert len(devices) == 2
        assert devices[0]["available"] is False
        assert "not readable" in devices[0]["error"]
        assert devices[1]["available"] is True
        # The unreadable node is never opened.
        assert query.call_count == 1

    def test_non_capture_node_is_reported(self):
        self._patch_enumeration(["video0"])
        with (
            patch(f"{DEVICES}.query_device", return_value=(False, "Metadata", [])),
            patch(f"{DEVICES}.probe_details") as probe,
        ):
            response = self.client.get("/local_cameras/devices")

        assert response.status_code == 200, response.text
        device = response.json()["devices"][0]
        assert device["capture"] is False
        assert device["available"] is False
        assert "not a video capture device" in device["error"]
        assert probe.call_count == 0

    def test_missing_device_node_is_reported(self):
        self._patch_enumeration(["video0"])
        with (
            patch(f"{DEVICES}._exists", return_value=False),
            patch(f"{DEVICES}.query_device") as query,
        ):
            response = self.client.get("/local_cameras/devices")

        assert response.status_code == 200, response.text
        device = response.json()["devices"][0]
        assert device["available"] is False
        assert "does not exist" in device["error"]
        assert query.call_count == 0

    def test_probe_returns_dimensions_and_formats(self):
        self._patch_enumeration(["video0"])
        with (
            patch(
                f"{DEVICES}.query_device",
                return_value=(True, "USB Camera", ["MJPG"]),
            ),
            patch(
                f"{DEVICES}.probe_details",
                return_value=self._probe_payload(width=1280, height=720, fps=25.0),
            ),
        ):
            response = self.client.post(
                "/local_cameras/probe", json={"path": "/dev/video0"}
            )

        assert response.status_code == 200, response.text
        device = response.json()["device"]
        assert device["path"] == "/dev/video0"
        assert device["width"] == 1280
        assert device["height"] == 720
        assert device["fps"] == 25.0
        assert device["formats"] == ["MJPG"]

    def test_probe_rejects_arbitrary_paths(self):
        self._patch_enumeration(["video0"])
        for path in (
            "/etc/passwd",
            "/dev/video0/../../etc/passwd",
            "/dev/video0; rm -rf /",
            "rtsp://10.0.0.1/live",
            "",
        ):
            with self.subTest(path=path):
                with (
                    patch(f"{DEVICES}.probe_details") as probe,
                    patch(f"{DEVICES}.query_device") as query,
                ):
                    response = self.client.post(
                        "/local_cameras/probe", json={"path": path}
                    )

                assert response.status_code == 400, response.text
                assert response.json()["code"] == "invalid_device_path"
                assert probe.call_count == 0
                assert query.call_count == 0

    def test_probe_rejects_device_missing_from_enumeration(self):
        self._patch_enumeration([])
        for path in ("/dev/video0", "/dev/video00"):
            with self.subTest(path=path):
                response = self.client.post("/local_cameras/probe", json={"path": path})

                assert response.status_code == 400, response.text
                assert response.json()["code"] == "unknown_device"

    def test_probe_reports_a_device_that_disappeared(self):
        self._patch_enumeration(["video0"])
        with (
            patch(
                f"{DEVICES}.query_device",
                return_value=(True, "Camera", ["YUYV"]),
            ),
            patch(
                f"{DEVICES}.probe_details",
                side_effect=LocalCameraDeviceError(
                    "probe_failed", "The device /dev/video0 could not be read."
                ),
            ),
        ):
            response = self.client.post(
                "/local_cameras/probe", json={"path": "/dev/video0"}
            )

        assert response.status_code == 400, response.text
        assert response.json()["code"] == "probe_failed"

    def test_missing_sysfs_yields_an_empty_list(self):
        with (
            patch(f"{DEVICES}._sysfs_entries", side_effect=FileNotFoundError),
            patch("os.path.isdir", return_value=False),
        ):
            response = self.client.get("/local_cameras/devices")

        assert response.status_code == 200, response.text
        assert response.json() == {"devices": [], "sysfs_available": False}

    def test_non_admin_is_forbidden(self):
        self._patch_enumeration(["video0"])
        headers = {"remote-user": "viewer", "remote-role": "viewer"}

        listing = self.client.get("/local_cameras/devices", headers=headers)
        probe = self.client.post(
            "/local_cameras/probe",
            json={"path": "/dev/video0"},
            headers=headers,
        )

        assert listing.status_code == 403
        assert "devices" not in listing.json()
        assert probe.status_code == 403

    def test_device_cache_is_refreshed_on_request(self):
        calls = 0

        def entries():
            nonlocal calls
            calls += 1
            return ["video0"]

        with (
            patch(f"{DEVICES}._sysfs_entries", side_effect=entries),
            patch(f"{DEVICES}._read_sysfs_name", return_value="Camera"),
            patch(f"{DEVICES}._exists", return_value=True),
            patch(f"{DEVICES}._readable", return_value=True),
            patch(f"{DEVICES}.query_device", return_value=(True, "Camera", [])),
            patch(f"{DEVICES}.probe_details", return_value=self._probe_payload()),
            patch("os.path.isdir", return_value=True),
        ):
            self.client.get("/local_cameras/devices")
            self.client.get("/local_cameras/devices")
            self.client.get("/local_cameras/devices", params={"refresh": True})

        assert calls == 2


class TestLocalCameraApi(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, ReviewSegment, Recordings, User])
        self.minimal_config["models"] = [
            {"devices": ["cpu"], "labelmap_path": "labelmap.txt"}
        ]
        self.app = super().create_app()
        self.app.state.local_camera_devices = None
        self.app.jwt_token = OctKey.import_key(b"0" * 32)
        self.client = AuthTestClient(self.app)

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config_path = os.path.join(directory.name, "config.yml")
        yaml = YAML()
        with open(self.config_path, "w") as handle:
            yaml.dump(
                {
                    "mqtt": {"host": "mqtt"},
                    "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
                    "cameras": {
                        "front_door": {
                            "ffmpeg": {
                                "inputs": [
                                    {
                                        "path": "rtsp://10.0.0.1:554/video",
                                        "roles": ["detect"],
                                    }
                                ]
                            },
                            "detect": {
                                "height": 1080,
                                "width": 1920,
                                "fps": 5,
                            },
                        }
                    },
                },
                handle,
            )

        self.state_store = LocalCameraStateStore(
            os.path.join(directory.name, "state.json")
        )
        self.app.state.local_camera_state_store = self.state_store

        def swap(app, config):
            app.frigate_config = config

        self.patches = [
            patch(
                f"{API}.find_config_file",
                return_value=self.config_path,
            ),
            patch(f"{API}.swap_runtime_config", side_effect=swap),
            patch(f"{API}.restart_go2rtc"),
            patch(f"{API}._online_cameras", return_value=set()),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def _config(self) -> dict:
        yaml = YAML(typ="safe")
        with open(self.config_path) as handle:
            return yaml.load(handle)

    def _create_browser(self, name: str = "desk") -> dict:
        response = self.client.post(
            "/local_cameras/cameras",
            json={"name": name, "kind": "browser"},
        )
        assert response.status_code == 200, response.text
        return response.json()

    def _create_device(self, name: str = "desk") -> dict:
        device = VideoDevice(
            path="/dev/video0",
            name="USB Camera",
            available=True,
            readable=True,
            capture=True,
            width=640,
            height=480,
            fps=30.0,
            pixel_format="mjpeg",
            formats=["MJPG"],
        )
        with (
            patch(f"{API}.probe_device", return_value=device),
            patch(f"{API}._cached_devices", return_value=[device]),
        ):
            response = self.client.post(
                "/local_cameras/cameras",
                json={
                    "name": name,
                    "kind": "device",
                    "device": "/dev/video0",
                },
            )
        assert response.status_code == 200, response.text
        return response.json()

    def test_status_reports_a_pulled_device(self):
        self._create_device()
        unavailable = VideoDevice(
            path="/dev/video0",
            name="USB Camera",
            available=False,
            readable=False,
            capture=True,
            error="The device is no longer readable",
        )

        with patch(f"{API}._cached_devices", return_value=[unavailable]):
            response = self.client.get("/local_cameras/cameras/desk")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["device_available"] is False
        assert body["online"] is False
        assert "no longer readable" in body["error"]

    def test_status_reports_a_missing_stream(self):
        self._create_browser()
        self.app.frigate_config.go2rtc.streams.pop("desk")

        response = self.client.get("/local_cameras/cameras/desk")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["stream_configured"] is False
        assert body["error"] == "The go2rtc stream is missing"

    def test_status_reports_never_published(self):
        self._create_browser()

        response = self.client.get("/local_cameras/cameras/desk")

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["never_published"] is True
        assert body["last_publish_at"] is None
        assert body["error"] is None

    def test_status_reports_and_recovers_an_interrupted_publish(self):
        self._create_browser()
        self.state_store.update(
            "desk", lambda current: replace(current, last_publish_at=100.0)
        )

        stopped = self.client.get("/local_cameras/cameras/desk")
        assert stopped.status_code == 200
        assert stopped.json()["error"] == "Browser publishing has stopped"

        with patch(f"{API}._online_cameras", return_value={"desk"}):
            recovered = self.client.get("/local_cameras/cameras/desk")

        assert recovered.status_code == 200
        body = recovered.json()
        assert body["online"] is True
        assert body["error"] is None

    def test_list_includes_every_local_camera(self):
        self._create_browser()
        self._create_device("office")

        response = self.client.get("/local_cameras/cameras")

        assert response.status_code == 200, response.text
        cameras = {camera["camera"]: camera for camera in response.json()["cameras"]}
        assert set(cameras) == {"desk", "office"}
        assert cameras["desk"]["kind"] == "browser"
        assert cameras["office"]["kind"] == "device"

    def test_create_device_fails_cleanly_when_the_device_disappears(self):
        error = LocalCameraDeviceError(
            "probe_failed",
            "The device /dev/video0 could not be read",
            400,
        )

        with patch(f"{API}.probe_device", side_effect=error):
            response = self.client.post(
                "/local_cameras/cameras",
                json={
                    "name": "desk",
                    "kind": "device",
                    "device": "/dev/video0",
                },
            )

        assert response.status_code == 400
        assert response.json()["code"] == "probe_failed"
        assert self.state_store.get("desk") is None
        assert "desk" not in self.app.frigate_config.cameras

    def test_create_maps_an_unwritable_config_to_an_error(self):
        device = VideoDevice(
            path="/dev/video0",
            name="USB Camera",
            available=True,
            readable=True,
            capture=True,
            width=640,
            height=480,
            fps=30.0,
        )

        with (
            patch(f"{API}.probe_device", return_value=device),
            patch(
                f"{API}.add_device_camera",
                side_effect=LocalCameraConfigError("read-only config"),
            ),
        ):
            response = self.client.post(
                "/local_cameras/cameras",
                json={
                    "name": "desk",
                    "kind": "device",
                    "device": "/dev/video0",
                },
            )

        assert response.status_code == 500
        assert self.state_store.get("desk") is None
        assert "desk" not in self.app.frigate_config.cameras

    def test_cleanup_failure_does_not_affect_other_cameras(self):
        self._create_browser()
        self._create_browser("office")

        with patch(
            f"{API}.remove_local_camera",
            side_effect=LocalCameraConfigError("read-only config"),
        ):
            failed = self.client.delete("/local_cameras/cameras/desk")

        assert failed.status_code == 500
        assert self.client.get("/local_cameras/cameras/desk").status_code == 200
        assert self.client.get("/local_cameras/cameras/office").status_code == 200

        deleted = self.client.delete("/local_cameras/cameras/office")
        assert deleted.status_code == 200
        assert self.state_store.get("office") is None

    def test_create_browser_camera_issues_a_scoped_token(self):
        body = self._create_browser()

        assert body["success"] is True
        camera = body["camera"]
        assert camera["camera"] == "desk"
        assert camera["kind"] == "browser"
        assert camera["device"] is None
        assert camera["configured"] is True
        assert camera["stream_configured"] is True
        assert camera["never_published"] is True
        assert body["token_type"] == "Bearer"
        assert body["publish_path"] == "/api/go2rtc/webrtc?dst=desk"

        claims = validate_publish_token(
            body["device_token"], self.app.jwt_token, camera="desk", version=1
        )
        assert claims is not None
        assert claims.kind == "browser"
        assert (
            validate_publish_token(
                body["device_token"],
                self.app.jwt_token,
                now=body["expires_at"],
            )
            is None
        )

        data = self._config()
        assert data["go2rtc"]["streams"]["desk"] is None
        assert (
            data["cameras"]["desk"]["ffmpeg"]["inputs"][0]["path"]
            == "rtsp://127.0.0.1:8554/desk"
        )
        assert self.state_store.get("desk").kind == "browser"

    def test_create_browser_camera_requires_authentication(self):
        self.app.jwt_token = None

        response = self.client.post(
            "/local_cameras/cameras",
            json={"name": "desk", "kind": "browser"},
        )

        assert response.status_code == 503
        assert "desk" not in self._config()["cameras"]
        assert self.state_store.get("desk") is None

    def test_create_browser_camera_rejects_a_conflicting_name(self):
        response = self.client.post(
            "/local_cameras/cameras",
            json={"name": "front_door", "kind": "browser"},
        )

        assert response.status_code == 409
        assert self.state_store.get("front_door") is None

    def test_create_device_camera_uses_probed_dimensions(self):
        device = VideoDevice(
            path="/dev/video0",
            name="USB Camera",
            available=True,
            readable=True,
            capture=True,
            width=640,
            height=480,
            fps=30.0,
            pixel_format="mjpeg",
            formats=["MJPG"],
        )

        with patch(f"{API}.probe_device", return_value=device):
            response = self.client.post(
                "/local_cameras/cameras",
                json={
                    "name": "desk",
                    "kind": "device",
                    "device": "/dev/video0",
                },
            )

        assert response.status_code == 200, response.text
        camera = response.json()["camera"]
        assert camera["kind"] == "device"
        assert camera["device"] == "/dev/video0"

        data = self._config()
        assert data["cameras"]["desk"]["detect"]["width"] == 640
        assert data["cameras"]["desk"]["detect"]["height"] == 480
        assert data["cameras"]["desk"]["detect"]["fps"] == 5
        stream = data["go2rtc"]["streams"]["desk"]
        assert "-i /dev/video0" in stream
        assert "-input_format mjpeg" in stream
        assert self.state_store.owned_device("/dev/video0") == "desk"

    def test_create_device_camera_rejects_an_owned_device(self):
        self.state_store.put(
            "other", LocalCameraState(kind="device", device="/dev/video0")
        )

        with patch(f"{API}.probe_device") as probe:
            response = self.client.post(
                "/local_cameras/cameras",
                json={
                    "name": "desk",
                    "kind": "device",
                    "device": "/dev/video0",
                },
            )

        assert response.status_code == 409
        assert "other" in response.json()["message"]
        assert probe.call_count == 0

    def test_publish_token_can_be_reissued_and_revoked(self):
        self._create_browser()

        issued = self.client.post("/local_cameras/cameras/desk/publish-token")
        assert issued.status_code == 200, issued.text
        old_token = issued.json()["device_token"]
        assert (
            validate_publish_token(old_token, self.app.jwt_token, camera="desk")
            is not None
        )

        revoked = self.client.delete("/local_cameras/cameras/desk/publish-token")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["camera"]["version"] == 2
        assert self.state_store.get("desk").version == 2
        assert (
            validate_publish_token(
                old_token, self.app.jwt_token, camera="desk", version=2
            )
            is None
        )

        fresh = self.client.post("/local_cameras/cameras/desk/publish-token")
        assert fresh.status_code == 200
        assert (
            validate_publish_token(
                fresh.json()["device_token"], self.app.jwt_token, camera="desk"
            )
            is not None
        )

    def test_publish_token_rejects_a_device_camera(self):
        self.state_store.put(
            "desk",
            LocalCameraState(kind="device", device="/dev/video0"),
        )

        response = self.client.post("/local_cameras/cameras/desk/publish-token")

        assert response.status_code == 409

    def test_delete_removes_config_stream_and_state(self):
        self._create_browser()

        response = self.client.delete("/local_cameras/cameras/desk")

        assert response.status_code == 200, response.text
        assert self.state_store.get("desk") is None
        data = self._config()
        assert "desk" not in data["cameras"]
        assert "desk" not in data["go2rtc"]["streams"]

    def test_delete_keeps_state_when_go2rtc_cannot_restart(self):
        self._create_browser()

        with patch(
            f"{API}.restart_go2rtc",
            side_effect=LocalCameraGo2rtcError("boom"),
        ):
            response = self.client.delete("/local_cameras/cameras/desk")

        assert response.status_code == 503
        assert self.state_store.get("desk") is not None
        assert "desk" not in self._config()["cameras"]

    def test_non_admin_is_forbidden(self):
        headers = {"remote-user": "viewer", "remote-role": "viewer"}

        create = self.client.post(
            "/local_cameras/cameras",
            json={"name": "desk", "kind": "browser"},
            headers=headers,
        )
        token = self.client.post(
            "/local_cameras/cameras/desk/publish-token", headers=headers
        )
        revoke = self.client.delete(
            "/local_cameras/cameras/desk/publish-token", headers=headers
        )
        delete = self.client.delete("/local_cameras/cameras/desk", headers=headers)

        for response in (create, token, revoke, delete):
            assert response.status_code == 403

    def test_create_rejects_an_incomplete_device_body(self):
        response = self.client.post(
            "/local_cameras/cameras",
            json={"name": "desk", "kind": "device"},
        )

        assert response.status_code == 422


class TestVideoDeviceSerialization(unittest.TestCase):
    def test_as_dict_keeps_the_documented_shape(self):
        device = VideoDevice(
            path="/dev/video0",
            name="Camera",
            available=True,
            readable=True,
            capture=True,
            width=640,
            height=480,
            fps=15.0,
            pixel_format="yuyv422",
            codec="rawvideo",
            formats=["YUYV"],
        )

        assert device.as_dict() == {
            "path": "/dev/video0",
            "name": "Camera",
            "available": True,
            "readable": True,
            "capture": True,
            "error": None,
            "width": 640,
            "height": 480,
            "fps": 15.0,
            "pixel_format": "yuyv422",
            "codec": "rawvideo",
            "formats": ["YUYV"],
        }


if __name__ == "__main__":
    unittest.main()
