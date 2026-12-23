"""Tests for server device local camera configuration writes."""

import os
import tempfile
import unittest
from unittest.mock import patch

from ruamel.yaml import YAML

from myVision.local_camera.config import (
    LocalCameraConfigError,
    LocalCameraDeviceInUse,
    LocalCameraExists,
    add_browser_camera,
    add_device_camera,
    go2rtc_source,
    remove_local_camera,
    update_device_camera,
)
from myVision.local_camera.state import LocalCameraState, LocalCameraStateStore
from myVision.util.builtin import ConfigUpdateError

MINIMAL_CONFIG = {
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


class TestGo2rtcSource(unittest.TestCase):
    def test_builds_a_controlled_v4l2_command(self):
        source = go2rtc_source("/dev/video0", 1920, 1080, 30.0, "mjpeg")

        assert source.startswith("exec:ffmpeg ")
        assert "-f v4l2" in source
        assert "-input_format mjpeg" in source
        assert "-video_size 1920x1080" in source
        assert "-framerate 10" in source
        assert "-i /dev/video0" in source
        assert "-c:v libx264" in source
        assert source.endswith("-f rtsp {output}")

    def test_omits_unknown_pixel_formats(self):
        source = go2rtc_source("/dev/video0", 640, 480, 15.0, "not a format")

        assert "-input_format" not in source

    def test_rejects_arbitrary_device_paths(self):
        for device in (
            "/etc/passwd",
            "/dev/video0; rm -rf /",
            "/dev/video0/../../etc/passwd",
            "rtsp://10.0.0.1/live",
            "",
        ):
            with self.subTest(device=device):
                with self.assertRaises(LocalCameraConfigError):
                    go2rtc_source(device, 640, 480, 15.0)


class TestLocalCameraConfig(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config_path = os.path.join(self.directory.name, "config.yml")
        self.state = LocalCameraStateStore(
            os.path.join(self.directory.name, "state.json")
        )

        yaml = YAML()
        with open(self.config_path, "w") as handle:
            yaml.dump(MINIMAL_CONFIG, handle)

    def _raw(self) -> str:
        with open(self.config_path) as handle:
            return handle.read()

    def _create(self, name: str = "desk", device: str = "/dev/video0"):
        return add_device_camera(
            self.config_path,
            name,
            device,
            1920,
            1080,
            30.0,
            "mjpeg",
            self.state,
        )

    def test_create_writes_stream_and_camera(self):
        config = self._create()

        assert "desk" in config.cameras
        camera = config.cameras["desk"]
        assert camera.detect.width == 1920
        assert camera.detect.height == 1080
        assert camera.detect.fps == 5
        assert camera.ffmpeg.inputs[0].path == "rtsp://127.0.0.1:8554/desk"
        assert {role.value for role in camera.ffmpeg.inputs[0].roles} == {
            "detect",
            "record",
        }

        streams = config.go2rtc.model_dump()["streams"]
        assert streams["desk"].startswith("exec:ffmpeg")
        assert "-i /dev/video0" in streams["desk"]

    def test_create_rejects_an_existing_camera_name(self):
        with self.assertRaises(LocalCameraExists):
            self._create(name="front_door")

        assert "front_door" in self._raw()

    def test_create_rejects_an_existing_stream_name(self):
        yaml = YAML()
        with open(self.config_path) as handle:
            data = yaml.load(handle)
        data["go2rtc"] = {"streams": {"desk": "rtsp://10.0.0.1/live"}}
        with open(self.config_path, "w") as handle:
            yaml.dump(data, handle)

        with self.assertRaises(LocalCameraExists):
            self._create()

    def test_create_rejects_a_device_owned_by_another_camera(self):
        self.state.put("door", LocalCameraState(kind="device", device="/dev/video0"))

        with self.assertRaises(LocalCameraDeviceInUse) as caught:
            self._create()

        assert caught.exception.camera == "door"
        assert "door" in str(caught.exception)
        assert "desk" not in self._raw()

    def test_create_ignores_browser_cameras_for_device_ownership(self):
        self.state.put("browser", LocalCameraState(kind="browser"))

        config = self._create()

        assert "desk" in config.cameras

    def test_create_restores_the_file_when_the_update_fails(self):
        before = self._raw()

        with patch(
            "myVision.local_camera.config.update_yaml_file_bulk",
            side_effect=ConfigUpdateError("go2rtc.streams.desk", "boom"),
        ):
            with self.assertRaises(LocalCameraConfigError):
                self._create()

        assert self._raw() == before

    def test_create_restores_the_file_when_the_update_is_silently_dropped(self):
        before = self._raw()

        with patch("myVision.local_camera.config.update_yaml_file_bulk"):
            with self.assertRaises(LocalCameraConfigError):
                self._create()

        assert self._raw() == before

    def test_update_changes_the_device_and_detect_parameters(self):
        self._create()

        config = update_device_camera(
            self.config_path,
            "desk",
            "/dev/video2",
            640,
            480,
            15.0,
            "yuyv422",
        )

        camera = config.cameras["desk"]
        assert camera.detect.width == 640
        assert camera.detect.height == 480
        assert camera.detect.fps == 5

        streams = config.go2rtc.model_dump()["streams"]
        assert "-i /dev/video2" in streams["desk"]
        assert "-input_format yuyv422" in streams["desk"]

    def test_update_rejects_a_camera_that_is_not_device_managed(self):
        with self.assertRaises(LocalCameraConfigError):
            update_device_camera(
                self.config_path,
                "front_door",
                "/dev/video0",
                640,
                480,
                15.0,
                None,
            )

    def test_update_restores_the_file_when_the_update_fails(self):
        self._create()
        before = self._raw()

        with patch(
            "myVision.local_camera.config.update_yaml_file_bulk",
            side_effect=ConfigUpdateError("go2rtc.streams.desk", "boom"),
        ):
            with self.assertRaises(LocalCameraConfigError):
                update_device_camera(
                    self.config_path,
                    "desk",
                    "/dev/video2",
                    640,
                    480,
                    15.0,
                    None,
                )

        assert self._raw() == before

    def test_create_browser_camera_writes_an_empty_stream_and_restream(self):
        config = add_browser_camera(self.config_path, "desk")

        camera = config.cameras["desk"]
        assert camera.detect.width == 1280
        assert camera.detect.height == 720
        assert camera.detect.fps == 5
        assert camera.ffmpeg.inputs[0].path == "rtsp://127.0.0.1:8554/desk"
        assert {role.value for role in camera.ffmpeg.inputs[0].roles} == {
            "detect",
            "record",
        }

        streams = config.go2rtc.model_dump()["streams"]
        assert streams["desk"] is None

    def test_create_browser_camera_rejects_an_existing_name(self):
        with self.assertRaises(LocalCameraExists):
            add_browser_camera(self.config_path, "front_door")

    def test_create_browser_camera_restores_the_file_on_failure(self):
        before = self._raw()

        with patch("myVision.local_camera.config.update_yaml_file_bulk"):
            with self.assertRaises(LocalCameraConfigError):
                add_browser_camera(self.config_path, "desk")

        assert self._raw() == before

    def test_remove_deletes_the_camera_and_stream(self):
        self._create()
        config = remove_local_camera(self.config_path, "desk")

        assert "desk" not in config.cameras
        assert "desk" not in config.go2rtc.model_dump().get("streams", {})

    def test_remove_is_idempotent(self):
        self._create()
        remove_local_camera(self.config_path, "desk")
        config = remove_local_camera(self.config_path, "desk")

        assert "desk" not in config.cameras


if __name__ == "__main__":
    unittest.main()
