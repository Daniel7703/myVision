"""Tests for phone camera config repair and create recovery."""

import os
import tempfile
import unittest
from unittest.mock import patch

from ruamel.yaml import YAML

from myVision.phone_camera.config import (
    PhoneCameraConflict,
    PhoneCameraExists,
    PhoneCameraRollbackConflict,
    PhoneCameraRollbackError,
    add_phone_camera,
    ensure_phone_camera,
    repair_phone_camera,
    rollback_phone_camera_config,
)


class TestPhoneCameraConfig(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.config_path = os.path.join(self.tmp_dir.name, "config.yml")
        self.base_config = {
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
        self._write(self.base_config)

    def _write(self, data: dict) -> None:
        yaml = YAML()
        with open(self.config_path, "w") as f:
            yaml.dump(data, f)

    def _read(self) -> dict:
        yaml = YAML(typ="safe")
        with open(self.config_path) as f:
            return yaml.load(f)

    def _raw(self) -> str:
        with open(self.config_path) as f:
            return f.read()

    def _add_phone_camera(self, name: str = "phone") -> dict:
        add_phone_camera(self.config_path, name)
        return self._read()

    def test_repair_adds_missing_camera_and_stream(self):
        result = repair_phone_camera(self.config_path, "phone")

        assert result.camera_added is True
        assert result.stream_added is True
        assert "phone" in result.config.cameras
        config = self._read()
        assert config["go2rtc"]["streams"]["phone"] is None
        assert config["cameras"]["phone"]["ffmpeg"]["inputs"][0]["path"] == (
            "rtsp://127.0.0.1:8554/phone"
        )

    def test_repair_adds_only_missing_camera(self):
        self._add_phone_camera()
        config = self._read()
        del config["cameras"]["phone"]
        self._write(config)

        result = repair_phone_camera(self.config_path, "phone")

        assert result.camera_added is True
        assert result.stream_added is False
        assert "phone" in result.config.cameras
        assert self._read()["go2rtc"]["streams"]["phone"] is None

    def test_repair_adds_only_missing_stream(self):
        self._add_phone_camera()
        config = self._read()
        del config["go2rtc"]["streams"]["phone"]
        self._write(config)

        result = repair_phone_camera(self.config_path, "phone")

        assert result.camera_added is False
        assert result.stream_added is True
        assert "phone" in result.config.cameras
        assert self._read()["go2rtc"]["streams"]["phone"] is None

    def test_add_reuses_empty_orphan_stream(self):
        config = self._read()
        config["go2rtc"] = {"streams": {"phone": ""}}
        self._write(config)

        result = add_phone_camera(self.config_path, "phone")

        assert "phone" in result.cameras
        assert self._read()["go2rtc"]["streams"]["phone"] is None

    def test_add_normalizes_empty_list_stream(self):
        config = self._read()
        config["go2rtc"] = {"streams": {"phone": []}}
        self._write(config)

        result = ensure_phone_camera(
            self.config_path,
            "phone",
            allow_existing_camera=False,
        )

        assert result.stream_added is True
        assert self._read()["go2rtc"]["streams"]["phone"] is None

    def test_add_rejects_non_empty_orphan_stream(self):
        config = self._read()
        config["go2rtc"] = {"streams": {"phone": "rtsp://10.0.0.2:554/video"}}
        self._write(config)
        before = self._raw()

        with self.assertRaises(PhoneCameraConflict):
            add_phone_camera(self.config_path, "phone")

        assert self._raw() == before
        assert "phone" not in self._read()["cameras"]

    def test_repair_rejects_non_phone_camera(self):
        config = self._read()
        config["cameras"]["phone"] = {
            "ffmpeg": {
                "inputs": [
                    {
                        "path": "rtsp://10.0.0.2:554/video",
                        "roles": ["detect"],
                    }
                ]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
        self._write(config)
        before = self._raw()

        with self.assertRaises(PhoneCameraConflict):
            repair_phone_camera(self.config_path, "phone")

        assert self._raw() == before
        assert self._read()["cameras"]["phone"]["ffmpeg"]["inputs"][0]["path"] == (
            "rtsp://10.0.0.2:554/video"
        )

    def test_strict_create_rejects_existing_phone_camera(self):
        self._add_phone_camera()

        with self.assertRaises(PhoneCameraExists):
            add_phone_camera(self.config_path, "phone")

    def test_repair_is_idempotent(self):
        self._add_phone_camera()
        before = self._raw()

        result = repair_phone_camera(self.config_path, "phone")

        assert result.camera_added is False
        assert result.stream_added is False
        assert self._raw() == before

    def test_repair_restores_config_on_parse_failure(self):
        before = self._raw()

        with patch(
            "myVision.phone_camera.config.FrigateConfig.parse",
            side_effect=ValueError("invalid config"),
        ):
            with self.assertRaises(Exception):
                repair_phone_camera(self.config_path, "phone")

        assert self._raw() == before

    def test_rollback_restores_repaired_config(self):
        before = self._raw()
        result = repair_phone_camera(self.config_path, "phone")
        assert self._raw() != before

        rollback_phone_camera_config(self.config_path, result)

        assert self._raw() == before
        assert "phone" not in self._read()["cameras"]
        assert "phone" not in self._read().get("go2rtc", {}).get("streams", {})

    def test_rollback_detects_concurrent_config_change(self):
        result = repair_phone_camera(self.config_path, "phone")
        config = self._read()
        config["cameras"]["front_door"]["enabled"] = False
        self._write(config)
        concurrent = self._raw()

        with self.assertRaises(PhoneCameraRollbackConflict):
            rollback_phone_camera_config(self.config_path, result)

        assert self._raw() == concurrent
        assert "phone" in self._read()["cameras"]

    def test_rollback_write_failure_is_reported(self):
        result = repair_phone_camera(self.config_path, "phone")
        repaired = self._raw()

        with patch(
            "myVision.phone_camera.config._write_config_raw",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(PhoneCameraRollbackError):
                rollback_phone_camera_config(self.config_path, result)

        assert self._raw() == repaired


if __name__ == "__main__":
    unittest.main()
