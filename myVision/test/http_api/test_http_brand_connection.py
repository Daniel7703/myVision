"""Tests for the brand branch of the camera connection details and updates."""

import copy
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ruamel.yaml

from myVision.brand_camera.errors import BrandCameraError, BrandCameraFailure
from myVision.brand_camera.providers.base import BrandStream
from myVision.brand_camera.state import BrandCameraBinding, BrandCameraStateStore
from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.local_camera.config import LocalCameraGo2rtcError
from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.models import Event, Recordings, ReviewSegment, User
from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.local_video_loop import write_source_metadata

CONNECTION = "myVision.api.camera_connection"
MANIFEST = "manifest.json"
VIEWER = {"remote-user": "viewer", "remote-role": "viewer"}

USERNAME = "brand-operator"
PASSWORD = "s3cr3t-pass"
HOST = "10.0.0.9"
SOURCE = f"rtsp://{USERNAME}:{PASSWORD}@{HOST}:554/h264Preview_01_main"
SHARED_SOURCE = f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.10:554/h264Preview_01_main"
OFFICE_SOURCE = f"rtsp://{USERNAME}:{PASSWORD}@10.0.0.11:554/h264Preview_02_main"


def _camera(path: str, roles: list[str] | None = None, **extra) -> dict:
    camera = {
        "ffmpeg": {"inputs": [{"path": path, "roles": roles or ["detect"]}]},
        "detect": {"width": 1920, "height": 1080, "fps": 5},
    }
    camera.update(extra)
    return camera


