"""Tests for tracked object zone anchor membership."""

import unittest
from unittest.mock import patch

import numpy as np

from myVision.config import FrigateConfig
from myVision.track.tracked_object import (
    TrackedObject,
    get_box_anchor,
    is_box_in_zone,
)

CAMERA = "cam"
FPS = 5
ZONE_COORDINATES = "320,100,500,100,500,220,320,220"


def _config(zones: dict) -> FrigateConfig:
    with patch(
        "myVision.detectors.detector_config.load_labels",
        return_value={0: "person", 1: "car"},
    ):
        return FrigateConfig(
            **{
                "mqtt": {"enabled": False},
                "cameras": {
                    CAMERA: {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect"],
                                }
                            ]
                        },
                        "detect": {"width": 640, "height": 480, "fps": FPS},
                        "objects": {"track": ["car", "person"]},
                        "zones": zones,
                    }
                },
            }
        )


def _obj_data(
    box: tuple[int, int, int, int],
    frame_time: float,
    *,
    area: int = 4800,
    velocity: float = 0.0,
) -> dict:
    x1, y1, x2, y2 = box
    centroid = (int((x1 + x2) / 2), int((y1 + y2) / 2))
    return {
        "id": "1000.0-abcdef",
        "label": "car",
        "frame_time": frame_time,
        "start_time": 1000.0,
        "score": 0.9,
        "box": box,
        "area": area,
        "ratio": (x2 - x1) / max(y2 - y1, 1),
        "region": (0, 0, 640, 480),
        "centroid": centroid,
        "estimate_velocity": np.array([[velocity, 0.0]]),
        "position_changes": 1,
        "motionless_count": 0,
        "attributes": [],
    }


class TestZoneAnchorCoordinates(unittest.TestCase):
    def test_supported_anchor_coordinates(self):
        box = (10, 20, 30, 60)
        expected = {
            "bottom_center": (20.0, 60.0),
            "center": (20.0, 40.0),
            "top_center": (20.0, 20.0),
            "bottom_left": (10.0, 60.0),
            "bottom_right": (30.0, 60.0),
            "top_left": (10.0, 20.0),
            "top_right": (30.0, 20.0),
        }

        for anchor, point in expected.items():
            with self.subTest(anchor=anchor):
                self.assertEqual(get_box_anchor(box, anchor), point)

    def test_anchor_coordinates_are_not_rounded(self):
        box = (0, 1, 3, 6)

        self.assertEqual(get_box_anchor(box, "bottom_center"), (1.5, 6.0))
        self.assertEqual(get_box_anchor(box, "center"), (1.5, 3.5))
        self.assertEqual(get_box_anchor(box, "top_center"), (1.5, 1.0))

    def test_unknown_anchor_raises(self):
        with self.assertRaises(ValueError):
            get_box_anchor((0, 0, 10, 10), "middle")


class TestZoneAnchorMembership(unittest.TestCase):
    def setUp(self):
        self.contour = np.array(
            [[320, 100], [500, 100], [500, 220], [320, 220]], dtype=np.int32
        )

    def test_any_anchor_semantics(self):
        partial_box = (350, 150, 450, 250)

        self.assertTrue(
            is_box_in_zone(
                self.contour,
                partial_box,
                ["top_center", "bottom_center"],
                False,
            )
        )
        self.assertFalse(
            is_box_in_zone(
                self.contour,
                partial_box,
                ["bottom_center"],
                False,
            )
        )

    def test_all_anchor_semantics(self):
        partial_box = (350, 150, 450, 250)
        inside_box = (350, 150, 450, 210)

        self.assertFalse(
            is_box_in_zone(
                self.contour,
                partial_box,
                ["top_center", "bottom_center"],
                True,
            )
        )
        self.assertTrue(
            is_box_in_zone(
                self.contour,
                inside_box,
                ["top_center", "bottom_center"],
                True,
            )
        )

    def test_boundary_points_are_included(self):
        edge_box = (350, 150, 450, 220)
        corner_box = (320, 150, 400, 200)

        self.assertTrue(
            is_box_in_zone(
                self.contour,
                edge_box,
                ["bottom_center"],
                False,
            )
        )
        self.assertTrue(
            is_box_in_zone(
                self.contour,
                corner_box,
                ["bottom_left"],
                False,
            )
        )


