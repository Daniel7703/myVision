"""Tests for reading and writing the chat harness config."""

import os
import tempfile
import unittest
from unittest.mock import patch

import ruamel.yaml

from myVision.const import REDACTED_CREDENTIAL_SENTINEL
from myVision.models import Event, Recordings, ReviewSegment
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

CHAT_CONFIG = {
    "harness": {
        "enabled": True,
        "url": "http://harness:8080",
        "mcp_url": "http://harness:8080/mcp",
        "model": {
            "base_url": "http://llm:8000/v1",
            "model": "qwen",
            "api_key": "saved-secret",
        },
        "runtime": {
            "temperature": 0.2,
            "max_tokens": 256,
            "timeout_seconds": 30,
            "max_retries": 1,
        },
    },
    "skills": {"enabled": ["camera-audit"]},
}


class TestChatConfigHttp(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
            "chat": CHAT_CONFIG,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }
        self.app = super().create_app()
        self.client = AuthTestClient(self.app)

    def _write_config(self) -> str:
        yaml = ruamel.yaml.YAML()
        handle = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        yaml.dump(self.minimal_config, handle)
        handle.close()
        return handle.name

    def _saved_model(self, path: str) -> dict:
        yaml = ruamel.yaml.YAML(typ="safe")
        with open(path) as handle:
            data = yaml.load(handle)
        return data["chat"]["harness"].get("model")

    def test_config_redacts_the_model_key_for_admins(self):
        response = self.client.get("/config")

        self.assertEqual(response.status_code, 200)
        model = response.json()["chat"]["harness"]["model"]
        self.assertEqual(model["api_key"], REDACTED_CREDENTIAL_SENTINEL)
        self.assertEqual(model["model"], "qwen")

    def test_config_hides_harness_details_from_non_admins(self):
        response = self.client.get(
            "/config",
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertEqual(response.status_code, 200)
        harness = response.json()["chat"]["harness"]
        self.assertNotIn("url", harness)
        self.assertNotIn("mcp_url", harness)
        self.assertNotIn("model", harness)
        self.assertNotIn("runtime", harness)

    @patch("myVision.api.app.find_config_file")
    def test_a_masked_key_keeps_the_saved_key(self, find_config):
        path = self._write_config()
        find_config.return_value = path

        try:
            response = self.client.put(
                "/config/set",
                json={
                    "config_data": {
                        "chat": {
                            "harness": {
                                "model": {
                                    "base_url": "http://llm:8000/v1",
                                    "model": "qwen",
                                    "api_key": REDACTED_CREDENTIAL_SENTINEL,
                                }
                            }
                        }
                    },
                    "requires_restart": 0,
                },
            )

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self._saved_model(path)["api_key"], "saved-secret")
        finally:
            os.unlink(path)

    @patch("myVision.api.app.find_config_file")
    def test_a_new_key_is_written(self, find_config):
        path = self._write_config()
        find_config.return_value = path

        try:
            response = self.client.put(
                "/config/set",
                json={
                    "config_data": {
                        "chat": {
                            "harness": {
                                "model": {
                                    "api_key": "new-secret",
                                }
                            }
                        }
                    },
                    "requires_restart": 0,
                },
            )

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(self._saved_model(path)["api_key"], "new-secret")
        finally:
            os.unlink(path)

    @patch("myVision.api.app.find_config_file")
    def test_a_null_model_clears_the_override(self, find_config):
        path = self._write_config()
        find_config.return_value = path

        try:
            response = self.client.put(
                "/config/set",
                json={
                    "config_data": {"chat": {"harness": {"model": None}}},
                    "requires_restart": 0,
                },
            )

            self.assertEqual(response.status_code, 200, response.text)
            self.assertIsNone(self._saved_model(path))
            self.assertIsNone(self.app.frigate_config.chat.harness.model)
        finally:
            os.unlink(path)

    def test_non_admin_cannot_read_the_raw_key(self):
        response = self.client.get(
            "/config",
            headers={"remote-user": "viewer", "remote-role": "viewer"},
        )

        self.assertNotIn("saved-secret", response.text)
        self.assertNotIn("http://llm:8000/v1", response.text)

    @patch("myVision.api.app.find_config_file")
    def test_full_harness_settings_are_saved_and_applied(self, find_config):
        path = self._write_config()
        find_config.return_value = path

        try:
            response = self.client.put(
                "/config/set",
                json={
                    "config_data": {
                        "chat": {
                            "harness": {
                                "enabled": True,
                                "url": "http://new-harness:9090",
                                "agent": "deep",
                                "mode": "full",
                                "mcp_host": "mcp.local",
                                "mcp_port": 9000,
                                "model": {
                                    "base_url": "https://llm.example/v1",
                                    "model": "qwen2",
                                    "api_key": "fresh-secret",
                                },
                                "runtime": {
                                    "temperature": 0.5,
                                    "max_tokens": 512,
                                    "timeout_seconds": 20,
                                    "max_retries": 2,
                                },
                            },
                            "skills": {"enabled": ["camera-audit", "person-search"]},
                        }
                    },
                    "requires_restart": 0,
                },
            )

            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertTrue(payload["restart_required"])
            self.assertIn("MCP", payload["restart_message"])

            yaml = ruamel.yaml.YAML(typ="safe")
            with open(path) as handle:
                saved = yaml.load(handle)["chat"]

            self.assertEqual(saved["harness"]["url"], "http://new-harness:9090")
            self.assertEqual(saved["harness"]["agent"], "deep")
            self.assertEqual(saved["harness"]["mode"], "full")
            self.assertEqual(saved["harness"]["mcp_host"], "mcp.local")
            self.assertEqual(saved["harness"]["mcp_port"], 9000)
            self.assertEqual(saved["harness"]["model"]["model"], "qwen2")
            self.assertEqual(saved["harness"]["model"]["api_key"], "fresh-secret")
            self.assertEqual(saved["harness"]["runtime"]["max_tokens"], 512)
            self.assertEqual(
                saved["skills"]["enabled"], ["camera-audit", "person-search"]
            )

            applied = self.app.frigate_config.chat
            self.assertEqual(applied.harness.agent, "deep")
            self.assertEqual(applied.harness.mcp_host, "mcp.local")
            self.assertEqual(applied.harness.mcp_port, 9000)
            self.assertEqual(applied.harness.model.model, "qwen2")
            self.assertEqual(applied.harness.runtime.temperature, 0.5)
            self.assertEqual(applied.skills.enabled, ["camera-audit", "person-search"])
        finally:
            os.unlink(path)

    @patch("myVision.api.app.find_config_file")
    def test_invalid_runtime_parameters_leave_the_config_unchanged(self, find_config):
        path = self._write_config()
        find_config.return_value = path

        try:
            response = self.client.put(
                "/config/set",
                json={
                    "config_data": {
                        "chat": {
                            "harness": {
                                "runtime": {
                                    "temperature": 0.5,
                                    "max_tokens": 0,
                                }
                            }
                        }
                    },
                    "requires_restart": 0,
                },
            )

            self.assertEqual(response.status_code, 400, response.text)
            self.assertEqual(
                self.app.frigate_config.chat.harness.runtime.max_tokens, 256
            )

            yaml = ruamel.yaml.YAML(typ="safe")
            with open(path) as handle:
                saved = yaml.load(handle)["chat"]
            self.assertEqual(saved["harness"]["runtime"]["max_tokens"], 256)
        finally:
            os.unlink(path)

    @patch("myVision.api.app.find_config_file")
    def test_model_only_change_does_not_require_a_restart(self, find_config):
        path = self._write_config()
        find_config.return_value = path

        try:
            response = self.client.put(
                "/config/set",
                json={
                    "config_data": {
                        "chat": {
                            "harness": {
                                "model": {
                                    "base_url": "http://llm:8000/v1",
                                    "model": "qwen3",
                                    "api_key": REDACTED_CREDENTIAL_SENTINEL,
                                }
                            }
                        }
                    },
                    "requires_restart": 0,
                },
            )

            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["restart_required"])
            self.assertNotIn("restart_message", response.json())
            self.assertEqual(self._saved_model(path)["model"], "qwen3")
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
