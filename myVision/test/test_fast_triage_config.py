"""Tests for the fast behavior triage configuration."""

import unittest
from unittest.mock import patch

from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.config.camera.review import FastTriageConfig
from myVision.util.builtin import deep_merge


class TestFastTriageConfig(unittest.TestCase):
    def test_defaults(self):
        config = FastTriageConfig()

        self.assertFalse(config.enabled)
        self.assertIsNone(config.enabled_in_config)
        self.assertEqual(config.required_zones, [])
        self.assertEqual(config.interval, 5)
        self.assertEqual(config.max_attempts, 5)
        self.assertEqual(config.model_timeout, 10)
        self.assertFalse(config.notify)
        self.assertIsNone(config.prompt)

    def test_single_zone_string_is_normalized(self):
        config = FastTriageConfig(required_zones="yard")

        self.assertEqual(config.required_zones, ["yard"])

    def test_comma_separated_zones_are_normalized(self):
        config = FastTriageConfig(required_zones="yard, driveway")

        self.assertEqual(config.required_zones, ["yard", "driveway"])

    def test_zone_list_is_trimmed(self):
        config = FastTriageConfig(required_zones=[" yard ", "driveway"])

        self.assertEqual(config.required_zones, ["yard", "driveway"])

    def test_empty_zone_list_is_allowed(self):
        config = FastTriageConfig(required_zones=[])

        self.assertEqual(config.required_zones, [])

    def test_empty_zone_string_is_rejected(self):
        with self.assertRaises(ValidationError):
            FastTriageConfig(required_zones="  ")

    def test_empty_zone_in_list_is_rejected(self):
        with self.assertRaises(ValidationError):
            FastTriageConfig(required_zones=["yard", ""])

    def test_interval_bounds(self):
        self.assertEqual(FastTriageConfig(interval=1).interval, 1)
        self.assertEqual(FastTriageConfig(interval=3600).interval, 3600)

        for value in (0, -1, 3601):
            with self.assertRaises(ValidationError, msg=str(value)):
                FastTriageConfig(interval=value)

    def test_removed_timing_fields_are_rejected(self):
        for field, value in (
            ("cooldown", 60),
            ("retry_interval", 60),
            ("total_budget", 16),
        ):
            with self.subTest(field=field):
                self.assertNotIn(field, FastTriageConfig.model_fields)
                with self.assertRaises(ValidationError):
                    FastTriageConfig(**{field: value})

    def test_max_attempts_bounds(self):
        self.assertEqual(FastTriageConfig(max_attempts=1).max_attempts, 1)
        self.assertEqual(FastTriageConfig(max_attempts=20).max_attempts, 20)

        for value in (0, 21):
            with self.assertRaises(ValidationError, msg=str(value)):
                FastTriageConfig(max_attempts=value)

    def test_model_timeout_bounds(self):
        self.assertEqual(
            FastTriageConfig(model_timeout=1).model_timeout,
            1,
        )
        self.assertEqual(
            FastTriageConfig(model_timeout=60).model_timeout,
            60,
        )

        for value in (0, 61):
            with self.assertRaises(ValidationError, msg=str(value)):
                FastTriageConfig(model_timeout=value)

    def test_prompt_is_trimmed(self):
        config = FastTriageConfig(
            prompt="  Report dangerous behaviors only.  \n",
        )

        self.assertEqual(config.prompt, "Report dangerous behaviors only.")

    def test_blank_prompt_is_normalized_to_none(self):
        for value in ("", "   ", "\n\t "):
            with self.subTest(value=value):
                self.assertIsNone(FastTriageConfig(prompt=value).prompt)

    def test_prompt_accepts_twenty_thousand_characters(self):
        prompt = "a" * 20000

        self.assertEqual(FastTriageConfig(prompt=prompt).prompt, prompt)

    def test_prompt_rejects_more_than_twenty_thousand_characters(self):
        with self.assertRaises(ValidationError):
            FastTriageConfig(prompt="a" * 20001)

    def test_old_config_without_new_fields_uses_defaults(self):
        config = FastTriageConfig(enabled=True)

        self.assertTrue(config.enabled)
        self.assertEqual(config.interval, 5)
        self.assertEqual(config.max_attempts, 5)
        self.assertEqual(config.model_timeout, 10)
        self.assertIsNone(config.prompt)


class TestFastTriageConfigInheritance(unittest.TestCase):
    def setUp(self):
        labelmap_patcher = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labelmap_patcher.start()
        self.addCleanup(labelmap_patcher.stop)

        self.minimal = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }

    def test_camera_inherits_global_defaults(self):
        config = FrigateConfig(**self.minimal)
        fast_triage = config.cameras["back"].review.genai.fast_triage

        self.assertFalse(fast_triage.enabled)
        self.assertEqual(fast_triage.required_zones, [])
        self.assertEqual(fast_triage.interval, 5)
        self.assertEqual(fast_triage.max_attempts, 5)
        self.assertEqual(fast_triage.model_timeout, 10)
        self.assertFalse(fast_triage.notify)
        self.assertFalse(fast_triage.enabled_in_config)
        self.assertIsNone(fast_triage.prompt)

    def test_global_values_propagate_and_camera_overrides(self):
        config = deep_merge(
            self.minimal,
            {
                "review": {
                    "genai": {
                        "fast_triage": {
                            "enabled": True,
                            "required_zones": ["yard"],
                            "interval": 120,
                            "max_attempts": 8,
                            "model_timeout": 12,
                            "notify": True,
                            "prompt": "Global prompt: $camera",
                        }
                    }
                },
                "cameras": {
                    "back": {
                        "review": {
                            "genai": {
                                "fast_triage": {
                                    "required_zones": ["driveway"],
                                    "interval": 30,
                                    "max_attempts": 2,
                                    "model_timeout": 11,
                                    "prompt": "Camera prompt: $camera",
                                }
                            }
                        }
                    }
                },
            },
        )
        fast_triage = FrigateConfig(**config).cameras["back"].review.genai.fast_triage

        self.assertTrue(fast_triage.enabled)
        self.assertTrue(fast_triage.enabled_in_config)
        self.assertEqual(fast_triage.required_zones, ["driveway"])
        self.assertEqual(fast_triage.interval, 30)
        self.assertEqual(fast_triage.max_attempts, 2)
        self.assertEqual(fast_triage.model_timeout, 11)
        self.assertTrue(fast_triage.notify)
        self.assertEqual(fast_triage.prompt, "Camera prompt: $camera")


if __name__ == "__main__":
    unittest.main()
