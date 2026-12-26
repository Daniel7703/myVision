"""Tests for the effective frame privacy values of the config API."""

from myVision.config.frame_privacy import default_settings
from myVision.models import Event, Recordings, ReviewSegment
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

_EXPECTED_KEYS = {
    "enabled",
    "kind",
    "params",
    "surfaces",
    "extend_to_recording",
    "extend_to_detection",
    "max_fps",
    "regions",
}


class TestHttpConfigFramePrivacy(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])

    def _get_config(self) -> dict:
        client = AuthTestClient(self.create_app())
        response = client.get("/config")

        if response.status_code == 404:
            response = client.get("/api/config")

        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_unconfigured_sections_hold_the_builtin_defaults(self):
        config = self._get_config()
        expected = default_settings().to_config_dict()

        self.assertEqual(config["frame_privacy"], expected)
        self.assertEqual(config["cameras"]["front_door"]["frame_privacy"], expected)

    def test_sections_hold_every_effective_key_and_no_source(self):
        self.minimal_config["frame_privacy"] = {"enabled": True}
        self.minimal_config["cameras"]["front_door"]["frame_privacy"] = {"max_fps": 5}
        config = self._get_config()

        for section in (
            config["frame_privacy"],
            config["cameras"]["front_door"]["frame_privacy"],
        ):
            self.assertEqual(set(section), _EXPECTED_KEYS)
            self.assertNotIn("sources", section)

    def test_camera_section_falls_back_to_the_global_default_field_by_field(self):
        self.minimal_config["frame_privacy"] = {"enabled": True, "max_fps": 20}
        self.minimal_config["cameras"]["front_door"]["frame_privacy"] = {
            "kind": "pixelize"
        }
        section = self._get_config()["cameras"]["front_door"]["frame_privacy"]

        self.assertTrue(section["enabled"])
        self.assertEqual(section["kind"], "pixelize")
        self.assertEqual(section["max_fps"], 20.0)

    def test_camera_params_replace_the_global_params(self):
        self.minimal_config["frame_privacy"] = {
            "kind": "blur",
            "params": {"strength": 8},
        }
        self.minimal_config["cameras"]["front_door"]["frame_privacy"] = {
            "kind": "pixelize",
            "params": {"block_size": 8},
        }
        section = self._get_config()["cameras"]["front_door"]["frame_privacy"]

        self.assertEqual(section["params"], {"block_size": 8.0})

    def test_camera_surfaces_replace_the_global_surfaces(self):
        self.minimal_config["frame_privacy"] = {
            "surfaces": {"export": True, "share": True}
        }
        self.minimal_config["cameras"]["front_door"]["frame_privacy"] = {
            "surfaces": {"preview": True}
        }
        section = self._get_config()["cameras"]["front_door"]["frame_privacy"]

        self.assertEqual(
            section["surfaces"],
            {
                "preview": True,
                "export": False,
                "share": False,
                "vision_model_input": False,
            },
        )

    def test_global_section_holds_the_resolved_global_values(self):
        self.minimal_config["frame_privacy"] = {
            "enabled": True,
            "regions": {"mode": "detections", "padding": 12},
        }
        section = self._get_config()["frame_privacy"]

        self.assertTrue(section["enabled"])
        self.assertEqual(section["regions"]["mode"], "detections")
        self.assertEqual(section["regions"]["padding"], 12)
        self.assertEqual(section["regions"]["no_region_fallback"], "full_frame")
