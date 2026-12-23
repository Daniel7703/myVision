"""Tests for zone anchor configuration and validation."""

import unittest
from unittest.mock import patch

from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.config.camera.zone import ZoneConfig

VALID_ANCHORS = [
    "bottom_center",
    "center",
    "top_center",
    "bottom_left",
    "bottom_right",
    "top_left",
    "top_right",
]


class TestZoneAnchorConfig(unittest.TestCase):
    def test_default_anchors_and_require_all(self):
        zone = ZoneConfig(coordinates="0,0,1,0,1,1,0,1")

        self.assertEqual(zone.anchors, ["bottom_center"])
        self.assertFalse(zone.require_all_anchors)

    def test_empty_anchor_field_uses_defaults(self):
        zone = ZoneConfig(coordinates="0,0,1,0,1,1,0,1", anchors=None)

        self.assertEqual(zone.anchors, ["bottom_center"])
        self.assertFalse(zone.require_all_anchors)

    def test_multiple_anchors_are_preserved(self):
        zone = ZoneConfig(
            coordinates="0,0,1,0,1,1,0,1",
            anchors=["bottom_center", "center", "top_center"],
            require_all_anchors=True,
        )

        self.assertEqual(zone.anchors, ["bottom_center", "center", "top_center"])
        self.assertTrue(zone.require_all_anchors)

    def test_all_supported_anchors_are_accepted(self):
        for anchor in VALID_ANCHORS:
            with self.subTest(anchor=anchor):
                zone = ZoneConfig(
                    coordinates="0,0,1,0,1,1,0,1",
                    anchors=[anchor],
                )
                self.assertEqual(zone.anchors, [anchor])

    def test_anchor_configuration_round_trips(self):
        zone = ZoneConfig(
            coordinates="0,0,1,0,1,1,0,1",
            anchors=["top_center", "bottom_right"],
            require_all_anchors=True,
        )
        data = zone.model_dump()

        self.assertEqual(data["anchors"], ["top_center", "bottom_right"])
        self.assertTrue(data["require_all_anchors"])

        reloaded = ZoneConfig(**data)
        self.assertEqual(reloaded.anchors, ["top_center", "bottom_right"])
        self.assertTrue(reloaded.require_all_anchors)
        self.assertEqual(reloaded.distances, [])

    def test_invalid_anchors_are_rejected_on_anchors_field(self):
        invalid_values = [
            [],
            ["bottom_center", "bottom_center"],
            ["unknown_anchor"],
            ["bottom_center", "unknown_anchor"],
            ["bottom_center", 1],
            "bottom_center",
            1,
            {"bottom_center": True},
        ]

        for anchors in invalid_values:
            with self.subTest(anchors=anchors):
                with self.assertRaises(ValidationError) as context:
                    ZoneConfig(
                        coordinates="0,0,1,0,1,1,0,1",
                        anchors=anchors,
                    )

                errors = context.exception.errors()
                self.assertEqual(errors[0]["loc"], ("anchors",))

    def test_invalid_require_all_anchors_is_rejected(self):
        with self.assertRaises(ValidationError) as context:
            ZoneConfig(
                coordinates="0,0,1,0,1,1,0,1",
                require_all_anchors="not-a-boolean",
            )

        errors = context.exception.errors()
        self.assertEqual(errors[0]["loc"], ("require_all_anchors",))

    def test_zone_anchors_load_from_camera_config(self):
        with patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={0: "person", 1: "car"},
        ):
            config = FrigateConfig(
                **{
                    "mqtt": {"enabled": False},
                    "cameras": {
                        "cam": {
                            "ffmpeg": {
                                "inputs": [
                                    {
                                        "path": "rtsp://10.0.0.1:554/video",
                                        "roles": ["detect"],
                                    }
                                ]
                            },
                            "detect": {"width": 640, "height": 480, "fps": 5},
                            "zones": {
                                "yard": {
                                    "coordinates": "0.25,0.25,0.75,0.25,0.75,0.75,0.25,0.75",
                                    "anchors": [
                                        "center",
                                        "top_left",
                                    ],
                                    "require_all_anchors": True,
                                }
                            },
                        }
                    },
                }
            )

        zone = config.cameras["cam"].zones["yard"]
        self.assertEqual(zone.anchors, ["center", "top_left"])
        self.assertTrue(zone.require_all_anchors)


if __name__ == "__main__":
    unittest.main()
