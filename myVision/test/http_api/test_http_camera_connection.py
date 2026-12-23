"""Tests for camera connection source detection and credential masking."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.responses import JSONResponse

from myVision.local_camera.config import LocalCameraGo2rtcError, go2rtc_source
from myVision.local_camera.devices import LocalCameraDeviceError, VideoDevice
from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.models import Event, Recordings, ReviewSegment, User
from myVision.phone_camera.state import PhoneCameraState, PhoneCameraStateStore
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from myVision.util.local_video_loop import (
    infer_source_from_playlist,
    read_source_metadata,
    write_source_metadata,
)

CONNECTION = "myVision.api.camera_connection"
MANIFEST = "manifest.json"


def _camera(path: str, roles: list[str] | None = None, **extra) -> dict:
    camera = {
        "ffmpeg": {"inputs": [{"path": path, "roles": roles or ["detect"]}]},
        "detect": {"width": 1920, "height": 1080, "fps": 5},
        "webui_url": "https://viewer:webpass@camera.local/live",
        "onvif": {"host": "camera.local", "port": 8000},
    }
    camera.update(extra)
    return camera


class TestCameraConnection(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment, User])

        self.media_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.media_dir.cleanup)
        media = Path(self.media_dir.name)

        self.loop_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.loop_dir.cleanup)
        loop_root = Path(self.loop_dir.name)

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

        old_file_dir = loop_root / "old_file_cam"
        old_file_dir.mkdir()
        old_file_dir.joinpath("loop.ffconcat").write_text(
            "".join(
                [
                    "ffconcat version 1.0\n",
                    "file '/media/old/recording.mp4'\n",
                    "file 'gap.mkv'\n",
                    "file '/media/old/recording.mp4'\n",
                ]
            )
        )

        self.minimal_config["models"] = [
            {"devices": ["cpu"], "labelmap_path": "labelmap.txt"}
        ]
        self.minimal_config["go2rtc"] = {
            "streams": {
                "shared": (
                    "rtsp://streamuser:streampass@10.0.0.6:554/live"
                    "?password=streamsecret&channel=1"
                ),
                "exclusive": "rtsp://10.0.0.7:554/live",
                "device_stream": (
                    "exec:ffmpeg -f v4l2 -i /dev/video2 -c:v libx264 -f rtsp {output}"
                ),
                "phone_stream": "rtsp://streamuser:streampass@10.0.0.8:554/live",
                "browser_stream": None,
            }
        }
        self.minimal_config["cameras"] = {
            "direct": _camera(
                "rtsp://user:pass@10.0.0.5:554/live?password=secret&channel=1"
            ),
            "shared": _camera("rtsp://127.0.0.1:8554/shared"),
            "shared_two": _camera("rtsp://127.0.0.1:8554/shared"),
            "exclusive": _camera("rtsp://127.0.0.1:8554/exclusive"),
            "device": _camera("rtsp://127.0.0.1:8554/device_stream"),
            "phone": _camera("rtsp://127.0.0.1:8554/phone_stream"),
            "browser": _camera("rtsp://127.0.0.1:8554/browser_stream"),
            "file_cam": _camera(str(file_dir / "loop.ffconcat")),
            "directory_cam": _camera(str(directory_dir / "loop.ffconcat")),
            "old_file_cam": _camera(str(old_file_dir / "loop.ffconcat")),
            "custom": _camera("smtp://camera.example/live"),
        }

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

        managed = patch(
            f"{CONNECTION}.managed_loop_camera",
            side_effect=lambda path: Path(path).parent.name,
        )
        managed.start()
        self.addCleanup(managed.stop)

        online = patch(f"{CONNECTION}._online_cameras", return_value={"shared"})
        online.start()
        self.addCleanup(online.stop)

    def _detail(self, camera: str = "direct", raw: bool = False) -> dict:
        path = f"/cameras/{camera}/connection"
        if raw:
            path += "/raw"
        response = self.client.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    def test_network_direct_source(self):
        body = self._detail("direct")

        assert body["source_type"] == "network"
        assert body["go2rtc_stream"] is None
        assert body["inputs"][0]["editable"] is True
        assert body["capabilities"]["edit_source"] is True
        assert body["capabilities"]["requires_restart"] is False
        assert "user:pass" not in body["upstream"]
        assert "secret" not in body["upstream"]
        assert "*:*@" in body["upstream"]
        assert body["onvif_host"] == "camera.local"
        assert "webpass" not in body["webui_url"]

    def test_network_restream_source_is_exclusive(self):
        body = self._detail("exclusive")

        assert body["source_type"] == "network"
        assert body["go2rtc_stream"] == {
            "name": "exclusive",
            "source_type": "network",
            "source": ["rtsp://10.0.0.7:554/live"],
            "shared": False,
            "cameras": ["exclusive"],
            "editable": True,
        }
        assert body["inputs"][0]["restream"] is True
        assert body["inputs"][0]["editable"] is False
        assert body["capabilities"]["requires_restart"] is True

    def test_shared_restream_lists_references_and_disables_editing(self):
        body = self._detail("shared")

        assert body["go2rtc_stream"]["shared"] is True
        assert body["go2rtc_stream"]["editable"] is False
        assert body["go2rtc_stream"]["cameras"] == ["shared", "shared_two"]
        assert "streamsecret" not in body["go2rtc_stream"]["source"][0]
        assert body["status"]["online"] is True

    def test_local_video_file_and_directory_sources(self):
        file_body = self._detail("file_cam")
        directory_body = self._detail("directory_cam")

        assert file_body["source_type"] == "local_video_file"
        assert file_body["upstream"] == str(Path(self.media_dir.name) / "file.mp4")
        assert file_body["inputs"][0]["editable"] is False
        assert directory_body["source_type"] == "local_video_directory"
        assert directory_body["upstream"] == str(
            Path(self.media_dir.name) / "directory"
        )

    def test_old_local_video_metadata_is_inferred(self):
        assert self._detail("old_file_cam")["source_type"] == "local_video_file"
        assert self._detail("old_file_cam")["upstream"] == "/media/old/recording.mp4"

    def test_device_and_browser_sources(self):
        device = self._detail("device")
        browser = self._detail("browser")

        assert device["source_type"] == "device"
        assert device["upstream"] == "/dev/video2"
        assert device["go2rtc_stream"]["source_type"] == "device"
        assert device["go2rtc_stream"]["editable"] is False
        assert device["capabilities"]["edit_source"] is True

        assert browser["source_type"] == "browser"
        assert browser["go2rtc_stream"]["source_type"] == "browser"
        assert browser["capabilities"]["read_only"] is True
        assert browser["status"]["never_published"] is True

    def test_phone_source_status(self):
        body = self._detail("phone")

        assert body["source_type"] == "phone"
        assert body["status"]["last_publish_at"] == 123.0
        assert body["status"]["never_published"] is False
        assert body["status"]["paired"] is True
        assert body["status"]["pairing_active"] is False
        assert body["status"]["pairing_expires_at"] is None
        assert body["capabilities"]["read_only"] is True
        assert body["capabilities"]["manage_pairing"] is True
        assert "pairing-hash" not in json.dumps(body)

    def test_phone_pairing_active_status(self):
        self.phone_store.put(
            "phone",
            PhoneCameraState(
                pairing_code_hash="pairing-hash",
                pairing_expires_at=time.time() + 60,
                last_publish_at=123.0,
            ),
        )

        body = self._detail("phone")
        assert body["status"]["paired"] is False
        assert body["status"]["pairing_active"] is True
        assert body["status"]["pairing_expires_at"] is not None
        assert "pairing-hash" not in json.dumps(body)

    def test_browser_source_is_read_only(self):
        self.local_store.put(
            "browser",
            LocalCameraState(kind="browser", last_publish_at=456.0),
        )

        body = self._detail("browser")
        assert body["source_type"] == "browser"
        assert body["status"]["last_publish_at"] == 456.0
        assert body["status"]["never_published"] is False
        assert body["capabilities"]["read_only"] is True
        assert body["capabilities"]["manage_publish"] is True
        assert body["capabilities"]["edit_source"] is False

    def test_custom_source(self):
        body = self._detail("custom")

        assert body["source_type"] == "custom"
        assert body["capabilities"]["edit_source"] is False
        assert body["capabilities"]["read_only"] is True

    def test_raw_detail_requires_admin_and_is_not_cached(self):
        raw = self._detail("direct", raw=True)
        assert "user:pass" in raw["upstream"]
        assert "webpass" in raw["webui_url"]

        response = self.client.get("/cameras/direct/connection/raw")
        assert response.headers["cache-control"] == "no-store"

        denied = self.client.get(
            "/cameras/direct/connection/raw",
            headers={"remote-role": "viewer"},
        )
        assert denied.status_code == 403

        masked = self._detail("direct")
        assert "user:pass" not in masked["upstream"]

    def test_non_admin_cannot_read_connection(self):
        response = self.client.get(
            "/cameras/direct/connection",
            headers={"remote-role": "viewer"},
        )
        assert response.status_code == 403

    def test_read_only_sources_reject_edits(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            for camera in ("phone", "browser", "custom", "file_cam"):
                response = self._put(camera, {"source": "rtsp://10.0.0.9/live"})
                assert response.status_code == 409, camera
                payload = response.json()
                assert payload["code"] == "read_only_source", camera
                assert payload["success"] is False

        apply.assert_not_called()
        restart.assert_not_called()

    def test_non_admin_cannot_update_connection(self):
        response = self._put(
            "phone",
            {"source": "rtsp://10.0.0.9/live"},
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )
        assert response.status_code == 403

    def test_unknown_camera_returns_not_found(self):
        for path in (
            "/cameras/missing/connection",
            "/cameras/missing/connection/raw",
        ):
            response = self.client.get(path)
            assert response.status_code == 404, path
            assert response.json()["success"] is False

    def _put(self, camera: str, payload: dict, headers: dict | None = None):
        return self.client.put(
            f"/cameras/{camera}/connection",
            json=payload,
            headers=headers,
        )

    def test_update_exclusive_restream_source(self):
        source = "rtsp://user:newpass@10.0.0.8:554/live?token=abc"
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put("exclusive", {"source": source})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["applied"] is True
        assert body["restart_required"] is True
        assert body["go2rtc_restarted"] is True
        assert body["warnings"] == []
        apply.assert_called_once()
        model = apply.call_args.args[1]
        assert model.config_data == {"go2rtc": {"streams": {"exclusive": source}}}
        assert model.requires_restart == 0
        restart.assert_called_once()

    def test_update_direct_network_input(self):
        source = "rtsp://user:newpass@10.0.0.8:554/live?token=abc"
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put("direct", {"source": source})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["applied"] is True
        assert body["restart_required"] is False
        assert "go2rtc_restarted" not in body
        model = apply.call_args.args[1]
        assert (
            model.config_data["cameras"]["direct"]["ffmpeg"]["inputs"][0]["path"]
            == source
        )
        assert model.requires_restart == 0
        assert model.update_topic == "config/cameras/direct/ffmpeg"
        restart.assert_not_called()

    def test_update_rejects_a_shared_stream(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
        ):
            response = self._put("shared", {"source": "rtsp://10.0.0.8:554/live"})

        assert response.status_code == 409, response.text
        body = response.json()
        assert body["code"] == "shared_stream"
        assert body["cameras"] == ["shared", "shared_two"]
        apply.assert_not_called()
        restart.assert_not_called()

    def test_update_rejects_an_invalid_source(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}._probe_network_source") as probe,
        ):
            for source in ("", "ftp://camera/live", "rtsp:///live", "smtp://host/live"):
                response = self._put("direct", {"source": source})
                assert response.status_code == 400, source
                assert response.json()["code"] == "invalid_source", source

        apply.assert_not_called()
        probe.assert_not_called()

    def test_update_allows_a_confirmed_probe_failure(self):
        source = "rtsp://10.0.0.9:554/live"
        message = "Connection refused"
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}._probe_network_source", return_value=message),
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)

            first = self._put("direct", {"source": source})
            assert first.status_code == 400, first.text
            assert first.json()["code"] == "probe_failed"
            assert first.json()["can_confirm"] is True
            assert first.json()["message"] == message
            apply.assert_not_called()

            second = self._put(
                "direct",
                {"source": source, "confirm_probe_failure": True},
            )

        assert second.status_code == 200, second.text
        assert second.json()["warnings"] == [
            "The new source could not be probed. The camera may remain offline."
        ]
        apply.assert_called_once()

    def test_update_restores_masked_credentials(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put(
                "direct",
                {"source": "rtsp://*:*@10.0.0.6:554/live?password=*&channel=2"},
            )

        assert response.status_code == 200, response.text
        path = apply.call_args.args[1].config_data["cameras"]["direct"]["ffmpeg"][
            "inputs"
        ][0]["path"]
        assert path == "rtsp://user:pass@10.0.0.6:554/live?password=secret&channel=2"

    def test_update_is_a_no_op_for_the_same_source(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}._probe_network_source") as probe,
        ):
            response = self._put(
                "direct",
                {
                    "source": "rtsp://user:pass@10.0.0.5:554/live?password=secret&channel=1"
                },
            )

        assert response.status_code == 200, response.text
        assert response.json()["applied"] is False
        probe.assert_not_called()
        apply.assert_not_called()

    def test_update_clears_credentials_only_when_explicit(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put(
                "direct",
                {
                    "source": "rtsp://10.0.0.9:554/live?channel=3",
                    "clear_credential": True,
                },
            )

        assert response.status_code == 200, response.text
        path = apply.call_args.args[1].config_data["cameras"]["direct"]["ffmpeg"][
            "inputs"
        ][0]["path"]
        assert path == "rtsp://10.0.0.9:554/live?channel=3"

        with patch(f"{CONNECTION}.apply_config_set") as apply:
            response = self._put(
                "direct",
                {
                    "source": "rtsp://user:pass@10.0.0.9:554/live",
                    "clear_credential": True,
                },
            )

        assert response.status_code == 400, response.text
        apply.assert_not_called()

    def test_update_rolls_back_when_go2rtc_restart_fails(self):
        old_source = "rtsp://10.0.0.7:554/live"
        source = "rtsp://10.0.0.8:554/live"
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            restart.side_effect = [LocalCameraGo2rtcError("down"), None]
            response = self._put("exclusive", {"source": source})

        assert response.status_code == 503, response.text
        assert apply.call_count == 2
        assert apply.call_args_list[1].args[1].config_data == {
            "go2rtc": {"streams": {"exclusive": old_source}}
        }
        assert restart.call_count == 2

    def test_update_propagates_a_config_write_failure(self):
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
        ):
            apply.return_value = JSONResponse(
                {"success": False, "message": "invalid configuration"},
                status_code=400,
            )
            response = self._put("exclusive", {"source": "rtsp://10.0.0.8:554/live"})

        assert response.status_code == 400, response.text
        restart.assert_not_called()

    def test_update_requires_admin(self):
        response = self._put(
            "direct",
            {"source": "rtsp://10.0.0.8:554/live"},
            headers={"remote-role": "viewer"},
        )

        assert response.status_code == 403, response.text

    def test_update_logs_fields_without_credentials(self):
        source = "rtsp://user:secret@10.0.0.8:554/live?password=hidden"
        with (
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}._probe_network_source", return_value=None),
            self.assertLogs(CONNECTION, level="INFO") as captured,
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put("direct", {"source": source})

        assert response.status_code == 200
        output = "\n".join(captured.output)
        assert "camera=direct" in output
        assert "source_type=network" in output
        assert "fields=ffmpeg_input" in output
        assert "secret" not in output
        assert "hidden" not in output
        assert "rtsp://" not in output

    def test_device_update_logs_field_categories(self):
        with (
            patch(
                f"{CONNECTION}.probe_device",
                return_value=self._probed_device(),
            ),
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc"),
            self.assertLogs(CONNECTION, level="INFO") as captured,
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put("device", {"source": "/dev/video4"})

        assert response.status_code == 200
        output = "\n".join(captured.output)
        assert "camera=device" in output
        assert "source_type=device" in output
        assert "fields=go2rtc_source,detect" in output

    def _probed_device(self, path: str = "/dev/video4") -> VideoDevice:
        return VideoDevice(
            path=path,
            name="USB Camera",
            available=True,
            readable=True,
            capture=True,
            width=640,
            height=480,
            fps=30.0,
            pixel_format="mjpeg",
        )

    def test_update_device_source_updates_stream_and_detect(self):
        expected = go2rtc_source("/dev/video4", 640, 480, 10, "mjpeg")
        with (
            patch(
                f"{CONNECTION}.probe_device",
                return_value=self._probed_device(),
            ),
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            response = self._put("device", {"source": "/dev/video4"})

        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["applied"] is True
        assert payload["restart_required"] is True
        assert payload["go2rtc_restarted"] is True
        body = apply.call_args.args[1]
        assert body.config_data["go2rtc"]["streams"]["device_stream"] == expected
        detect = body.config_data["cameras"]["device"]["detect"]
        assert detect["width"] == 640
        assert detect["height"] == 480
        assert detect["fps"] == 5
        assert body.requires_restart == 0
        assert body.update_topic == "config/cameras/device/detect"
        restart.assert_called_once()
        assert self.local_store.get("device").device == "/dev/video4"

    def test_update_device_rejects_a_device_owned_by_another_camera(self):
        self.local_store.put(
            "other", LocalCameraState(kind="device", device="/dev/video4")
        )
        with (
            patch(f"{CONNECTION}.probe_device") as probe,
            patch(f"{CONNECTION}.apply_config_set") as apply,
        ):
            response = self._put("device", {"source": "/dev/video4"})

        assert response.status_code == 409
        assert response.json()["code"] == "device_in_use"
        assert "other" in response.json()["message"]
        probe.assert_not_called()
        apply.assert_not_called()

    def test_update_device_reports_a_device_that_disappeared(self):
        with (
            patch(
                f"{CONNECTION}.probe_device",
                side_effect=LocalCameraDeviceError(
                    "unknown_device", "/dev/video4 is no longer available"
                ),
            ),
            patch(f"{CONNECTION}.apply_config_set") as apply,
        ):
            response = self._put("device", {"source": "/dev/video4"})

        assert response.status_code == 400
        assert response.json()["code"] == "unknown_device"
        apply.assert_not_called()

    def test_update_device_rolls_back_when_go2rtc_restart_fails(self):
        old_source = self._detail("device")["go2rtc_stream"]["source"][0]
        with (
            patch(
                f"{CONNECTION}.probe_device",
                return_value=self._probed_device(),
            ),
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
        ):
            apply.return_value = JSONResponse({"success": True}, status_code=200)
            restart.side_effect = [LocalCameraGo2rtcError("down"), None]

            response = self._put("device", {"source": "/dev/video4"})

        assert response.status_code == 503
        assert apply.call_count == 2
        rollback = apply.call_args_list[1].args[1]
        assert rollback.config_data["go2rtc"]["streams"]["device_stream"] == old_source
        assert rollback.config_data["cameras"]["device"]["detect"]["width"] == 1920
        assert self.local_store.get("device").device == "/dev/video2"

    def test_update_device_is_a_no_op_for_the_same_source(self):
        old_source = self._detail("device")["go2rtc_stream"]["source"][0]
        with (
            patch(
                f"{CONNECTION}.probe_device",
                return_value=self._probed_device("/dev/video2"),
            ),
            patch(f"{CONNECTION}.go2rtc_source", return_value=old_source),
            patch(f"{CONNECTION}.apply_config_set") as apply,
            patch(f"{CONNECTION}.restart_go2rtc") as restart,
        ):
            response = self._put("device", {"source": "/dev/video2"})

        assert response.status_code == 200
        assert response.json()["applied"] is False
        apply.assert_not_called()
        restart.assert_not_called()


class TestLocalVideoSourceMetadata(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_metadata_round_trips(self):
        source = self.root / "clip.mp4"
        write_source_metadata(self.root, source, "file")

        metadata = read_source_metadata(self.root)
        assert metadata["source_path"] == str(source)
        assert metadata["source_type"] == "file"
        assert metadata["created_at"]

    def test_missing_and_corrupt_metadata_are_ignored(self):
        assert read_source_metadata(self.root) is None

        self.root.joinpath("source.json").write_text("{not json")
        assert read_source_metadata(self.root) is None

        self.root.joinpath("source.json").write_text(
            json.dumps({"version": 1, "source_path": "relative", "source_type": "file"})
        )
        assert read_source_metadata(self.root) is None

        self.root.joinpath("source.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "source_path": str(self.root / "clip.mp4"),
                    "source_type": "network",
                }
            )
        )
        assert read_source_metadata(self.root) is None

    def test_playlist_inference_ignores_gaps_and_duplicates(self):
        playlist = self.root / "loop.ffconcat"
        playlist.write_text(
            "ffconcat version 1.0\n"
            "file '/media/clip one.mp4'\n"
            "file 'gap.mkv'\n"
            "file '/media/clip one.mp4'\n"
        )

        metadata = infer_source_from_playlist(playlist)
        assert metadata == {
            "source_path": "/media/clip one.mp4",
            "source_type": "file",
            "created_at": None,
        }

    def test_playlist_inference_does_not_treat_directory_media_as_a_file(self):
        media = self.root / "media"
        media.mkdir()
        playlist = self.root / "loop.ffconcat"
        playlist.write_text(
            "ffconcat version 1.0\n"
            f"file '{media / 'clip.mp4'}'\n"
            f"file '{media / 'clip.mp4'}'\n"
        )

        assert infer_source_from_playlist(playlist) is None

    def test_playlist_inference_requires_one_source(self):
        playlist = self.root / "loop.ffconcat"
        playlist.write_text("ffconcat version 1.0\nfile '/a.mp4'\nfile '/b.mp4'\n")

        assert infer_source_from_playlist(playlist) is None


if __name__ == "__main__":
    unittest.main()
