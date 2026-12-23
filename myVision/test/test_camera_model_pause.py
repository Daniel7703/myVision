"""Tests for pausing camera detection when a model is stopped."""

import unittest
from types import SimpleNamespace

from myVision.video.detect import detection_enabled


def camera_config(enabled: bool = True) -> SimpleNamespace:
    return SimpleNamespace(detect=SimpleNamespace(enabled=enabled))


def model_config(scene: str = "default") -> SimpleNamespace:
    return SimpleNamespace(scene=scene)


class TestDetectionEnabled(unittest.TestCase):
    def test_detection_runs_when_model_is_active(self) -> None:
        self.assertTrue(
            detection_enabled(camera_config(), model_config(), {"default": False})
        )
        self.assertTrue(detection_enabled(camera_config(), model_config(), {}))

    def test_stopped_model_pauses_detection(self) -> None:
        self.assertFalse(
            detection_enabled(camera_config(), model_config(), {"default": True})
        )

    def test_pause_is_scoped_to_the_model_scene(self) -> None:
        self.assertTrue(
            detection_enabled(
                camera_config(), model_config("default"), {"thermal": True}
            )
        )

    def test_camera_detect_switch_still_wins(self) -> None:
        self.assertFalse(
            detection_enabled(
                camera_config(enabled=False), model_config(), {"default": False}
            )
        )


if __name__ == "__main__":
    unittest.main()
