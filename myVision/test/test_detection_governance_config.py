"""Tests for detection governance configuration and validation."""

import unittest
from copy import deepcopy
from typing import Any
from unittest.mock import patch

from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.config.detection_governance import (
    DEFAULT_DETECTION_FPS_CAP,
    DETECTION_FPS_TIER_VALUES,
    DetectionFpsTierEnum,
    detection_fps_tier_choices,
)


def camera_config(
    detect: dict[str, Any] | None = None,
    profiles: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a minimal camera config with the given detect overrides."""
    camera: dict[str, Any] = {
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        # fixed dimensions keep validation from probing the stream
        "detect": {"height": 1080, "width": 1920, **(detect or {})},
    }

    if profiles is not None:
        camera["profiles"] = profiles

    return camera


class TestDetectionGovernanceConfig(unittest.TestCase):
    def setUp(self):
        # the default model label map lives outside the repo, so stub it
        labels = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person", 1: "car"},
        )
        labels.start()
        self.addCleanup(labels.stop)

    def build(
        self,
        detect: dict[str, Any] | None = None,
        cameras: dict[str, Any] | None = None,
        profiles: dict[str, Any] | None = None,
    ) -> FrigateConfig:
        raw: dict[str, Any] = {
            "mqtt": {"host": "mqtt"},
            "cameras": cameras or {"back": camera_config()},
        }

        if detect is not None:
            raw["detect"] = detect

        if profiles is not None:
            raw["profiles"] = profiles

        return FrigateConfig(**raw)

    def assert_within_cap(self, config: FrigateConfig) -> None:
        for camera in config.cameras.values():
            governance = camera.detect.governance

            if governance.enabled:
                self.assertLessEqual(camera.detect.fps, governance.max_fps)
                self.assertLessEqual(
                    camera.detect.fps, config.detect.governance.max_fps
                )

    def rejection_message(self, error: ValidationError) -> str:
        return "; ".join(err.get("msg", "") for err in error.errors())

    def test_governance_is_optional_and_off_by_default(self):
        config = self.build()

        governance = config.cameras["back"].detect.governance
        self.assertFalse(governance.enabled)
        self.assertIsNone(governance.tier)
        self.assertEqual(governance.max_fps, DEFAULT_DETECTION_FPS_CAP)

    def test_disabled_governance_keeps_the_configured_fps(self):
        config = self.build(cameras={"back": camera_config({"fps": 15})})

        camera = config.cameras["back"]
        self.assertEqual(camera.detect.fps, 15)
        self.assertFalse(camera.detect.governance.enabled)
        # the existing defaults derived from detect fps are unchanged
        self.assertEqual(camera.detect.min_initialized, 7)
        self.assertEqual(camera.detect.max_disappeared, 75)
        self.assertEqual(camera.detect.stationary.threshold, 150)

    def test_default_fps_is_unchanged_without_governance(self):
        config = self.build()

        camera = config.cameras["back"]
        self.assertEqual(camera.detect.fps, 5)
        self.assertEqual(camera.detect.min_initialized, 2)
        self.assertEqual(camera.detect.max_disappeared, 25)
        self.assertEqual(camera.detect.stationary.threshold, 50)

    def test_every_tier_is_defined_and_within_the_default_cap(self):
        tiers = detection_fps_tier_choices()

        self.assertEqual(
            [tier["name"] for tier in tiers],
            [tier.value for tier in DetectionFpsTierEnum],
        )

        for tier in tiers:
            self.assertIsInstance(tier["fps"], int)
            self.assertGreater(tier["fps"], 0)
            self.assertLessEqual(tier["fps"], DEFAULT_DETECTION_FPS_CAP)

        self.assertEqual(
            {tier["name"]: tier["fps"] for tier in tiers},
            {tier.value: fps for tier, fps in DETECTION_FPS_TIER_VALUES.items()},
        )

    def test_global_tier_sets_the_effective_fps(self):
        config = self.build({"governance": {"enabled": True, "tier": "high"}})

        camera = config.cameras["back"]
        self.assertEqual(
            camera.detect.fps, DETECTION_FPS_TIER_VALUES[DetectionFpsTierEnum.high]
        )
        self.assertEqual(camera.detect.governance.tier, DetectionFpsTierEnum.high)
        self.assert_within_cap(config)

    def test_camera_tier_overrides_the_global_tier(self):
        config = self.build(
            {"governance": {"enabled": True, "tier": "high"}},
            {
                "back": camera_config({"governance": {"tier": "eco"}}),
                "front": camera_config(),
            },
        )

        self.assertEqual(
            config.cameras["back"].detect.fps,
            DETECTION_FPS_TIER_VALUES[DetectionFpsTierEnum.eco],
        )
        self.assertEqual(
            config.cameras["front"].detect.fps,
            DETECTION_FPS_TIER_VALUES[DetectionFpsTierEnum.high],
        )
        self.assert_within_cap(config)

    def test_enabled_governance_without_tier_keeps_detect_fps(self):
        config = self.build(
            {"governance": {"enabled": True}},
            {"back": camera_config({"fps": 7})},
        )

        camera = config.cameras["back"]
        self.assertEqual(camera.detect.fps, 7)
        self.assertTrue(camera.detect.governance.enabled)
        self.assertIsNone(camera.detect.governance.tier)
        self.assert_within_cap(config)

    def test_clearing_a_camera_override_restores_the_global_default(self):
        with_override = camera_config({"governance": {"tier": "eco"}})
        without_override = deepcopy(with_override)
        del without_override["detect"]["governance"]

        config = self.build(
            {"governance": {"enabled": True, "tier": "standard"}},
            {"back": with_override, "front": without_override},
        )

        self.assertEqual(
            config.cameras["back"].detect.fps,
            DETECTION_FPS_TIER_VALUES[DetectionFpsTierEnum.eco],
        )
        self.assertEqual(
            config.cameras["front"].detect.fps,
            DETECTION_FPS_TIER_VALUES[DetectionFpsTierEnum.standard],
        )

    def test_partial_override_keeps_the_global_cap(self):
        config = self.build(
            {"governance": {"enabled": True, "max_fps": 8}},
            {"back": camera_config({"governance": {"tier": "eco"}})},
        )

        governance = config.cameras["back"].detect.governance
        self.assertEqual(governance.max_fps, 8)
        self.assert_within_cap(config)

    def test_camera_override_can_lower_the_cap(self):
        config = self.build(
            {"governance": {"enabled": True, "max_fps": 8}},
            {"back": camera_config({"fps": 5, "governance": {"max_fps": 6}})},
        )

        governance = config.cameras["back"].detect.governance
        self.assertEqual(governance.max_fps, 6)
        self.assert_within_cap(config)

    def test_camera_override_cannot_raise_the_global_cap(self):
        for governance in (
            {"governance": {"max_fps": 12}},
            {"governance": {"enabled": True, "max_fps": 12}},
        ):
            with self.subTest(governance=governance):
                with self.assertRaises(ValidationError) as context:
                    self.build(cameras={"back": camera_config(governance)})

                message = self.rejection_message(context.exception)
                self.assertIn("Camera 'back'", message)
                self.assertIn("12", message)
                self.assertIn(str(DEFAULT_DETECTION_FPS_CAP), message)
                self.assertIn("cannot be raised by a camera override", message)

    def test_fps_above_the_cap_is_rejected_with_camera_value_and_cap(self):
        with self.assertRaises(ValidationError) as context:
            self.build(
                {"governance": {"enabled": True}},
                {"back": camera_config({"fps": 12})},
            )

        message = self.rejection_message(context.exception)
        self.assertIn("Camera 'back'", message)
        self.assertIn("detection fps 12", message)
        self.assertIn("hard cap of 10", message)
        self.assertIn("never clamped silently", message)

    def test_tier_above_the_cap_is_rejected_with_camera_value_and_cap(self):
        with self.assertRaises(ValidationError) as context:
            self.build(
                {"governance": {"enabled": True, "max_fps": 5}},
                {"back": camera_config({"governance": {"tier": "maximum"}})},
            )

        message = self.rejection_message(context.exception)
        self.assertIn("Camera 'back'", message)
        self.assertIn("tier 'maximum' resolves to 10 fps", message)
        self.assertIn("hard cap of 5", message)

    def test_illegal_fps_is_rejected_with_a_readable_message(self):
        for fps in (0, -3, -0.5, "abc", "", True, None, [5]):
            with self.subTest(fps=fps):
                with self.assertRaises(ValidationError) as context:
                    self.build(cameras={"back": camera_config({"fps": fps})})

                self.assertIn(
                    "detect fps must be a positive number",
                    self.rejection_message(context.exception),
                )

    def test_illegal_global_fps_is_rejected(self):
        with self.assertRaises(ValidationError) as context:
            self.build({"fps": 0})

        self.assertIn(
            "detect fps must be a positive number",
            self.rejection_message(context.exception),
        )

    def test_in_cap_fps_is_not_rewritten(self):
        config = self.build(
            {"governance": {"enabled": True, "max_fps": 9}},
            {"back": camera_config({"fps": 9})},
        )

        self.assertEqual(config.cameras["back"].detect.fps, 9)
        self.assert_within_cap(config)

    def test_undefined_tier_is_rejected(self):
        with self.assertRaises(ValidationError) as context:
            self.build({"governance": {"enabled": True, "tier": "turbo"}})

        message = self.rejection_message(context.exception)
        self.assertIn("eco", message)
        self.assertIn("standard", message)
        self.assertIn("high", message)
        self.assertIn("maximum", message)

    def test_non_positive_cap_is_rejected(self):
        with self.assertRaises(ValidationError) as context:
            self.build({"governance": {"enabled": True, "max_fps": 0}})

        self.assertIn(
            "greater than or equal to 1", self.rejection_message(context.exception)
        )

    def test_enabling_governance_lists_every_over_limit_camera(self):
        with self.assertRaises(ValidationError) as context:
            self.build(
                {"governance": {"enabled": True, "max_fps": 8}},
                {
                    "back": camera_config({"fps": 12}),
                    "front": camera_config({"fps": 5}),
                    "garage": camera_config({"governance": {"tier": "maximum"}}),
                },
            )

        message = self.rejection_message(context.exception)
        self.assertIn("Camera 'back' detection fps 12", message)
        self.assertIn("hard cap of 8", message)
        self.assertIn("Camera 'garage'", message)
        self.assertIn("tier 'maximum' resolves to 10 fps", message)
        self.assertNotIn("Camera 'front'", message)

    def test_rejected_config_leaves_the_existing_config_unchanged(self):
        raw = {
            "mqtt": {"host": "mqtt"},
            "cameras": {"back": camera_config({"fps": 12})},
        }
        existing = FrigateConfig(**deepcopy(raw))
        self.assertEqual(existing.cameras["back"].detect.fps, 12)

        rejected = deepcopy(raw)
        rejected["detect"] = {"governance": {"enabled": True}}

        with self.assertRaises(ValidationError):
            FrigateConfig(**rejected)

        # the rejected values are not clamped or rewritten in place
        self.assertEqual(rejected["cameras"]["back"]["detect"]["fps"], 12)
        self.assertEqual(rejected["detect"], {"governance": {"enabled": True}})
        self.assertEqual(existing.cameras["back"].detect.fps, 12)
        self.assertFalse(existing.cameras["back"].detect.governance.enabled)
        self.assertEqual(existing.detect.governance.enabled, False)

    def test_camera_can_disable_governance_for_itself(self):
        config = self.build(
            {"governance": {"enabled": True, "tier": "standard"}},
            {
                "back": camera_config(
                    {"fps": 12, "governance": {"enabled": False}},
                )
            },
        )

        camera = config.cameras["back"]
        self.assertEqual(camera.detect.fps, 12)
        self.assertFalse(camera.detect.governance.enabled)
        self.assert_within_cap(config)

    def test_camera_can_enable_governance_for_itself(self):
        config = self.build(
            cameras={
                "back": camera_config(
                    {"fps": 7, "governance": {"enabled": True, "tier": "eco"}}
                )
            }
        )

        camera = config.cameras["back"]
        self.assertEqual(
            camera.detect.fps, DETECTION_FPS_TIER_VALUES[DetectionFpsTierEnum.eco]
        )
        self.assertTrue(camera.detect.governance.enabled)
        self.assert_within_cap(config)

    def test_profile_fps_above_the_cap_is_rejected(self):
        with self.assertRaises(ValidationError) as context:
            self.build(
                {"governance": {"enabled": True}},
                {"back": camera_config(profiles={"night": {"detect": {"fps": 12}}})},
                {"night": {"friendly_name": "Night"}},
            )

        message = self.rejection_message(context.exception)
        self.assertIn("Camera 'back' profile 'night'", message)
        self.assertIn("detection fps 12", message)
        self.assertIn("hard cap of 10", message)

    def test_profile_override_cannot_raise_the_global_cap(self):
        with self.assertRaises(ValidationError) as context:
            self.build(
                {"governance": {"enabled": True}},
                {
                    "back": camera_config(
                        profiles={"night": {"detect": {"governance": {"max_fps": 12}}}}
                    )
                },
                {"night": {"friendly_name": "Night"}},
            )

        message = self.rejection_message(context.exception)
        self.assertIn("Camera 'back' profile 'night'", message)
        self.assertIn("cannot be raised by a camera override", message)

    def test_profile_within_the_cap_is_accepted(self):
        config = self.build(
            {"governance": {"enabled": True}},
            {"back": camera_config(profiles={"night": {"detect": {"fps": 7}}})},
            {"night": {"friendly_name": "Night"}},
        )

        self.assertEqual(config.cameras["back"].detect.fps, 5)
        self.assert_within_cap(config)


if __name__ == "__main__":
    unittest.main()
