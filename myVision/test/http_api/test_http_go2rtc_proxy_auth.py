"""Tests for the /auth subrequest on nginx-proxied go2rtc live-stream paths."""

import os
import tempfile
import time
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient
from joserfc.jwk import OctKey

from myVision.api.auth import create_encoded_jwt
from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.local_camera.tokens import create_publish_token
from myVision.models import Event, Recordings, ReviewSegment, User
from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore
from myVision.phone_camera.tokens import create_device_token
from myVision.test.http_api.base_http_test import BaseTestHttp

_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
    "auth": {"roles": {"limited": ["front_door"]}},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        },
    },
}

# shape of the source in GHSA-93xj-hg88-ffg7, with the payload replaced
_AD_HOC_SRC = "ffmpeg:%23input%3D'-f''h264''-i''data:placeholder''-c''copy'"


class TestGo2rtcProxyAuth(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, ReviewSegment, Recordings, User])
        self.minimal_config = _CONFIG
        self.app = super().create_app()
        self.app.jwt_token = OctKey.import_key(b"0" * 32)
        self.app.user_sessions = {
            "admin": ("admin", None),
            "viewer": ("viewer", None),
            "limited": ("limited", None),
        }

        state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(state_dir.cleanup)
        self.state_store = PhoneCameraStateStore(
            os.path.join(state_dir.name, "state.json")
        )
        self.state_store.put("front_door", PhoneCameraState())
        self.app.state.phone_camera_state_store = self.state_store

        local_state_path = os.path.join(state_dir.name, "local_state.json")
        self.local_state_store = LocalCameraStateStore(local_state_path)
        self.local_state_store.put("front_door", LocalCameraState(kind="browser"))
        self.app.state.local_camera_state_store = self.local_state_store

        get_patch = patch(
            "myVision.api.auth.requests.get",
            side_effect=requests.ConnectionError("go2rtc unavailable"),
        )
        get_patch.start()
        self.addCleanup(get_patch.stop)

        publisher_patch = patch(
            "myVision.api.auth._local_camera_has_publisher", return_value=False
        )
        publisher_patch.start()
        self.addCleanup(publisher_patch.stop)

    def _auth(self, role: str, original_url: str):
        token = create_encoded_jwt(
            role, role, int(time.time()) + 3600, self.app.jwt_token
        )
        with TestClient(self.app) as client:
            return client.get(
                "/auth",
                headers={
                    "authorization": f"Bearer {token}",
                    "x-original-url": original_url,
                },
            )

    def _phone_auth(self, token: str, original_url: str):
        with TestClient(self.app) as client:
            return client.get(
                "/auth",
                headers={
                    "x-phone-camera-token": token,
                    "x-original-url": original_url,
                },
            )

    def _phone_token(self, camera: str = "front_door", version: int = 1):
        return create_device_token(
            self.app.jwt_token,
            camera,
            version,
        )

    def _local_auth(
        self,
        token: str,
        original_url: str,
        header: str = "x-local-camera-token",
    ):
        with TestClient(self.app) as client:
            return client.get(
                "/auth",
                headers={
                    header: token,
                    "x-original-url": original_url,
                },
            )

    def _local_token(self, camera: str = "front_door", version: int = 1):
        return create_publish_token(self.app.jwt_token, camera, version)

    def test_viewer_ad_hoc_mse_source_denied(self):
        resp = self._auth("viewer", f"/live/mse/api/ws?src={_AD_HOC_SRC}")
        assert resp.status_code == 403

    def test_viewer_ad_hoc_webrtc_sources_denied(self):
        for path in ("/live/webrtc/api/ws", "/api/go2rtc/webrtc"):
            resp = self._auth("viewer", f"{path}?src={_AD_HOC_SRC}")
            assert resp.status_code == 403, path

    def test_admin_ad_hoc_mse_source_denied(self):
        resp = self._auth("admin", f"/live/mse/api/ws?src={_AD_HOC_SRC}")
        assert resp.status_code == 403

    def test_viewer_camera_stream_allowed(self):
        resp = self._auth("viewer", "/live/mse/api/ws?src=front_door")
        assert resp.status_code == 202
        assert resp.headers["remote-role"] == "viewer"

    def test_admin_dst_publish_allowed(self):
        resp = self._auth("admin", "/api/go2rtc/webrtc?dst=front_door")
        assert resp.status_code == 202

    def test_restricted_viewer_dst_publish_denied(self):
        resp = self._auth("limited", "/api/go2rtc/webrtc?dst=front_door")
        assert resp.status_code == 403

    def test_no_token_dst_publish_denied(self):
        with TestClient(self.app) as client:
            resp = client.get(
                "/auth",
                headers={"x-original-url": "/api/go2rtc/webrtc?dst=front_door"},
            )
        assert resp.status_code == 401

    def test_restricted_viewer_src_stream_allowed(self):
        resp = self._auth("limited", "/api/go2rtc/webrtc?src=front_door")
        assert resp.status_code == 202

    def test_src_and_dst_are_handled_independently(self):
        src_resp = self._auth("limited", "/api/go2rtc/webrtc?src=front_door")
        dst_resp = self._auth("limited", "/api/go2rtc/webrtc?dst=front_door")
        phone_resp = self._phone_auth(
            self._phone_token(),
            "/api/go2rtc/webrtc?dst=front_door",
        )

        assert src_resp.status_code == 202
        assert dst_resp.status_code == 403
        assert phone_resp.status_code == 202

    def test_phone_publish_logs_camera_result_and_no_token(self):
        token = self._phone_token()
        with self.assertLogs("myVision.api.auth", level="INFO") as captured:
            resp = self._phone_auth(
                token,
                "/api/go2rtc/webrtc?dst=front_door",
            )
        output = "\n".join(captured.output)

        assert resp.status_code == 202
        assert "camera='front_door'" in output
        assert "result=allowed" in output
        assert token not in output

        invalid = self._phone_token(version=99)
        with self.assertLogs("myVision.api.auth", level="WARNING") as captured:
            resp = self._phone_auth(
                invalid,
                "/api/go2rtc/webrtc?dst=front_door",
            )
        output = "\n".join(captured.output)

        assert resp.status_code == 401
        assert "camera='front_door'" in output
        assert "result=invalid_token" in output
        assert invalid not in output

    def test_phone_token_publishes_to_its_camera(self):
        before = self.state_store.get("front_door").last_publish_at
        resp = self._phone_auth(
            self._phone_token(),
            "/api/go2rtc/webrtc?dst=front_door",
        )
        assert resp.status_code == 202
        assert resp.headers["remote-user"] == "phone"
        assert "remote-role" not in resp.headers
        assert self.state_store.get("front_door").last_publish_at > before

    def test_phone_token_rejects_wrong_camera(self):
        self.state_store.put("other_camera", PhoneCameraState())
        resp = self._phone_auth(
            self._phone_token(camera="other_camera"),
            "/api/go2rtc/webrtc?dst=front_door",
        )
        assert resp.status_code == 401

    def test_phone_token_rejects_stale_version(self):
        resp = self._phone_auth(
            self._phone_token(version=1),
            "/api/go2rtc/webrtc?dst=front_door",
        )
        assert resp.status_code == 202

        self.state_store.update(
            "front_door",
            lambda current: PhoneCameraState(
                version=2,
                pairing_code_hash=current.pairing_code_hash,
                pairing_expires_at=current.pairing_expires_at,
                pairing_used=current.pairing_used,
                last_publish_at=current.last_publish_at,
            ),
        )

        resp = self._phone_auth(
            self._phone_token(version=1),
            "/api/go2rtc/webrtc?dst=front_door",
        )
        assert resp.status_code == 401

    def test_phone_token_rejects_expired_token(self):
        token = create_device_token(
            self.app.jwt_token,
            "front_door",
            1,
            now=int(time.time()) - 60,
            expires_at=int(time.time()) - 1,
        )
        resp = self._phone_auth(token, "/api/go2rtc/webrtc?dst=front_door")
        assert resp.status_code == 401

    def test_phone_token_rejects_other_paths_and_ambiguous_dst(self):
        token = self._phone_token()
        for url in (
            "/api/go2rtc/webrtc",
            "/api/go2rtc/webrtc?dst=front_door&dst=front_door",
            "/live/mse/api/ws?dst=front_door",
            "/api/go2rtc/webrtc?src=front_door",
        ):
            resp = self._phone_auth(token, url)
            assert resp.status_code == 401, url

    def test_phone_token_rejects_unknown_camera_state(self):
        resp = self._phone_auth(
            self._phone_token(camera="front_door"),
            "/api/go2rtc/webrtc?dst=front_door",
        )
        assert resp.status_code == 202

        self.state_store.delete("front_door")

        resp = self._phone_auth(
            self._phone_token(camera="front_door"),
            "/api/go2rtc/webrtc?dst=front_door",
        )
        assert resp.status_code == 401

    def test_phone_token_rejects_normal_user_jwt(self):
        token = create_encoded_jwt(
            "admin",
            "admin",
            int(time.time()) + 3600,
            self.app.jwt_token,
        )
        resp = self._phone_auth(token, "/api/go2rtc/webrtc?dst=front_door")
        assert resp.status_code == 401

    def test_local_token_publishes_to_its_camera(self):
        before = self.local_state_store.get("front_door").last_publish_at
        resp = self._local_auth(
            self._local_token(),
            "/api/go2rtc/webrtc?dst=front_door",
        )

        assert resp.status_code == 202
        assert resp.headers["remote-user"] == "local_camera"
        assert "remote-role" not in resp.headers
        assert self.local_state_store.get("front_door").last_publish_at > before

    def test_local_token_publishes_through_the_phone_header(self):
        resp = self._local_auth(
            self._local_token(),
            "/api/go2rtc/webrtc?dst=front_door",
            header="x-phone-camera-token",
        )

        assert resp.status_code == 202
        assert resp.headers["remote-user"] == "local_camera"

    def test_local_header_rejects_a_phone_token(self):
        resp = self._local_auth(
            self._phone_token(),
            "/api/go2rtc/webrtc?dst=front_door",
        )

        assert resp.status_code == 401

    def test_local_token_rejects_wrong_camera_and_version(self):
        self.local_state_store.put("other_camera", LocalCameraState(kind="browser"))

        assert (
            self._local_auth(
                self._local_token(camera="other_camera"),
                "/api/go2rtc/webrtc?dst=front_door",
            ).status_code
            == 401
        )

        self.local_state_store.increment_version("front_door")

        assert (
            self._local_auth(
                self._local_token(version=1),
                "/api/go2rtc/webrtc?dst=front_door",
            ).status_code
            == 401
        )

    def test_local_browser_publish_rejects_an_active_publisher(self):
        before = self.local_state_store.get("front_door").last_publish_at

        with patch("myVision.api.auth._local_camera_has_publisher", return_value=True):
            resp = self._local_auth(
                self._local_token(),
                "/api/go2rtc/webrtc?dst=front_door",
            )

        assert resp.status_code == 403
        assert "already publishing" in resp.text
        assert self.local_state_store.get("front_door").last_publish_at == before

    def test_local_browser_publish_fails_closed_when_go2rtc_is_unavailable(self):
        with patch("myVision.api.auth._local_camera_has_publisher", return_value=None):
            resp = self._local_auth(
                self._local_token(),
                "/api/go2rtc/webrtc?dst=front_door",
            )

        assert resp.status_code == 503

    def test_local_device_publish_skips_the_publisher_check(self):
        self.local_state_store.put(
            "front_door", LocalCameraState(kind="device", device="/dev/video0")
        )
        token = create_publish_token(self.app.jwt_token, "front_door", 1, kind="device")

        with patch(
            "myVision.api.auth._local_camera_has_publisher",
            side_effect=AssertionError("device cameras must not be checked"),
        ):
            resp = self._local_auth(token, "/api/go2rtc/webrtc?dst=front_door")

        assert resp.status_code == 202

    def test_local_token_rejects_a_kind_mismatch(self):
        self.local_state_store.put(
            "front_door", LocalCameraState(kind="device", device="/dev/video0")
        )

        resp = self._local_auth(
            self._local_token(),
            "/api/go2rtc/webrtc?dst=front_door",
        )

        assert resp.status_code == 401

    def test_local_token_rejects_other_paths(self):
        token = self._local_token()
        for url in (
            "/api/go2rtc/webrtc",
            "/live/mse/api/ws?dst=front_door",
            "/api/go2rtc/webrtc?src=front_door",
        ):
            resp = self._local_auth(token, url)
            assert resp.status_code == 401, url
