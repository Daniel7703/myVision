"""Tests for saving the detection model auto-start policy."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import ruamel.yaml

from myVision.config import FrigateConfig
from myVision.config.camera.updater import CameraConfigUpdatePublisher
from myVision.config.model_auto_start import ModelAutoStartEnum
from myVision.models import Event, Recordings, ReviewSegment
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestConfigSetModelAutoStart(BaseTestHttp):
    """An undefined auto-start policy must be rejected with the allowed values."""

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
    def test_undefined_policy_is_rejected(self, mock_find_config):
        """An undefined policy must not be saved and must list the valid ones."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                old_raw = f.read()

            app = self._create_app()

            with AuthTestClient(app) as client:
                resp = self._save(client, {"model_auto_start": "sometimes"})

                self.assertEqual(resp.status_code, 400, resp.text)
                message = resp.json()["message"]
                self.assertIn("model_auto_start", message)
                self.assertIn("restore", message)
                self.assertIn("never", message)

            with open(config_path) as f:
                self.assertEqual(f.read(), old_raw)

            self.assertIs(
                app.frigate_config.model_auto_start, ModelAutoStartEnum.restore
            )
        finally:
            self._remove_config_files(config_path)

    @patch("myVision.api.app.find_config_file")
    def test_defined_policy_is_saved_for_the_next_restart(self, mock_find_config):
        """A defined policy is written and only takes effect after a restart."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app = self._create_app()

            with AuthTestClient(app) as client:
                resp = self._save(client, {"model_auto_start": "never"})

                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertTrue(resp.json()["success"])

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f.read())

            self.assertEqual(saved["model_auto_start"], "never")
            self.assertIs(
                app.frigate_config.model_auto_start, ModelAutoStartEnum.restore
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
