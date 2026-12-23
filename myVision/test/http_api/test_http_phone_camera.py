"""Tests for the admin phone camera API."""

import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
from fastapi.testclient import TestClient
from joserfc.jwk import OctKey
from ruamel.yaml import YAML

from myVision.models import Event, Recordings, ReviewSegment, User
from myVision.phone_camera.config import PhoneCameraGo2rtcError
from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore
from myVision.phone_camera.tokens import validate_device_token
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestPhoneCameraApi(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, ReviewSegment, Recordings, User])

        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.config_path = os.path.join(self.tmp_dir.name, "config.yml")
        self.state_path = os.path.join(self.tmp_dir.name, "state.json")

        self.minimal_config = {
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
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }

        yaml = YAML()
        with open(self.config_path, "w") as f:
            yaml.dump(self.minimal_config, f)

        self.app = super().create_app()
        self.app.jwt_token = OctKey.import_key(b"0" * 32)
        self.app.state.phone_camera_state_store = PhoneCameraStateStore(self.state_path)

        config_patch = patch(
            "myVision.api.phone_camera.find_config_file",
            return_value=self.config_path,
        )
        config_patch.start()
        self.addCleanup(config_patch.stop)

        restart_patch = patch("myVision.api.phone_camera.restart_go2rtc")
        self.restart_go2rtc = restart_patch.start()
        self.addCleanup(restart_patch.stop)

        self.client = AuthTestClient(self.app)

        go2rtc_patch = patch(
            "myVision.api.phone_camera.requests.get",
            side_effect=requests.ConnectionError("go2rtc unavailable"),
        )
        go2rtc_patch.start()
        self.addCleanup(go2rtc_patch.stop)

    def _create(self, name: str = "phone"):
        return self.client.post("/phone_camera", json={"name": name})

    def _pair(self, code: str, camera: str = "phone"):
        with TestClient(self.app) as client:
            return client.post(
                "/phone_camera/pair",
                json={"camera": camera, "code": code},
            )

    def _config(self) -> dict:
        yaml = YAML(typ="safe")
        with open(self.config_path) as f:
            return yaml.load(f)

    def _write_config(self, data: dict) -> None:
        yaml = YAML()
        with open(self.config_path, "w") as f:
            yaml.dump(data, f)

    def _remove_runtime(self, camera: str, *, remove_camera: bool, remove_stream: bool):
        if remove_camera:
            self.app.frigate_config.cameras.pop(camera, None)

        if remove_stream:
            streams = getattr(self.app.frigate_config.go2rtc, "streams", None)
            if isinstance(streams, dict):
                streams.pop(camera, None)

    def test_create_writes_stream_camera_and_pairing(self):
        resp = self._create()

        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert len(body["pairing_code"]) == 12
        assert body["pairing_expires_at"] > 0
        assert body["camera"]["configured"] is True
        assert body["camera"]["paired"] is False
        assert "pairing_code_hash" not in body["camera"]
        assert body["pairing_url_status"] == "insecure"
        assert body["pairing_url"] is None
        assert body["pairing_url_options"]
        assert body["pairing_url_options"][0]["source"] == "request"
        assert body["pairing_url_options"][0]["url"].startswith(
            "http://testserver/phone-camera.html?"
        )
        assert body["pairing_url_options"][0]["secure"] is False
        assert body["pairing_url_options"][0]["usable"] is False

        config = self._config()
        assert config["go2rtc"]["streams"]["phone"] is None
        camera = config["cameras"]["phone"]
        assert camera["enabled"] is True
        assert camera["ffmpeg"]["inputs"] == [
            {
                "path": "rtsp://127.0.0.1:8554/phone",
                "input_args": "preset-rtsp-restream",
                "roles": ["detect", "record"],
            }
        ]
        assert camera["detect"] == {
            "enabled": True,
            "width": 1280,
            "height": 720,
            "fps": 5,
        }
        assert camera["record"] == {"enabled": True}
        assert camera["live"]["streams"] == {"Stream 1": "phone"}
        assert "phone" in self.app.frigate_config.cameras
        assert self.restart_go2rtc.called

    def test_pairing_response_uses_public_url(self):
        config = self._config()
        config["phone_camera"] = {
            "public_url": "https://nvr.example.com:8971/myvision/"
        }
        self._write_config(config)

        body = self._create().json()

        assert body["pairing_url_status"] == "ready"
        assert body["pairing_url"] == (
            "https://nvr.example.com:8971/myvision/phone-camera.html"
            f"?camera=phone&code={body['pairing_code']}"
        )
        option = body["pairing_url_options"][0]
        assert option["source"] == "public_url"
        assert option["url"] == body["pairing_url"]
        assert option["secure"] is True
        assert option["usable"] is True

    def test_pairing_response_uses_forwarded_external_address(self):
        client = AuthTestClient(self.app, base_url="http://127.0.0.1:5000")
        body = client.post(
            "/phone_camera",
            json={"name": "phone"},
            headers={
                "x-forwarded-host": "192.168.1.20:8971",
                "x-forwarded-proto": "https",
            },
        ).json()

        assert body["pairing_url_status"] == "ready"
        assert body["pairing_url"] == (
            "https://192.168.1.20:8971/phone-camera.html"
            f"?camera=phone&code={body['pairing_code']}"
        )
        option = body["pairing_url_options"][0]
        assert option["source"] == "request"
        assert option["secure"] is True
        assert option["usable"] is True

    def test_list_and_detail_never_expose_code_hash(self):
        create = self._create().json()

        listed = self.client.get("/phone_camera")
        assert listed.status_code == 200
        assert listed.json()["cameras"][0]["camera"] == "phone"

        detail = self.client.get("/phone_camera/phone")
        assert detail.status_code == 200
        assert detail.json()["pairing_active"] is True
        assert "pairing_code_hash" not in detail.json()
        assert detail.json()["pairing_expires_at"] == create["pairing_expires_at"]
        assert detail.json()["online"] is False
        assert detail.json()["never_published"] is True

    def test_status_reports_online_while_go2rtc_has_a_producer(self):
        self._create()
        store = self.app.state.phone_camera_state_store
        store.update(
            "phone",
            lambda current: current.__class__(
                version=current.version,
                pairing_code_hash=current.pairing_code_hash,
                pairing_expires_at=current.pairing_expires_at,
                pairing_used=current.pairing_used,
                last_publish_at=123.0,
            ),
        )

        response = MagicMock(status_code=200)
        response.json.return_value = {"phone": {"producers": [{"id": "producer"}]}}

        with patch("myVision.api.phone_camera.requests.get", return_value=response):
            listed = self.client.get("/phone_camera").json()["cameras"][0]
            detail = self.client.get("/phone_camera/phone").json()

        assert listed["online"] is True
        assert listed["last_publish_at"] == 123.0
        assert listed["never_published"] is False
        assert detail["online"] is True

    def test_status_reports_offline_without_a_producer(self):
        self._create()

        response = MagicMock(status_code=200)
        response.json.return_value = {"phone": {"producers": []}}

        with patch("myVision.api.phone_camera.requests.get", return_value=response):
            detail = self.client.get("/phone_camera/phone").json()

        assert detail["online"] is False

    def test_non_admin_is_forbidden(self):
        with TestClient(self.app) as client:
            resp = client.post(
                "/phone_camera",
                json={"name": "phone"},
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )
        assert resp.status_code == 403

    def test_invalid_name_is_rejected(self):
        resp = self.client.post("/phone_camera", json={"name": "bad name"})
        assert resp.status_code == 400
        assert not os.path.exists(self.state_path)

    def test_existing_camera_name_conflicts(self):
        resp = self._create("front_door")
        assert resp.status_code == 409

    def test_create_twice_conflicts(self):
        assert self._create().status_code == 200
        assert self._create().status_code == 409

    def test_create_reuses_empty_orphan_stream(self):
        config = self._config()
        config["go2rtc"] = {"streams": {"phone": ""}}
        self._write_config(config)

        resp = self._create()

        assert resp.status_code == 200
        assert resp.json()["camera"]["configured"] is True
        config = self._config()
        assert config["go2rtc"]["streams"]["phone"] is None
        assert config["cameras"]["phone"]["enabled"] is True
        assert self.app.state.phone_camera_state_store.get("phone") is not None
        self.restart_go2rtc.assert_called()

    def test_create_rejects_non_empty_orphan_stream(self):
        config = self._config()
        config["go2rtc"] = {
            "streams": {"phone": "rtsp://10.0.0.2:554/video"},
        }
        self._write_config(config)
        before = self._config()

        resp = self._create()

        assert resp.status_code == 409
        assert resp.json()["code"] == "phone_camera_conflict"
        assert self._config() == before
        assert self.app.state.phone_camera_state_store.get("phone") is None

    def test_list_marks_missing_stream_as_unconfigured(self):
        self._create()
        self._remove_runtime("phone", remove_camera=False, remove_stream=True)

        listed = self.client.get("/phone_camera").json()["cameras"][0]
        detail = self.client.get("/phone_camera/phone").json()

        assert listed["configured"] is False
        assert detail["configured"] is False

    def test_pairing_repairs_missing_camera(self):
        self._create()
        store = self.app.state.phone_camera_state_store
        store.update(
            "phone",
            lambda current: current.__class__(
                version=3,
                pairing_code_hash=current.pairing_code_hash,
                pairing_expires_at=current.pairing_expires_at,
                pairing_used=False,
                last_publish_at=123.0,
            ),
        )
        config = self._config()
        del config["cameras"]["phone"]
        self._write_config(config)
        self._remove_runtime("phone", remove_camera=True, remove_stream=False)
        self.restart_go2rtc.reset_mock()

        resp = self.client.post("/phone_camera/phone/pairing")

        assert resp.status_code == 200
        body = resp.json()
        assert body["camera"]["configured"] is True
        assert body["camera"]["version"] == 3
        assert body["camera"]["last_publish_at"] == 123.0
        config = self._config()
        assert "phone" in config["cameras"]
        assert config["go2rtc"]["streams"]["phone"] is None
        assert "phone" in self.app.frigate_config.cameras
        self.restart_go2rtc.assert_not_called()

    def test_pairing_rebuilds_missing_camera_and_stream(self):
        self._create()
        config = self._config()
        del config["cameras"]["phone"]
        del config["go2rtc"]["streams"]["phone"]
        self._write_config(config)
        self._remove_runtime("phone", remove_camera=True, remove_stream=True)
        self.restart_go2rtc.reset_mock()

        resp = self.client.post("/phone_camera/phone/pairing")

        assert resp.status_code == 200
        assert resp.json()["camera"]["configured"] is True
        config = self._config()
        assert "phone" in config["cameras"]
        assert config["go2rtc"]["streams"]["phone"] is None
        self.restart_go2rtc.assert_called_once()

    def test_pairing_rejects_non_phone_camera_conflict(self):
        self.app.state.phone_camera_state_store.put(
            "front_door",
            PhoneCameraState(),
        )
        before = self._config()

        resp = self.client.post("/phone_camera/front_door/pairing")

        assert resp.status_code == 409
        assert resp.json()["code"] == "phone_camera_conflict"
        assert self._config() == before
        assert "front_door" not in self._config().get("go2rtc", {}).get("streams", {})

    def test_pairing_restart_failure_restores_config(self):
        self._create()
        config = self._config()
        del config["cameras"]["phone"]
        del config["go2rtc"]["streams"]["phone"]
        self._write_config(config)
        before = self._config()
        self._remove_runtime("phone", remove_camera=True, remove_stream=True)
        self.restart_go2rtc.reset_mock()
        self.restart_go2rtc.side_effect = PhoneCameraGo2rtcError("failed")

        resp = self.client.post("/phone_camera/phone/pairing")

        assert resp.status_code == 503
        assert resp.json()["code"] == "phone_camera_repair_failed"
        assert self._config() == before
        assert self.app.state.phone_camera_state_store.get("phone") is not None
        assert self.client.get("/phone_camera/phone").json()["configured"] is False

    def test_pairing_restart_failure_keeps_concurrent_config_change(self):
        self._create()
        config = self._config()
        del config["cameras"]["phone"]
        del config["go2rtc"]["streams"]["phone"]
        self._write_config(config)
        self._remove_runtime("phone", remove_camera=True, remove_stream=True)
        self.restart_go2rtc.reset_mock()

        def fail_after_edit():
            config = self._config()
            config["cameras"]["front_door"]["enabled"] = False
            self._write_config(config)
            raise PhoneCameraGo2rtcError("failed")

        self.restart_go2rtc.side_effect = fail_after_edit
        resp = self.client.post("/phone_camera/phone/pairing")

        assert resp.status_code == 503
        assert resp.json()["code"] == "phone_camera_repair_failed"
        assert "rollback skipped" in resp.json()["message"].lower()
        config = self._config()
        assert config["cameras"]["front_door"]["enabled"] is False
        assert "phone" in config["cameras"]
        assert config["go2rtc"]["streams"]["phone"] is None
        assert self.app.state.phone_camera_state_store.get("phone") is not None
        assert self.client.get("/phone_camera/phone").json()["configured"] is False

    def test_pairing_restart_failure_reports_rollback_write_failure(self):
        self._create()
        config = self._config()
        del config["cameras"]["phone"]
        del config["go2rtc"]["streams"]["phone"]
        self._write_config(config)
        self._remove_runtime("phone", remove_camera=True, remove_stream=True)
        self.restart_go2rtc.reset_mock()
        self.restart_go2rtc.side_effect = PhoneCameraGo2rtcError("failed")

        with patch(
            "myVision.phone_camera.config._write_config_raw",
            side_effect=OSError("disk full"),
        ):
            resp = self.client.post("/phone_camera/phone/pairing")

        assert resp.status_code == 503
        assert resp.json()["code"] == "phone_camera_repair_failed"
        assert "roll back" in resp.json()["message"].lower()
        config = self._config()
        assert "phone" in config["cameras"]
        assert config["go2rtc"]["streams"]["phone"] is None
        assert self.client.get("/phone_camera/phone").json()["configured"] is False

    def test_unknown_camera_is_not_found(self):
        assert self.client.get("/phone_camera/missing").status_code == 404
        assert self.client.delete("/phone_camera/missing").status_code == 404
        assert self.client.post("/phone_camera/missing/revoke").status_code == 404
        assert self.client.post("/phone_camera/missing/pairing").status_code == 404

    def test_delete_removes_config_and_state(self):
        assert self._create().status_code == 200
        resp = self.client.delete("/phone_camera/phone")

        assert resp.status_code == 200
        config = self._config()
        assert "phone" not in config["cameras"]
        assert "phone" not in config["go2rtc"]["streams"]
        assert self.app.frigate_config.cameras.get("phone") is None
        assert self.app.state.phone_camera_state_store.get("phone") is None
        assert self.client.get("/phone_camera/phone").status_code == 404

    def test_restart_failure_rolls_back_create(self):
        self.restart_go2rtc.side_effect = PhoneCameraGo2rtcError("failed")

        resp = self._create()

        assert resp.status_code == 503
        config = self._config()
        assert "phone" not in config["cameras"]
        assert "phone" not in config["go2rtc"]["streams"]
        assert self.app.state.phone_camera_state_store.get("phone") is None

    def test_revoke_increments_version_and_clears_pairing(self):
        created = self._create().json()
        assert created["camera"]["version"] == 1
        self.restart_go2rtc.reset_mock()

        resp = self.client.post("/phone_camera/phone/revoke")

        assert resp.status_code == 200
        camera = resp.json()["camera"]
        assert camera["version"] == 2
        assert camera["paired"] is False
        assert camera["pairing_active"] is False
        assert camera["pairing_expires_at"] is None
        self.restart_go2rtc.assert_called()

    def test_revoke_reports_restart_failure_but_keeps_token_revoked(self):
        created = self._create().json()
        token = self._pair(created["pairing_code"]).json()["device_token"]
        self.restart_go2rtc.reset_mock()
        self.restart_go2rtc.side_effect = PhoneCameraGo2rtcError("failed")

        resp = self.client.post("/phone_camera/phone/revoke")

        assert resp.status_code == 503
        state = self.app.state.phone_camera_state_store.get("phone")
        assert state.version == 2
        assert (
            validate_device_token(
                token,
                self.app.jwt_token,
                camera="phone",
                version=2,
            )
            is None
        )

    def test_pairing_rotates_code_and_revokes_paired_token(self):
        first = self._create().json()["pairing_code"]
        second_resp = self.client.post("/phone_camera/phone/pairing")
        assert second_resp.status_code == 200
        second = second_resp.json()
        assert second["pairing_code"] != first
        assert second["camera"]["version"] == 1

        store = self.app.state.phone_camera_state_store
        store.update(
            "phone",
            lambda current: current.__class__(
                version=current.version,
                pairing_code_hash=current.pairing_code_hash,
                pairing_expires_at=current.pairing_expires_at,
                pairing_used=True,
                last_publish_at=current.last_publish_at,
            ),
        )

        third_resp = self.client.post("/phone_camera/phone/pairing")

        assert third_resp.status_code == 200
        assert third_resp.json()["camera"]["version"] == 2
        assert third_resp.json()["camera"]["paired"] is False

    def test_pair_is_public_under_global_admin(self):
        code = self._create().json()["pairing_code"]
        app = self.create_app(enforce_default_admin=True)
        app.jwt_token = self.app.jwt_token
        app.state.phone_camera_state_store = self.app.state.phone_camera_state_store

        with TestClient(app) as client:
            resp = client.post(
                "/phone_camera/pair",
                json={"camera": "phone", "code": code},
            )

        assert resp.status_code == 200
        assert resp.json()["camera"] == "phone"

    def test_pair_exchanges_code_for_scoped_token(self):
        code = self._create().json()["pairing_code"]

        resp = self._pair(code)

        assert resp.status_code == 200
        body = resp.json()
        assert body["camera"] == "phone"
        assert body["publish_path"] == "/api/go2rtc/webrtc?dst=phone"
        assert body["expires_at"] > time.time()

        claims = validate_device_token(
            body["device_token"],
            self.app.jwt_token,
            camera="phone",
            version=1,
        )
        assert claims is not None
        assert claims.camera == "phone"
        assert claims.version == 1

    def test_revoke_and_repair_rotate_device_token(self):
        created = self._create().json()
        first_token = self._pair(created["pairing_code"]).json()["device_token"]
        assert (
            validate_device_token(
                first_token,
                self.app.jwt_token,
                camera="phone",
                version=1,
            )
            is not None
        )

        revoked = self.client.post("/phone_camera/phone/revoke")
        assert revoked.status_code == 200
        assert revoked.json()["camera"]["version"] == 2
        assert (
            validate_device_token(
                first_token,
                self.app.jwt_token,
                camera="phone",
                version=2,
            )
            is None
        )

        code = self.client.post("/phone_camera/phone/pairing").json()["pairing_code"]
        second_token = self._pair(code).json()["device_token"]
        claims = validate_device_token(
            second_token,
            self.app.jwt_token,
            camera="phone",
            version=2,
        )
        assert claims is not None
        assert claims.version == 2

    def test_pair_code_is_single_use(self):
        code = self._create().json()["pairing_code"]
        assert self._pair(code).status_code == 200

        assert self._pair(code).status_code == 401

    def test_pair_rejects_wrong_and_expired_codes(self):
        code = self._create().json()["pairing_code"]
        assert self._pair("WRONGCODE123").status_code == 401

        store = self.app.state.phone_camera_state_store
        store.update(
            "phone",
            lambda current: current.__class__(
                version=current.version,
                pairing_code_hash=current.pairing_code_hash,
                pairing_expires_at=time.time() - 1,
                pairing_used=False,
                last_publish_at=current.last_publish_at,
            ),
        )

        assert self._pair(code).status_code == 401


if __name__ == "__main__":
    unittest.main()
