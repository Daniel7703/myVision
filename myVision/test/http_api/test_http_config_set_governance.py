"""Tests for rejecting detection governance saves that break the hard cap."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import ruamel.yaml

from myVision.config import FrigateConfig
from myVision.config.camera.updater import CameraConfigUpdatePublisher
from myVision.models import Event, Recordings, ReviewSegment
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestConfigSetGovernance(BaseTestHttp):
    """A save that breaks the detection fps hard cap must be rejected."""

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                },
                "back_yard": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 12},
                },
            },
        }

        # the default model label map lives outside the repo, so stub it
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person", 1: "car"},
        )
        labels.start()
        self.addCleanup(labels.stop)

    def _write_config_file(self):
        """Write the config to a temp YAML file and return the path."""
        yaml = ruamel.yaml.YAML()
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        yaml.dump(self.minimal_config, f)
        f.close()
        return f.name

    def _create_app(self):
        from fastapi import Request

        from myVision.api.auth import get_allowed_cameras_for_filter, get_current_user
        from myVision.api.fastapi_app import create_fastapi_app

        mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()

        app = create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            mock_publisher,
            None,
            enforce_default_admin=False,
        )

        async def mock_get_current_user(request: Request):
            return {"username": "admin", "role": "admin"}

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return list(self.minimal_config.get("cameras", {}).keys())

        app.dependency_overrides[get_current_user] = mock_get_current_user
        app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

        return app

    def _save(self, client, config_data):
        return client.put(
            "/config/set",
            json={"config_data": config_data, "requires_restart": 1},
        )

    @patch("myVision.api.app.find_config_file")
    def test_enabling_governance_lists_over_limit_cameras(self, mock_find_config):
        """Enabling governance with an over-limit camera must not be saved."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                old_raw = f.read()

            app = self._create_app()

            with AuthTestClient(app) as client:
                resp = self._save(client, {"detect": {"governance": {"enabled": True}}})

                self.assertEqual(resp.status_code, 400, resp.text)
                message = resp.json()["message"]
                self.assertIn("Camera 'back_yard'", message)
                self.assertIn("detection fps 12", message)
                self.assertIn("hard cap of 10", message)
                self.assertNotIn("Camera 'front_door'", message)

            with open(config_path) as f:
                self.assertEqual(f.read(), old_raw)

            self.assertFalse(app.frigate_config.detect.governance.enabled)
            self.assertEqual(app.frigate_config.cameras["back_yard"].detect.fps, 12)
        finally:
            self._remove_config_files(config_path)

    @patch("myVision.api.app.find_config_file")
    def test_fps_above_the_cap_is_rejected(self, mock_find_config):
        """A detect fps above the cap must not be saved while enabled."""
        self.minimal_config["cameras"]["back_yard"]["detect"]["fps"] = 5
        self.minimal_config["detect"] = {"governance": {"enabled": True}}
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                old_raw = f.read()

            app = self._create_app()

            with AuthTestClient(app) as client:
                resp = self._save(
                    client, {"cameras": {"front_door": {"detect": {"fps": 12}}}}
                )

                self.assertEqual(resp.status_code, 400, resp.text)
                message = resp.json()["message"]
                self.assertIn("Camera 'front_door'", message)
                self.assertIn("detection fps 12", message)
                self.assertIn("hard cap of 10", message)

            with open(config_path) as f:
                self.assertEqual(f.read(), old_raw)

            self.assertEqual(app.frigate_config.cameras["front_door"].detect.fps, 5)
        finally:
            self._remove_config_files(config_path)

    @patch("myVision.api.app.find_config_file")
    def test_illegal_fps_is_rejected(self, mock_find_config):
        """A detect fps that is not a positive number must not be saved."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                old_raw = f.read()

            app = self._create_app()

            with AuthTestClient(app) as client:
                for fps in (0, -2, "abc"):
                    with self.subTest(fps=fps):
                        resp = self._save(
                            client,
                            {"cameras": {"front_door": {"detect": {"fps": fps}}}},
                        )

                        self.assertEqual(resp.status_code, 400, resp.text)
                        self.assertIn(
                            "detect fps must be a positive number",
                            resp.json()["message"],
                        )

            with open(config_path) as f:
                self.assertEqual(f.read(), old_raw)

            self.assertEqual(app.frigate_config.cameras["front_door"].detect.fps, 5)
        finally:
            self._remove_config_files(config_path)

    @patch("myVision.api.app.find_config_file")
    def test_governance_within_the_cap_is_saved(self, mock_find_config):
        """A governance save that respects the cap must be written."""
        self.minimal_config["cameras"]["back_yard"]["detect"]["fps"] = 5
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app = self._create_app()

            with AuthTestClient(app) as client:
                resp = self._save(
                    client,
                    {"detect": {"governance": {"enabled": True, "tier": "standard"}}},
                )

                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertTrue(resp.json()["success"])

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f.read())

            self.assertEqual(
                saved["detect"]["governance"], {"enabled": True, "tier": "standard"}
            )
        finally:
            self._remove_config_files(config_path)

    @staticmethod
    def _remove_config_files(config_path):
        for path in (config_path, f"{config_path}.lock"):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    unittest.main()
