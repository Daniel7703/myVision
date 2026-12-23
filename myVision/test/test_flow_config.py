import unittest

from pydantic import ValidationError

from myVision.config import CameraConfig


def camera_config(**overrides) -> CameraConfig:
    config = {
        "name": "gate",
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        "detect": {"height": 1080, "width": 1920, "fps": 5},
    }
    config.update(overrides)
    return CameraConfig(**config)


class TestFlowCountingConfig(unittest.TestCase):
    def test_flow_counting_is_disabled_by_default(self):
        camera = camera_config()

        self.assertFalse(camera.flow_counting.enabled)
        self.assertEqual(camera.flow_counting.lines, [])

    def test_valid_line_is_loaded(self):
        camera = camera_config(
            flow_counting={
                "enabled": True,
                "lines": [
                    {
                        "name": "entrance",
                        "coordinates": [[0.1, 0.5], [0.9, 0.5]],
                        "labels": "person,car",
                        "forward": "in",
                        "reverse": "out",
                        "anchor": "center",
                        "hysteresis": 0.03,
                        "cooldown": 1.5,
                        "min_consecutive_frames": 3,
                        "max_absent_seconds": 1.25,
                    }
                ],
            }
        )

        line = camera.flow_counting.lines[0]
        self.assertEqual(line.name, "entrance")
        self.assertEqual(line.labels, ["person", "car"])
        self.assertEqual(line.forward, "in")
        self.assertEqual(line.anchor.value, "center")
        self.assertEqual(line.hysteresis, 0.03)
        self.assertEqual(line.cooldown, 1.5)
        self.assertEqual(line.min_consecutive_frames, 3)
        self.assertEqual(line.max_absent_seconds, 1.25)

    def test_line_defaults_for_confirmation_and_absence(self):
        camera = camera_config(
            flow_counting={
                "lines": [
                    {
                        "name": "entrance",
                        "coordinates": [[0.1, 0.5], [0.9, 0.5]],
                    }
                ]
            }
        )

        line = camera.flow_counting.lines[0]
        self.assertEqual(line.min_consecutive_frames, 2)
        self.assertEqual(line.max_absent_seconds, 2.0)

    def test_invalid_confirmation_and_absence_values_are_rejected(self):
        invalid_values = [
            {"min_consecutive_frames": 0},
            {"min_consecutive_frames": 1.5},
            {"min_consecutive_frames": "not-a-number"},
            {"max_absent_seconds": -0.1},
            {"max_absent_seconds": float("nan")},
            {"max_absent_seconds": float("inf")},
            {"max_absent_seconds": float("-inf")},
        ]

        for overrides in invalid_values:
            with self.subTest(overrides=overrides):
                line = {
                    "name": "entrance",
                    "coordinates": [[0.1, 0.5], [0.9, 0.5]],
                    **overrides,
                }

                with self.assertRaises(ValidationError):
                    camera_config(flow_counting={"lines": [line]})

    def test_wrong_endpoint_count_is_rejected(self):
        with self.assertRaises(ValidationError):
            camera_config(
                flow_counting={
                    "lines": [
                        {
                            "name": "entrance",
                            "coordinates": [[0.1, 0.5]],
                        }
                    ]
                }
            )

    def test_endpoint_out_of_range_is_rejected(self):
        with self.assertRaises(ValidationError):
            camera_config(
                flow_counting={
                    "lines": [
                        {
                            "name": "entrance",
                            "coordinates": [[0.1, 0.5], [1.5, 0.5]],
                        }
                    ]
                }
            )

    def test_identical_endpoints_are_rejected(self):
        with self.assertRaises(ValidationError):
            camera_config(
                flow_counting={
                    "lines": [
                        {
                            "name": "entrance",
                            "coordinates": [[0.5, 0.5], [0.5, 0.5]],
                        }
                    ]
                }
            )

    def test_identical_direction_names_are_rejected(self):
        with self.assertRaises(ValidationError):
            camera_config(
                flow_counting={
                    "lines": [
                        {
                            "name": "entrance",
                            "coordinates": [[0.1, 0.5], [0.9, 0.5]],
                            "forward": "in",
                            "reverse": "in",
                        }
                    ]
                }
            )

    def test_duplicate_line_names_are_rejected(self):
        line = {
            "name": "entrance",
            "coordinates": [[0.1, 0.5], [0.9, 0.5]],
        }

        with self.assertRaises(ValidationError):
            camera_config(flow_counting={"lines": [line, dict(line)]})


if __name__ == "__main__":
    unittest.main()