class TestTrackedObjectZoneAnchors(unittest.TestCase):
    def _make_object(
        self,
        zones: dict,
        box: tuple[int, int, int, int],
        *,
        area: int = 4800,
        velocity: float = 0.0,
    ) -> TrackedObject:
        config = _config(zones)
        camera_config = config.cameras[CAMERA]
        self.frame = 0
        self.last_detection = _obj_data(box, 1000.0, area=area, velocity=velocity)
        return TrackedObject(
            config.model_for_camera(CAMERA),
            camera_config,
            config.ui,
            {},
            {**self.last_detection, "score_history": [0.9]},
        )

    def _step(self, obj: TrackedObject, detected: bool = True) -> None:
        self.frame += 1
        current_frame_time = 1000.0 + self.frame / FPS
        if detected:
            box = self.last_detection["box"]
            area = self.last_detection["area"]
            velocity = float(self.last_detection["estimate_velocity"][0][0])
            self.last_detection = _obj_data(
                box, current_frame_time, area=area, velocity=velocity
            )
        obj.update(current_frame_time, dict(self.last_detection), False)

    def test_default_behavior_matches_bottom_center(self):
        zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 1,
            }
        }
        obj = self._make_object(zones, (350, 150, 450, 250))

        for _ in range(3):
            self._step(obj)

        self.assertEqual(obj.current_zones, [])
        self.assertEqual(obj.entered_zones, [])

        obj_bottom_inside = self._make_object(zones, (350, 150, 450, 220))
        self._step(obj_bottom_inside)
        self.assertEqual(obj_bottom_inside.current_zones, ["yard"])
        self.assertEqual(obj_bottom_inside.entered_zones, ["yard"])

    def test_top_anchor_allows_object_entering_zone(self):
        zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 1,
                "anchors": ["top_center"],
            }
        }
        obj = self._make_object(zones, (350, 150, 450, 250))

        self._step(obj)

        self.assertEqual(obj.current_zones, ["yard"])
        self.assertEqual(obj.entered_zones, ["yard"])

    def test_any_anchor_and_all_anchor_update_zone_state(self):
        any_zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 1,
                "anchors": ["top_center", "bottom_center"],
                "require_all_anchors": False,
            }
        }
        any_obj = self._make_object(any_zones, (350, 150, 450, 250))
        self._step(any_obj)
        self.assertEqual(any_obj.current_zones, ["yard"])

        all_zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 1,
                "anchors": ["top_center", "bottom_center"],
                "require_all_anchors": True,
            }
        }
        partial_obj = self._make_object(all_zones, (350, 150, 450, 250))
        for _ in range(3):
            self._step(partial_obj)
        self.assertEqual(partial_obj.current_zones, [])
        self.assertEqual(partial_obj.entered_zones, [])

        inside_obj = self._make_object(all_zones, (350, 150, 450, 210))
        self._step(inside_obj)
        self.assertEqual(inside_obj.current_zones, ["yard"])
        self.assertEqual(inside_obj.entered_zones, ["yard"])

    def test_inertia_and_presence_remain_compatible(self):
        zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 3,
                "anchors": ["top_center"],
            }
        }
        obj = self._make_object(zones, (350, 150, 450, 250))

        self._step(obj)
        self._step(obj)
        self.assertEqual(obj.zone_presence["yard"], 2)
        self.assertEqual(obj.current_zones, [])
        self.assertEqual(obj.entered_zones, [])

        self._step(obj)
        self.assertEqual(obj.current_zones, ["yard"])
        self.assertEqual(obj.entered_zones, ["yard"])

    def test_zone_loitering_uses_anchor_membership(self):
        zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 1,
                "loitering_time": 1,
                "anchors": ["top_center"],
            }
        }
        obj = self._make_object(zones, (350, 150, 450, 250))

        for _ in range(FPS - 1):
            self._step(obj)
        self.assertEqual(obj.current_zones, [])
        self.assertEqual(obj.entered_zones, [])
        self.assertTrue(obj.pending_loitering)

        self._step(obj)
        self.assertEqual(obj.current_zones, ["yard"])
        self.assertEqual(obj.entered_zones, ["yard"])

    def test_zone_filters_still_apply(self):
        zones = {
            "yard": {
                "coordinates": ZONE_COORDINATES,
                "inertia": 1,
                "anchors": ["top_center"],
                "filters": {"car": {"min_area": 10000}},
            }
        }
        obj = self._make_object(zones, (350, 150, 450, 250))

        for _ in range(3):
            self._step(obj)

        self.assertEqual(obj.current_zones, [])
        self.assertEqual(obj.entered_zones, [])

    def test_speed_zone_uses_anchor_membership(self):
        zones = {
            "yard": {
                "coordinates": "320,100,500,100,500,220,320,220",
                "inertia": 1,
                "anchors": ["top_center"],
                "distances": "10,10,10,10",
            }
        }
        obj = self._make_object(zones, (350, 150, 450, 250), velocity=5.0)

        self._step(obj)

        self.assertEqual(obj.current_zones, ["yard"])
        self.assertEqual(obj.entered_zones, ["yard"])
        self.assertGreater(obj.current_estimated_speed, 0)


if __name__ == "__main__":
    unittest.main()