def _brand_camera(name: str) -> dict:
    return {
        "enabled": True,
        "ffmpeg": {
            "inputs": [
                {
                    "path": f"rtsp://127.0.0.1:8554/{name}",
                    "input_args": "preset-rtsp-restream",
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {"enabled": True, "width": 2560, "height": 1440, "fps": 5},
        "record": {"enabled": True},
        "live": {"streams": {"Stream 1": name}},
    }


BASE_CONFIG = {
    "mqtt": {"host": "mqtt"},
    "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
    "cameras": {
        "desk": _brand_camera("desk"),
        "shared_brand": _brand_camera("shared_brand"),
        "shared_brand_copy": _brand_camera("shared_brand"),
        "direct": _camera(
            "rtsp://user:pass@10.0.0.5:554/live?password=secret&channel=1"
        ),
        "exclusive": _camera("rtsp://127.0.0.1:8554/exclusive"),
        "device": _camera("rtsp://127.0.0.1:8554/device_stream"),
        "phone": _camera("rtsp://127.0.0.1:8554/phone_stream"),
        "browser": _camera("rtsp://127.0.0.1:8554/browser_stream"),
        "file_cam": _camera("file_cam/loop.ffconcat"),
        "directory_cam": _camera("directory_cam/loop.ffconcat"),
        "custom": _camera("smtp://camera.example/live"),
    },
    "go2rtc": {
        "streams": {
            "desk": SOURCE,
            "shared_brand": SHARED_SOURCE,
            "exclusive": "rtsp://10.0.0.7:554/live",
            "device_stream": "exec:ffmpeg -f v4l2 -i /dev/video2 -c:v libx264 -f rtsp {output}",
            "phone_stream": "rtsp://streamuser:streampass@10.0.0.8:554/live",
            "browser_stream": None,
        }
    },
    "brand_cameras": {
        "accounts": {
            "home": {
                "provider": "reolink",
                "host": HOST,
                "username": USERNAME,
                "password": PASSWORD,
            },
            "office": {
                "provider": "reolink",
                "host": "10.0.0.11",
                "username": USERNAME,
                "password": PASSWORD,
            },
        }
    },
}


class _StubAdapter:
    """Adapter that answers from the test instead of from a device."""

    provider_id = "reolink"

    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self.errors: dict[tuple[str, str], BrandCameraError] = {}
        self.sources = {
            ("home", "0"): SOURCE,
            ("home", "1"): SHARED_SOURCE,
            ("office", "0"): OFFICE_SOURCE,
            ("office", "1"): OFFICE_SOURCE,
        }

    def resolve_stream(self, account, device_id: str) -> BrandStream:
        self.calls.append((account.account_id, device_id))
        error = self.errors.get((account.account_id, device_id))

        if error is not None:
            raise error

        source = self.sources.get((account.account_id, device_id))

        if source is None:
            raise BrandCameraError(
                BrandCameraFailure.constraint_unmet,
                f"Device '{device_id}' is not in account '{account.account_id}'",
            )

        return BrandStream(
            source=source,
            device_id=device_id,
            device_name=f"{account.account_id} {device_id}",
            codec="h264",
            width=2560,
            height=1440,
        )


class TestBrandCameraConnection(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, User])

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = os.path.join(self.directory.name, "config.yml")
        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)
        media = Path(self.media_dir.name)
        loop_root = Path(self.directory.name)

        file_dir = loop_root / "file_cam"
        file_dir.mkdir()
        file_dir.joinpath("loop.ffconcat").write_text("ffconcat version 1.0\n")
        write_source_metadata(file_dir, media / "file.mp4", "file")

        directory_dir = loop_root / "directory_cam"
        directory_dir.mkdir()
        directory_dir.joinpath("loop.ffconcat").write_text("ffconcat version 1.0\n")
        (directory_dir / MANIFEST).write_text(
            json.dumps(
                {
                    "version": 1,
                    "source_type": "directory",
                    "source_path": str(media / "directory"),
                    "target": {"width": 1920, "height": 1080, "fps": 5},
                    "files": [],
                }
            )
        )

        config = copy.deepcopy(BASE_CONFIG)
        config["cameras"]["file_cam"]["ffmpeg"]["inputs"][0]["path"] = str(
            file_dir / "loop.ffconcat"
        )
        config["cameras"]["directory_cam"]["ffmpeg"]["inputs"][0]["path"] = str(
            directory_dir / "loop.ffconcat"
        )
        self.minimal_config = config
        self._write_config(config)
        self.original_raw = self._raw()

        self.app = super().create_app()
        self.client = AuthTestClient(self.app)

        state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(state_dir.cleanup)

        self.local_store = LocalCameraStateStore(
            os.path.join(state_dir.name, "local.json")
        )
        self.local_store.put(
            "device", LocalCameraState(kind="device", device="/dev/video2")
        )
        self.local_store.put("browser", LocalCameraState(kind="browser"))
        self.app.state.local_camera_state_store = self.local_store

        self.phone_store = PhoneCameraStateStore(
            os.path.join(state_dir.name, "phone.json")
        )
        self.phone_store.put(
            "phone",
            PhoneCameraState(
                pairing_code_hash="pairing-hash",
                pairing_used=True,
                last_publish_at=123.0,
            ),
        )
        self.app.state.phone_camera_state_store = self.phone_store

        self.state = BrandCameraStateStore(os.path.join(state_dir.name, "brand.json"))
        self._bind("desk", "home", "0", "desk")
        self._bind("shared_brand", "home", "1", "shared_brand")
        self.app.state.brand_camera_state_store = self.state

        self.adapter = _StubAdapter()
        self.restarts: list[str] = []
        self.restart_error: Exception | None = None

        patches = [
            patch(f"{CONNECTION}._online_cameras", return_value={"desk"}),
            patch(
                f"{CONNECTION}.managed_loop_camera",
                side_effect=lambda path: Path(path).parent.name,
            ),
            patch("myVision.api.app.find_config_file", return_value=self.config_path),
            patch(
                "myVision.api.config_write.swap_runtime_config",
                side_effect=self._swap,
            ),
            patch("myVision.api.app.sync_transcode_streams", return_value=True),
            patch(
                "myVision.brand_camera.config.get_adapter", return_value=self.adapter
            ),
            patch(
                "myVision.brand_camera.config.restart_go2rtc", side_effect=self._restart
            ),
        ]

        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    # helpers

    def _swap(self, app, config) -> None:
        app.frigate_config = config

    def _restart(self) -> None:
        self.restarts.append("restart")

        if self.restart_error is not None:
            raise self.restart_error

    def _write_config(self, data) -> None:
        with open(self.config_path, "w") as handle:
            ruamel.yaml.YAML().dump(data, handle)

    def _yaml(self) -> dict:
        with open(self.config_path) as handle:
            return ruamel.yaml.YAML(typ="safe").load(handle)

    def _raw(self) -> str:
        with open(self.config_path) as handle:
            return handle.read()

    def _bind(self, camera: str, account: str, device_id: str, stream_name: str):
        binding = BrandCameraBinding(
            camera=camera,
            provider="reolink",
            account=account,
            device_id=device_id,
            device_name=f"{account} {device_id}",
            stream_name=stream_name,
            created_at=1.0,
            updated_at=1.0,
        )
        self.state.put(binding)

        return binding

    def _detail(self, camera: str, raw: bool = False) -> dict:
        path = f"/cameras/{camera}/connection"
        if raw:
            path += "/raw"

        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)

        return response.json()

    def _put(self, camera: str, payload: dict, headers: dict | None = None):
        return self.client.put(
            f"/cameras/{camera}/connection", json=payload, headers=headers
        )

    def _records(self) -> list[logging.LogRecord]:
        records: list[logging.LogRecord] = []
        handler = logging.Handler()
        handler.emit = records.append
        root = logging.getLogger()
        previous = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(handler)
        self.addCleanup(root.removeHandler, handler)
        self.addCleanup(root.setLevel, previous)

        return records

    @staticmethod
    def _logged(records: list[logging.LogRecord]) -> str:
        return "\n".join(record.getMessage() for record in records)

    # source detection

    def test_brand_source_reports_provider_account_device_and_stream(self):
        body = self._detail("desk")

        self.assertEqual(body["source_type"], "brand")
        self.assertIsNone(body["upstream"])
        self.assertEqual(body["brand"]["provider"], "reolink")
        self.assertEqual(body["brand"]["provider_name"], "Reolink")
        self.assertEqual(body["brand"]["account"], "home")
        self.assertEqual(body["brand"]["device_id"], "0")
        self.assertEqual(body["brand"]["device_name"], "home 0")
        self.assertEqual(body["brand"]["stream_name"], "desk")
        self.assertIsNone(body["brand"]["last_error"])

        self.assertEqual(body["inputs"][0]["path"], "rtsp://127.0.0.1:8554/desk")
        self.assertEqual(sorted(body["inputs"][0]["roles"]), ["detect", "record"])
        self.assertTrue(body["inputs"][0]["restream"])
        self.assertEqual(body["inputs"][0]["restream_name"], "desk")

        stream = body["go2rtc_stream"]
        self.assertEqual(stream["name"], "desk")
        self.assertEqual(stream["source_type"], "brand")
        self.assertFalse(stream["shared"])
        self.assertEqual(stream["cameras"], ["desk"])
        self.assertFalse(stream["editable"])

    def test_brand_capabilities_allow_binding_only(self):
        capabilities = self._detail("desk")["capabilities"]

        self.assertEqual(
            capabilities,
            {
                "edit_source": False,
                "edit_binding": True,
                "read_only": False,
                "credentials": True,
                "clear_credential": False,
                "manage_pairing": False,
                "manage_publish": False,
                "requires_restart": True,
            },
        )

    def test_a_shared_brand_stream_cannot_be_rebound_from_one_camera(self):
        body = self._detail("shared_brand")

        self.assertEqual(body["source_type"], "brand")
        self.assertTrue(body["go2rtc_stream"]["shared"])
        self.assertEqual(
            body["go2rtc_stream"]["cameras"], ["shared_brand", "shared_brand_copy"]
        )
        self.assertFalse(body["capabilities"]["edit_binding"])

    def test_a_camera_without_brand_state_keeps_its_inferred_source(self):
        body = self._detail("shared_brand_copy")

        self.assertEqual(body["source_type"], "network")
        self.assertIsNone(body["brand"])
        self.assertEqual(body["go2rtc_stream"]["source_type"], "network")
        self.assertEqual(
            body["go2rtc_stream"]["source"],
            ["rtsp://*:*@10.0.0.10:554/h264Preview_01_main"],
        )
        self.assertTrue(body["capabilities"]["edit_source"])

    def test_other_source_types_are_unaffected(self):
        expected = {
            "direct": "network",
            "exclusive": "network",
            "device": "device",
            "phone": "phone",
            "browser": "browser",
            "file_cam": "local_video_file",
            "directory_cam": "local_video_directory",
            "custom": "custom",
        }

        for camera, source_type in expected.items():
            with self.subTest(camera=camera):
                body = self._detail(camera)
                self.assertEqual(body["source_type"], source_type)
                self.assertIsNone(body["brand"])

        self.assertEqual(self._detail("direct")["inputs"][0]["editable"], True)
        self.assertEqual(
            self._detail("exclusive")["go2rtc_stream"]["name"], "exclusive"
        )
        self.assertEqual(self._detail("device")["upstream"], "/dev/video2")
        self.assertEqual(self._detail("phone")["status"]["last_publish_at"], 123.0)
        self.assertTrue(self._detail("browser")["capabilities"]["read_only"])
        self.assertEqual(
            self._detail("file_cam")["upstream"],
            str(Path(self.media_dir.name) / "file.mp4"),
        )
        self.assertEqual(
            self._detail("directory_cam")["upstream"],
            str(Path(self.media_dir.name) / "directory"),
        )
        self.assertEqual(
            self._detail("custom")["upstream"], "smtp://camera.example/live"
        )

    # credentials

    def test_brand_credentials_are_masked_by_default(self):
        body = self._detail("desk")

        self.assertEqual(
            body["brand"]["credentials"],
            {
                "host": REDACTED_CREDENTIAL_SENTINEL,
                "username": REDACTED_CREDENTIAL_SENTINEL,
                "password": REDACTED_CREDENTIAL_SENTINEL,
            },
        )
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertNotIn(USERNAME, json.dumps(body))
        self.assertNotIn(PASSWORD, json.dumps(body["go2rtc_stream"]))
        self.assertNotIn(USERNAME, json.dumps(body["go2rtc_stream"]))

    def test_raw_reveal_is_admin_only_and_not_cached(self):
        response = self.client.get("/cameras/desk/connection/raw")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        raw = response.json()
        self.assertEqual(raw["brand"]["credentials"]["password"], PASSWORD)
        self.assertEqual(raw["go2rtc_stream"]["source"], [SOURCE])

        denied = self.client.get("/cameras/desk/connection/raw", headers=VIEWER)
        self.assertEqual(denied.status_code, 403)

    def test_non_admin_cannot_read_or_update_a_brand_connection(self):
        self.assertEqual(
            self.client.get("/cameras/desk/connection", headers=VIEWER).status_code, 403
        )
        self.assertEqual(
            self._put(
                "desk", {"account": "office", "device_id": "0"}, VIEWER
            ).status_code,
            403,
        )
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.get("desk").account, "home")

    # binding updates

    def test_binding_change_rebinds_and_keeps_the_input_roles(self):
        response = self._put("desk", {"account": "office", "device_id": "1"})

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body["success"])
        self.assertTrue(body["applied"])
        self.assertTrue(body["restart_required"])
        self.assertTrue(body["go2rtc_restarted"])
        self.assertEqual(body["camera"]["brand"]["account"], "office")
        self.assertEqual(body["camera"]["brand"]["device_id"], "1")
        self.assertEqual(body["camera"]["brand"]["device_name"], "office 1")
        self.assertEqual(
            sorted(body["camera"]["inputs"][0]["roles"]), ["detect", "record"]
        )
        self.assertEqual(
            body["camera"]["inputs"][0]["path"], "rtsp://127.0.0.1:8554/desk"
        )

        self.assertEqual(self._yaml()["go2rtc"]["streams"]["desk"], OFFICE_SOURCE)
        self.assertEqual(self.state.get("desk").account, "office")
        self.assertEqual(self.restarts, ["restart"])
        self.assertNotIn(PASSWORD, json.dumps(body))
        self.assertNotIn(USERNAME, json.dumps(body))

    def test_binding_change_refuses_a_submitted_source(self):
        response = self._put(
            "desk",
            {"source": "rtsp://10.0.0.99/live", "account": "office", "device_id": "0"},
        )

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["code"], "read_only_source")
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.restarts, [])

    def test_binding_change_requires_an_account_and_a_device(self):
        for payload in ({}, {"account": "office"}, {"device_id": "0"}):
            with self.subTest(payload=payload):
                response = self._put("desk", payload)

                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(response.json()["code"], "invalid_request")

        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.adapter.calls, [])

    def test_binding_change_refuses_an_unknown_account(self):
        response = self._put("desk", {"account": "missing", "device_id": "0"})

        self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual(response.json()["code"], "unknown_account")
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.state.get("desk").device_id, "0")
        self.assertEqual(self.restarts, [])

    def test_binding_change_refuses_a_device_outside_the_account(self):
        response = self._put("desk", {"account": "office", "device_id": "9"})

        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["code"], "constraint_unmet")
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.state.get("desk").last_error_code, "constraint_unmet")
        self.assertEqual(self.restarts, [])

    def test_binding_change_refuses_invalid_credentials(self):
        self.adapter.errors[("office", "0")] = BrandCameraError(
            BrandCameraFailure.authentication_failed,
            "The Reolink device rejected the account credentials",
        )

        response = self._put("desk", {"account": "office", "device_id": "0"})

        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["code"], "authentication_failed")
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(
            self.state.get("desk").last_error_code, "authentication_failed"
        )

    def test_binding_change_refuses_a_shared_stream(self):
        response = self._put("shared_brand", {"account": "office", "device_id": "0"})

        self.assertEqual(response.status_code, 409, response.text)
        body = response.json()
        self.assertEqual(body["code"], "shared_stream")
        self.assertEqual(body["cameras"], ["shared_brand", "shared_brand_copy"])
        self.assertEqual(self._raw(), self.original_raw)
        self.assertEqual(self.state.get("shared_brand").account, "home")
        self.assertEqual(self.restarts, [])

    def test_binding_change_rolls_back_when_go2rtc_cannot_restart(self):
        self.restart_error = LocalCameraGo2rtcError("go2rtc is not reachable")

        response = self._put("desk", {"account": "office", "device_id": "0"})

        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()["code"], "go2rtc_restart_failed")
        self.assertEqual(self._yaml()["go2rtc"]["streams"]["desk"], SOURCE)
        self.assertEqual(self.state.get("desk").account, "home")
        self.assertEqual(self.state.get("desk").device_id, "0")
        self.assertEqual(
            self._yaml()["cameras"]["desk"]["ffmpeg"]["inputs"][0]["roles"],
            ["detect", "record"],
        )

    def test_connection_logs_record_only_camera_source_type_and_fields(self):
        records = self._records()

        self.assertEqual(
            self._put("desk", {"account": "office", "device_id": "0"}).status_code, 200
        )
        self.adapter.errors[("office", "1")] = BrandCameraError(
            BrandCameraFailure.authentication_failed,
            f"The Reolink device rejected {USERNAME} for {OFFICE_SOURCE}",
        )
        refused = self._put("desk", {"account": "office", "device_id": "1"})

        self.assertEqual(refused.status_code, 400, refused.text)
        logged = self._logged(records)
        self.assertIn("camera=desk", logged)
        self.assertIn("source_type=brand", logged)
        self.assertIn("fields=go2rtc_source,brand_binding", logged)
        self.assertNotIn(PASSWORD, logged)
        self.assertNotIn(USERNAME, logged)
        self.assertNotIn(HOST, logged)
        self.assertNotIn(OFFICE_SOURCE, logged)


if __name__ == "__main__":
    unittest.main(verbosity=2)
