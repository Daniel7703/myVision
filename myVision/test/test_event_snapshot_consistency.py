"""Event snapshot and plate evidence consistency."""

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import cv2
import numpy as np
from fastapi import HTTPException
from peewee import DoesNotExist

from myVision.api import event as event_api
from myVision.api import media as media_api
from myVision.api.defs.query.media_query_parameters import (
    MediaEventsSnapshotQueryParams,
)
from myVision.data_processing.common.license_plate.mixin import (
    LicensePlateProcessingMixin,
)
from myVision.events.maintainer import EventProcessor
from myVision.events.plate_evidence import (
    PLATE_EVIDENCE_FIELDS,
    compute_plate_source,
    empty_plate_evidence,
)
from myVision.events.types import EventStateEnum
from myVision.models import Event
from myVision.track import tracked_object as tracked_object_module
from myVision.track.tracked_object import TrackedObject
from myVision.util import file as file_util
from myVision.util.file import (
    delete_event_plate,
    delete_event_snapshot,
    get_event_plate_bytes,
    get_event_plate_path,
    get_event_snapshot_bytes,
)
from myVision.util.image import (
    is_better_thumbnail,
    normalize_box,
    relative_box_to_absolute,
)

CAMERA = "cam"
FPS = 5


def _model_config() -> SimpleNamespace:
    return SimpleNamespace(
        colormap={},
        all_attribute_logos=[],
        attributes_map={},
        non_logo_attributes=[],
    )


def _camera_config() -> SimpleNamespace:
    return SimpleNamespace(
        name=CAMERA,
        frame_shape=(480, 640, 3),
        objects=SimpleNamespace(filters={"car": SimpleNamespace(threshold=0.5)}),
        detect=SimpleNamespace(
            stationary=SimpleNamespace(threshold=50),
            width=640,
            height=480,
            fps=5,
        ),
        zones={},
        snapshots=SimpleNamespace(quality=60),
        timestamp_style=SimpleNamespace(
            format="%H:%M:%S",
            effect=None,
            thickness=2,
            position="tl",
            color=SimpleNamespace(blue=255, green=255, red=255),
        ),
        review=SimpleNamespace(
            alerts=SimpleNamespace(enabled=False, labels=[], required_zones=[]),
            detections=SimpleNamespace(enabled=False, labels=None, required_zones=[]),
        ),
    )


def _obj_data() -> dict:
    return {
        "id": "1000.0-abcdef",
        "label": "car",
        "frame_time": 1000.0,
        "start_time": 1000.0,
        "score": 0.9,
        "box": (200, 200, 280, 260),
        "area": 4800,
        "ratio": 1.33,
        "region": (0, 0, 640, 480),
        "centroid": (240, 230),
        "position_changes": 1,
        "motionless_count": 0,
        "attributes": [],
    }


def _tracked_object() -> TrackedObject:
    return TrackedObject(
        _model_config(),
        _camera_config(),
        SimpleNamespace(),
        {},
        {**_obj_data(), "score_history": [0.9]},
    )


class TestTrackedObjectPlateEvidence(unittest.TestCase):
    def test_plate_evidence_has_all_fields_and_defaults(self):
        obj = _tracked_object()

        self.assertEqual(set(obj.plate_evidence), set(PLATE_EVIDENCE_FIELDS))
        self.assertEqual(
            obj.plate_evidence,
            {
                "recognized_license_plate": None,
                "recognized_license_plate_score": None,
                "plate_frame_time": None,
                "plate_box": None,
                "plate_source": None,
                "plate_conflict": False,
                "plate_variants": [],
                "plate_crop": None,
            },
        )

    def test_to_dict_uses_plate_evidence_not_latest_obj_data(self):
        obj = _tracked_object()
        obj.obj_data["recognized_license_plate"] = ("OLD123", 0.1)
        obj.plate_evidence.update(
            {
                "recognized_license_plate": "NEW456",
                "recognized_license_plate_score": 0.9,
                "plate_frame_time": 1000.2,
                "plate_box": (220, 230, 260, 245),
                "plate_conflict": True,
                "plate_variants": [{"plate": "NEW456", "score": 0.9, "count": 3}],
            }
        )

        event = obj.to_dict()

        self.assertEqual(event["recognized_license_plate"], ("NEW456", 0.9))
        self.assertEqual(event["plate_evidence"]["recognized_license_plate"], "NEW456")
        self.assertEqual(event["plate_evidence"]["plate_frame_time"], 1000.2)
        self.assertEqual(event["plate_evidence"]["plate_box"], (220, 230, 260, 245))
        self.assertTrue(event["plate_evidence"]["plate_conflict"])
        self.assertEqual(
            event["plate_evidence"]["plate_variants"],
            [{"plate": "NEW456", "score": 0.9, "count": 3}],
        )
        self.assertIsNot(event["plate_evidence"], obj.plate_evidence)
        self.assertIsNot(
            event["plate_evidence"]["plate_variants"],
            obj.plate_evidence["plate_variants"],
        )


class TestPlateSource(unittest.TestCase):
    def test_plate_source_tolerance(self):
        self.assertEqual(compute_plate_source(1000.0, 1000.0), "snapshot")
        self.assertEqual(compute_plate_source(1000.2, 1000.0), "snapshot")
        self.assertEqual(compute_plate_source(1000.5, 1000.0), "snapshot")
        self.assertEqual(compute_plate_source(1002.0, 1000.0), "best_observation")

    def test_plate_source_without_snapshot_is_best_observation(self):
        self.assertEqual(compute_plate_source(1000.0, None), "best_observation")


def _event_data(plate_evidence: dict | None = None) -> dict:
    return {
        "id": "1000.0-abcdef",
        "camera": CAMERA,
        "frame_time": 1000.2,
        "snapshot": {
            "frame_time": 1000.2,
            "box": (200, 200, 280, 260),
            "area": 4800,
            "region": (0, 0, 640, 480),
            "score": 0.9,
            "attributes": [],
            "current_estimated_speed": 0,
        },
        "snapshot_clean": True,
        "label": "car",
        "sub_label": None,
        "top_score": 0.9,
        "false_positive": False,
        "start_time": 1000.0,
        "end_time": None,
        "score": 0.9,
        "computed_score": 0.9,
        "box": (200, 200, 280, 260),
        "area": 4800,
        "ratio": 1.33,
        "region": (0, 0, 640, 480),
        "active": True,
        "stationary": False,
        "motionless_count": 0,
        "position_changes": 1,
        "current_zones": [],
        "entered_zones": [],
        "has_clip": True,
        "has_snapshot": True,
        "attributes": {},
        "current_attributes": [],
        "pending_loitering": False,
        "max_severity": None,
        "current_estimated_speed": 0,
        "average_estimated_speed": 0,
        "velocity_angle": 0,
        "path_data": [],
        "recognized_license_plate": None,
        "plate_evidence": plate_evidence or empty_plate_evidence(),
    }


class _InsertChain:
    def __init__(self) -> None:
        self.updated: dict | None = None

    def on_conflict(self, **kwargs) -> "_InsertChain":
        self.updated = kwargs["update"]
        return self

    def execute(self) -> None:
        pass


class TestEventPlateEvidenceWrite(unittest.TestCase):
    def setUp(self) -> None:
        camera_config = SimpleNamespace(detect=SimpleNamespace(width=640, height=480))
        model = SimpleNamespace(model_hash="hash", model_type="test")
        self.config = SimpleNamespace(
            cameras={CAMERA: camera_config},
            model_for_camera=lambda camera: model,
            devices_for_model=lambda model: [SimpleNamespace(detector="cpu")],
            classification=SimpleNamespace(custom={}),
        )
        self.processor = EventProcessor.__new__(EventProcessor)
        self.processor.config = self.config
        self.processor.events_in_process = {}
        self.processor.plate_evidence_in_process = {}
        self.event = _event_data()
        self.processor.events_in_process[self.event["id"]] = {
            **self.event,
            "top_score": 0.5,
        }

    def _handle(self, event_data: dict) -> dict:
        chain = _InsertChain()

        with patch.object(Event, "insert", return_value=chain):
            self.processor.handle_object_detection(
                EventStateEnum.update, CAMERA, event_data
            )

        self.assertIsNotNone(chain.updated)
        return chain.updated[Event.data]

    def test_complete_evidence_is_written_atomically(self):
        evidence = {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.87,
            "plate_frame_time": 1000.2,
            "plate_box": (220, 230, 260, 245),
            "plate_conflict": True,
            "plate_variants": [{"plate": "ABC123", "score": 0.87, "count": 3}],
            "plate_crop": None,
        }
        event_data = _event_data(evidence)

        data = self._handle(event_data)

        self.assertEqual(data["recognized_license_plate"], "ABC123")
        self.assertEqual(data["recognized_license_plate_score"], 0.87)
        self.assertEqual(data["plate_frame_time"], 1000.2)
        self.assertEqual(
            data["plate_box"],
            (220 / 640, 230 / 480, 40 / 640, 15 / 480),
        )
        self.assertEqual(data["plate_source"], "snapshot")
        self.assertTrue(data["plate_conflict"])
        self.assertEqual(
            data["plate_variants"],
            [{"plate": "ABC123", "score": 0.87, "count": 3}],
        )
        self.assertIsNone(data["plate_crop"])
        self.assertEqual(set(PLATE_EVIDENCE_FIELDS).issubset(data.keys()), True)

    def test_partial_evidence_does_not_overwrite_complete_evidence(self):
        complete = {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.87,
            "plate_frame_time": 1000.2,
            "plate_box": (220, 230, 260, 245),
        }
        self._handle(_event_data(complete))

        partial = {
            "recognized_license_plate": "XYZ789",
            "recognized_license_plate_score": 0.5,
            "plate_frame_time": None,
            "plate_box": None,
        }

        with self.assertLogs("myVision.events.maintainer", level="WARNING") as logs:
            data = self._handle(_event_data(partial))

        self.assertIn("missing_frame_time", logs.output[0])
        self.assertEqual(data["recognized_license_plate"], "ABC123")
        self.assertEqual(data["plate_frame_time"], 1000.2)

    def test_empty_evidence_does_not_overwrite_complete_evidence(self):
        complete = {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.87,
            "plate_frame_time": 1000.2,
            "plate_box": (220, 230, 260, 245),
        }
        self._handle(_event_data(complete))

        with self.assertNoLogs("myVision.events.maintainer", level="WARNING"):
            data = self._handle(_event_data())

        self.assertEqual(data["recognized_license_plate"], "ABC123")
        self.assertEqual(data["plate_frame_time"], 1000.2)
        self.assertEqual(data["recognized_license_plate_score"], 0.87)

    def test_historical_reversed_event_and_cross_frame_plate(self):
        cases = [
            (
                "1796288483.497393-t30ta9",
                "京M76967",
                (438, 474, 7, 335),
                (200, 430, 260, 460),
                (0, 430, 40, 460),
                1796288495.696193,
            ),
            (
                "1796288463.502427-h7kulp",
                "京K·S0537",
                (48, 473, 530, 247),
                (250, 420, 330, 455),
                (0, 420, 40, 455),
                1796288466.50212,
            ),
        ]

        for event_id, plate, reversed_box, plate_box, edge_box, snapshot_time in cases:
            observations = [
                {
                    "plate": plate,
                    "plate_frame_time": snapshot_time - 1.0,
                    "plate_box": edge_box,
                    "score": 0.99,
                    "area": (edge_box[2] - edge_box[0]) * (edge_box[3] - edge_box[1]),
                    "edge_clipped": True,
                },
                {
                    "plate": plate,
                    "plate_frame_time": snapshot_time + 2.0,
                    "plate_box": plate_box,
                    "score": 0.82,
                    "area": (plate_box[2] - plate_box[0])
                    * (plate_box[3] - plate_box[1]),
                    "edge_clipped": False,
                },
            ]
            best = LicensePlateProcessingMixin._select_best_plate_observation(
                observations, plate
            )
            self.assertIsNotNone(best)

            evidence = {
                "recognized_license_plate": plate,
                "recognized_license_plate_score": best["score"],
                "plate_frame_time": best["plate_frame_time"],
                "plate_box": best["plate_box"],
                "plate_conflict": False,
                "plate_variants": [],
                "plate_crop": None,
            }
            event_data = _event_data(evidence)
            event_data["id"] = event_id
            event_data["frame_time"] = snapshot_time
            event_data["snapshot"]["frame_time"] = snapshot_time
            event_data["snapshot"]["box"] = reversed_box
            self.processor.events_in_process[event_id] = {
                **event_data,
                "top_score": 0.5,
            }

            data = self._handle(event_data)

            x, y, width, height = data["box"]
            self.assertGreater(width, 0)
            self.assertGreater(height, 0)
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)
            self.assertLessEqual(x + width, 1.0)
            self.assertLessEqual(y + height, 1.0)
            self.assertEqual(data["recognized_license_plate"], plate)
            self.assertEqual(data["plate_frame_time"], best["plate_frame_time"])
            self.assertEqual(
                data["plate_box"],
                (
                    plate_box[0] / 640,
                    plate_box[1] / 480,
                    (plate_box[2] - plate_box[0]) / 640,
                    (plate_box[3] - plate_box[1]) / 480,
                ),
            )
            self.assertEqual(data["recognized_license_plate_score"], best["score"])
            self.assertEqual(data["plate_source"], "best_observation")

    def test_thumbnail_keeps_plate_frame_and_reports_source(self):
        obj = _tracked_object()
        plate_observation = {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.88,
            "plate_frame_time": 1.0,
            "plate_box": (220, 230, 260, 245),
        }
        obj.plate_evidence.update(
            {
                **plate_observation,
                "plate_conflict": False,
                "plate_variants": [],
                "plate_crop": None,
            }
        )
        obj.update(
            1.0,
            {
                **_obj_data(),
                "frame_time": 1.0,
                "plate_observation": plate_observation,
            },
            True,
        )
        obj.update(
            2.0,
            {
                **_obj_data(),
                "frame_time": 2.0,
                "score": 0.99,
                "box": (100, 100, 500, 400),
                "area": 120000,
            },
            True,
        )

        self.assertEqual(obj.thumbnail_data["frame_time"], 1.0)

        event_data = _event_data(obj.plate_evidence)
        event_data["frame_time"] = 2.0
        event_data["snapshot"] = dict(obj.thumbnail_data)
        event_data["snapshot"]["frame_time"] = 1.0

        data = self._handle(event_data)

        self.assertEqual(data["snapshot_frame_time"], 1.0)
        self.assertEqual(data["plate_frame_time"], 1.0)
        self.assertEqual(data["plate_source"], "snapshot")
        self.assertEqual(data["recognized_license_plate"], "ABC123")

    def test_unusable_plate_frame_can_be_replaced_with_evidence_retained(self):
        obj = _tracked_object()
        plate_observation = {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.88,
            "plate_frame_time": 1.0,
            "plate_box": (10, 230, 50, 245),
        }
        obj.plate_evidence.update(
            {
                **plate_observation,
                "plate_conflict": False,
                "plate_variants": [],
                "plate_crop": None,
            }
        )
        obj.update(
            1.0,
            {
                **_obj_data(),
                "frame_time": 1.0,
                "box": (0, 100, 300, 300),
                "area": 40000,
                "plate_observation": plate_observation,
            },
            True,
        )
        obj.update(
            2.0,
            {
                **_obj_data(),
                "frame_time": 2.0,
                "score": 0.99,
                "box": (100, 100, 500, 400),
                "area": 120000,
            },
            True,
        )

        self.assertEqual(obj.thumbnail_data["frame_time"], 2.0)

        event_data = _event_data(obj.plate_evidence)
        event_data["frame_time"] = 2.0
        event_data["snapshot"] = dict(obj.thumbnail_data)
        event_data["snapshot"]["frame_time"] = 2.0

        data = self._handle(event_data)

        self.assertEqual(data["snapshot_frame_time"], 2.0)
        self.assertEqual(data["plate_frame_time"], 1.0)
        self.assertEqual(data["plate_source"], "best_observation")
        self.assertEqual(data["recognized_license_plate"], "ABC123")


class TestBestPlateObservation(unittest.TestCase):
    def _observation(self, **overrides):
        observation = {
            "plate": "ABC123",
            "plate_frame_time": 1000.0,
            "plate_box": (10, 10, 50, 30),
            "score": 0.8,
            "area": 800,
            "edge_clipped": False,
        }
        observation.update(overrides)
        return observation

    def test_prefers_non_edge_over_higher_score_edge(self):
        observations = [
            self._observation(score=0.99, edge_clipped=True),
            self._observation(score=0.60, edge_clipped=False),
        ]

        selected = LicensePlateProcessingMixin._select_best_plate_observation(
            observations, "ABC123"
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected["score"], 0.60)
        self.assertFalse(selected["edge_clipped"])

    def test_prefers_larger_area_then_later_frame(self):
        observations = [
            self._observation(score=0.80, area=800, plate_frame_time=1000.0),
            self._observation(score=0.80, area=1200, plate_frame_time=1001.0),
            self._observation(score=0.80, area=1200, plate_frame_time=1002.0),
        ]

        selected = LicensePlateProcessingMixin._select_best_plate_observation(
            observations, "ABC123"
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected["area"], 1200)
        self.assertEqual(selected["plate_frame_time"], 1002.0)

    def test_excludes_incomplete_and_other_plate_observations(self):
        observations = [
            self._observation(plate="XYZ789", score=0.99),
            self._observation(plate_frame_time=None),
            self._observation(plate_box=None),
        ]

        selected = LicensePlateProcessingMixin._select_best_plate_observation(
            observations, "ABC123"
        )

        self.assertIsNone(selected)

    def test_returns_none_without_observations(self):
        self.assertIsNone(
            LicensePlateProcessingMixin._select_best_plate_observation([], "ABC123")
        )


class TestNormalizeBox(unittest.TestCase):
    def test_fixes_inverted_y_coordinates(self):
        self.assertEqual(normalize_box((10, 90, 50, 20), 640, 480), (10, 20, 50, 90))

    def test_fixes_inverted_x_coordinates(self):
        self.assertEqual(normalize_box((90, 10, 20, 50), 640, 480), (20, 10, 90, 50))

    def test_clamps_coordinates_to_frame(self):
        self.assertEqual(
            normalize_box((-10, -20, 700, 500), 640, 480),
            (0, 0, 640, 480),
        )

    def test_rejects_sub_pixel_boxes(self):
        self.assertIsNone(normalize_box((10, 10, 10, 40), 640, 480))
        self.assertIsNone(normalize_box((10, 10, 40, 10), 640, 480))
        self.assertIsNone(normalize_box((10, 10, 40, 40), 0, 480))

    def test_relative_negative_dimensions_render_valid_box(self):
        self.assertEqual(
            relative_box_to_absolute((480, 640), (0.5, 0.5, -0.25, -0.125)),
            (160, 180, 320, 240),
        )


class TestThumbnailPlateSelection(unittest.TestCase):
    def _thumb(
        self,
        frame_time=1.0,
        box=(100, 100, 300, 300),
        area=40000,
        score=0.8,
        plate=None,
    ):
        return {
            "frame_time": frame_time,
            "box": box,
            "area": area,
            "score": score,
            "attributes": [],
            "plate_observation": plate,
        }

    def _plate(self, score=0.8, box=(150, 250, 250, 280)):
        return {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": score,
            "plate_box": box,
        }

    def test_plate_frame_replaces_frame_without_plate(self):
        current = self._thumb(plate=None)
        new = self._thumb(frame_time=1.2, plate=self._plate())

        self.assertTrue(is_better_thumbnail([], current, new, (480, 640)))

    def test_frame_without_plate_does_not_replace_plate_frame(self):
        current = self._thumb(plate=self._plate())
        new = self._thumb(frame_time=1.2, area=100000, score=0.99, plate=None)

        self.assertFalse(is_better_thumbnail([], current, new, (480, 640)))

    def test_both_plate_frames_keep_existing_score_rules(self):
        current = self._thumb(plate=self._plate())
        better = self._thumb(frame_time=1.2, score=0.95, plate=self._plate())
        worse = self._thumb(frame_time=1.2, score=0.70, plate=self._plate())

        self.assertTrue(is_better_thumbnail([], current, better, (480, 640)))
        self.assertFalse(is_better_thumbnail([], current, worse, (480, 640)))

    def test_neither_plate_frame_keeps_existing_rules(self):
        current = self._thumb(plate=None)
        better = self._thumb(frame_time=1.2, score=0.95, plate=None)
        worse = self._thumb(frame_time=1.2, score=0.70, plate=None)

        self.assertTrue(is_better_thumbnail([], current, better, (480, 640)))
        self.assertFalse(is_better_thumbnail([], current, worse, (480, 640)))

    def test_edge_plate_frame_does_not_replace_complete_frame(self):
        current = self._thumb(plate=None)
        new = self._thumb(box=(0, 100, 300, 300), plate=self._plate())

        self.assertFalse(is_better_thumbnail([], current, new, (480, 640)))

    def test_small_plate_frame_does_not_replace_complete_frame(self):
        current = self._thumb(plate=None)
        new = self._thumb(box=(100, 100, 200, 200), area=10000, plate=self._plate())

        self.assertFalse(is_better_thumbnail([], current, new, (480, 640)))

    def test_unusable_plate_frame_can_be_replaced_when_closer(self):
        current = self._thumb(box=(0, 100, 300, 300), area=40000, plate=self._plate())
        new = self._thumb(frame_time=1.2, area=70000, score=0.9, plate=None)

        self.assertTrue(is_better_thumbnail([], current, new, (480, 640)))

    def test_small_current_plate_frame_can_be_replaced_by_large_frame(self):
        current = self._thumb(area=1000, plate=self._plate())
        new = self._thumb(frame_time=1.2, area=20000, plate=None)

        self.assertTrue(
            is_better_thumbnail([], current, new, (480, 640), min_snapshot_area=5000)
        )

    def test_usable_plate_frame_not_replaced_by_larger_frame(self):
        current = self._thumb(area=10000, plate=self._plate())
        new = self._thumb(frame_time=1.2, area=14000, plate=None)

        self.assertFalse(
            is_better_thumbnail([], current, new, (480, 640), min_snapshot_area=5000)
        )


class TestThumbnailFrameConsistency(unittest.TestCase):
    def test_thumbnail_and_clean_snapshot_use_selected_frame(self):
        obj = _tracked_object()
        obj.camera_config.zones = {}
        obj.frame_cache = {
            1.0: {
                "frame": np.zeros((720, 640), dtype=np.uint8),
                "object_id": obj.obj_data["id"],
            }
        }
        plate_observation = {
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.88,
            "plate_frame_time": 1.0,
            "plate_box": (220, 230, 260, 245),
        }
        obj.plate_evidence.update(
            {
                **plate_observation,
                "plate_conflict": False,
                "plate_variants": [],
                "plate_crop": None,
            }
        )
        update_data = {
            **_obj_data(),
            "frame_time": 1.0,
            "plate_observation": plate_observation,
        }

        obj.update(1.0, update_data, True)

        self.assertIsNotNone(obj.thumbnail_data)
        self.assertEqual(obj.thumbnail_data["frame_time"], 1.0)
        self.assertEqual(
            obj.thumbnail_data["plate_observation"]["recognized_license_plate"],
            "ABC123",
        )
        self.assertEqual(
            obj.thumbnail_data["plate_evidence"]["recognized_license_plate"],
            "ABC123",
        )

        with patch(
            "myVision.track.tracked_object.get_snapshot_bytes",
            return_value=(b"image", 1.0),
        ) as snapshot_mock:
            obj.get_thumbnail("webp")
            obj.get_clean_webp()

        frame_times = [call.args[1] for call in snapshot_mock.call_args_list]
        self.assertEqual(frame_times, [1.0, 1.0])


class TestReversedEventBoxRendering(unittest.TestCase):
    def test_event_snapshot_renders_reversed_relative_box(self):
        with tempfile.TemporaryDirectory() as clips_dir:
            event_id = "reversed"
            snapshot_path = os.path.join(clips_dir, f"cam-{event_id}-clean.webp")
            frame = np.zeros((480, 640, 3), dtype=np.uint8)
            cv2.rectangle(frame, (128, 240), (384, 384), (255, 255, 255), -1)
            self.assertTrue(cv2.imwrite(snapshot_path, frame))
            event = SimpleNamespace(
                id=event_id,
                camera="cam",
                label="car",
                data={
                    "box": [0.2, 0.8, 0.4, -0.3],
                    "score": 0.9,
                    "snapshot_area": 48000,
                    "snapshot_frame_time": 1000.0,
                    "attributes": [],
                },
            )

            with patch("myVision.util.file.CLIPS_DIR", clips_dir):
                image_bytes, frame_time = get_event_snapshot_bytes(
                    event,
                    ext="jpg",
                    crop=True,
                    bounding_box=True,
                )

        self.assertIsNotNone(image_bytes)
        self.assertGreater(frame_time, 0)
        image = cv2.imdecode(
            np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR
        )
        self.assertIsNotNone(image)
        self.assertGreater(image.shape[0], 0)
        self.assertGreater(image.shape[1], 0)


class TestEventPlateFile(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.clips_dir = self._tmp.name
        self._clips_patch = patch.object(file_util, "CLIPS_DIR", self.clips_dir)
        self._clips_patch.start()
        self.addCleanup(self._clips_patch.stop)
        self.event = SimpleNamespace(camera=CAMERA, id="1000.0-abcdef")
        self.plate_path = os.path.join(self.clips_dir, "cam-1000.0-abcdef-plate.webp")

    def test_plate_path_uses_camera_event_and_suffix(self):
        self.assertEqual(get_event_plate_path(self.event), self.plate_path)

    def test_plate_bytes_round_trip(self):
        with open(self.plate_path, "wb") as f:
            f.write(b"plate-image")

        self.assertEqual(get_event_plate_bytes(self.event), b"plate-image")

    def test_plate_bytes_missing_or_empty_returns_none(self):
        self.assertIsNone(get_event_plate_bytes(self.event))

        with open(self.plate_path, "wb"):
            pass

        self.assertIsNone(get_event_plate_bytes(self.event))

    def test_delete_plate_success(self):
        with open(self.plate_path, "wb") as f:
            f.write(b"plate-image")

        self.assertTrue(delete_event_plate(self.event))
        self.assertFalse(os.path.exists(self.plate_path))

    def test_delete_plate_missing_returns_false(self):
        self.assertFalse(delete_event_plate(self.event))

    def test_delete_plate_failure_logs_and_returns_false(self):
        os.makedirs(self.plate_path)

        with self.assertLogs("myVision.util.file", level="WARNING") as logs:
            self.assertFalse(delete_event_plate(self.event))

        self.assertIn("Failed to delete plate crop", logs.output[0])
        self.assertTrue(os.path.isdir(self.plate_path))


def _tracked_object_with_frame_cache(
    frame_cache: dict[float, dict],
) -> TrackedObject:
    return TrackedObject(
        _model_config(),
        _camera_config(),
        SimpleNamespace(),
        frame_cache,
        {**_obj_data(), "score_history": [0.9]},
    )


def _plate_frame(
    plate_box: tuple[int, int, int, int] = (220, 230, 300, 260),
) -> tuple[np.ndarray, np.ndarray]:
    x1, y1, x2, y2 = plate_box
    frame_bgr = np.zeros((480, 640, 3), dtype=np.uint8)
    frame_bgr[y1:y2, x1:x2] = (255, 255, 255)
    frame_yuv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2YUV_I420)
    return frame_bgr, frame_yuv


class TestEventPlateCrop(unittest.TestCase):
    def test_writes_raw_plate_crop_with_configured_quality(self):
        plate_box = (220, 230, 300, 260)
        _, frame_yuv = _plate_frame(plate_box)
        frame_time = 1000.2
        obj = _tracked_object_with_frame_cache(
            {frame_time: {"frame": frame_yuv, "object_id": "abcdef"}}
        )
        obj.plate_evidence.update(
            {
                "recognized_license_plate": "ABC123",
                "recognized_license_plate_score": 0.9,
                "plate_frame_time": frame_time,
                "plate_box": plate_box,
            }
        )
        expected_crop = cv2.cvtColor(frame_yuv, cv2.COLOR_YUV2BGR_I420)[
            230:260, 220:300
        ]

        with tempfile.TemporaryDirectory() as clips_dir:
            with (
                patch.object(tracked_object_module, "CLIPS_DIR", clips_dir),
                patch.object(
                    tracked_object_module,
                    "get_image_quality_params",
                    return_value=[cv2.IMWRITE_WEBP_QUALITY, 60],
                ) as quality_mock,
                patch.object(
                    tracked_object_module.cv2,
                    "imencode",
                    return_value=(
                        True,
                        np.frombuffer(b"encoded-plate", dtype=np.uint8),
                    ),
                ) as encode_mock,
            ):
                filename = obj.write_plate_crop_to_disk()

            self.assertEqual(filename, "cam-1000.0-abcdef-plate.webp")
            quality_mock.assert_called_once_with("webp", 60)
            encoded_crop = encode_mock.call_args.args[1]
            np.testing.assert_array_equal(encoded_crop, expected_crop)
            with open(os.path.join(clips_dir, filename), "rb") as f:
                self.assertEqual(f.read(), b"encoded-plate")

        self.assertEqual(obj.plate_evidence["plate_crop"], filename)

    def test_uses_nearest_frame_within_tolerance(self):
        plate_box = (220, 230, 300, 260)
        _, frame_yuv = _plate_frame(plate_box)
        obj = _tracked_object_with_frame_cache(
            {1000.4: {"frame": frame_yuv, "object_id": "abcdef"}}
        )
        obj.plate_evidence.update(
            {
                "recognized_license_plate": "ABC123",
                "plate_frame_time": 1000.2,
                "plate_box": plate_box,
            }
        )

        with tempfile.TemporaryDirectory() as clips_dir:
            with (
                patch.object(tracked_object_module, "CLIPS_DIR", clips_dir),
                patch.object(
                    tracked_object_module.cv2,
                    "imencode",
                    return_value=(
                        True,
                        np.frombuffer(b"encoded-plate", dtype=np.uint8),
                    ),
                ),
            ):
                filename = obj.write_plate_crop_to_disk()

            self.assertEqual(filename, "cam-1000.0-abcdef-plate.webp")
            self.assertTrue(os.path.exists(os.path.join(clips_dir, filename)))

    def test_preserves_existing_plate_crop(self):
        filename = "cam-1000.0-abcdef-plate.webp"
        obj = _tracked_object_with_frame_cache({})
        obj.plate_evidence.update(
            {
                "recognized_license_plate": "ABC123",
                "plate_frame_time": 1000.2,
                "plate_box": (220, 230, 300, 260),
                "plate_crop": filename,
            }
        )

        with tempfile.TemporaryDirectory() as clips_dir:
            with open(os.path.join(clips_dir, filename), "wb") as f:
                f.write(b"existing-plate")

            with (
                patch.object(tracked_object_module, "CLIPS_DIR", clips_dir),
                patch.object(tracked_object_module.cv2, "imencode") as encode_mock,
            ):
                saved = obj.write_plate_crop_to_disk()

            encode_mock.assert_not_called()
            with open(os.path.join(clips_dir, filename), "rb") as f:
                self.assertEqual(f.read(), b"existing-plate")

        self.assertEqual(saved, filename)
        self.assertEqual(obj.plate_evidence["plate_crop"], filename)

    def test_rejects_frame_outside_tolerance(self):
        plate_box = (220, 230, 300, 260)
        _, frame_yuv = _plate_frame(plate_box)
        obj = _tracked_object_with_frame_cache(
            {1001.1: {"frame": frame_yuv, "object_id": "abcdef"}}
        )
        obj.plate_evidence.update(
            {
                "recognized_license_plate": "ABC123",
                "plate_frame_time": 1000.2,
                "plate_box": plate_box,
            }
        )

        with tempfile.TemporaryDirectory() as clips_dir:
            with patch.object(tracked_object_module, "CLIPS_DIR", clips_dir):
                self.assertIsNone(obj.write_plate_crop_to_disk())

            self.assertEqual(os.listdir(clips_dir), [])

    def test_no_plate_observation_does_not_write_file(self):
        obj = _tracked_object_with_frame_cache({})

        with tempfile.TemporaryDirectory() as clips_dir:
            with patch.object(tracked_object_module, "CLIPS_DIR", clips_dir):
                self.assertIsNone(obj.write_plate_crop_to_disk())

            self.assertEqual(os.listdir(clips_dir), [])

        self.assertIsNone(obj.plate_evidence["plate_crop"])

    def test_missing_plate_frame_does_not_write_file(self):
        obj = _tracked_object_with_frame_cache({})
        obj.plate_evidence.update(
            {
                "recognized_license_plate": "ABC123",
                "plate_frame_time": 1000.2,
                "plate_box": (220, 230, 300, 260),
            }
        )

        with tempfile.TemporaryDirectory() as clips_dir:
            with patch.object(tracked_object_module, "CLIPS_DIR", clips_dir):
                self.assertIsNone(obj.write_plate_crop_to_disk())

            self.assertEqual(os.listdir(clips_dir), [])

        self.assertIsNone(obj.plate_evidence["plate_crop"])


class TestEventPlateApi(unittest.IsolatedAsyncioTestCase):
    def _event(self) -> SimpleNamespace:
        return SimpleNamespace(camera=CAMERA, id="1000.0-abcdef")

    async def _call(
        self,
        clips_dir: str,
        params: MediaEventsSnapshotQueryParams,
        event: SimpleNamespace | None = None,
    ):
        request = SimpleNamespace(app=SimpleNamespace())
        with (
            patch.object(file_util, "CLIPS_DIR", clips_dir),
            patch.object(
                media_api.Event,
                "get",
                return_value=event or self._event(),
            ),
            patch.object(
                media_api,
                "require_camera_access",
                new=AsyncMock(return_value=None),
            ),
        ):
            return await media_api.event_plate(request, "1000.0-abcdef", params)

    async def test_returns_plate_image(self):
        with tempfile.TemporaryDirectory() as clips_dir:
            frame = np.full((40, 100, 3), 255, dtype=np.uint8)
            plate_path = os.path.join(clips_dir, "cam-1000.0-abcdef-plate.webp")
            self.assertTrue(cv2.imwrite(plate_path, frame))

            response = await self._call(clips_dir, MediaEventsSnapshotQueryParams())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.media_type, "image/jpeg")
        image = cv2.imdecode(
            np.frombuffer(response.body, dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        self.assertIsNotNone(image)
        self.assertEqual(image.shape[:2], (40, 100))

    async def test_height_and_quality_are_clamped(self):
        with tempfile.TemporaryDirectory() as clips_dir:
            frame = np.full((40, 100, 3), 255, dtype=np.uint8)
            plate_path = os.path.join(clips_dir, "cam-1000.0-abcdef-plate.webp")
            self.assertTrue(cv2.imwrite(plate_path, frame))

            small = await self._call(
                clips_dir,
                MediaEventsSnapshotQueryParams(height=20, quality=500),
            )
            tiny = await self._call(
                clips_dir,
                MediaEventsSnapshotQueryParams(height=-10, quality=-1),
            )

        for response, expected_height in ((small, 20), (tiny, 1)):
            self.assertEqual(response.status_code, 200)
            image = cv2.imdecode(
                np.frombuffer(response.body, dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            self.assertEqual(image.shape[0], expected_height)

    async def test_missing_plate_file_returns_404(self):
        with tempfile.TemporaryDirectory() as clips_dir:
            response = await self._call(clips_dir, MediaEventsSnapshotQueryParams())

        self.assertEqual(response.status_code, 404)

    async def test_unknown_event_returns_404(self):
        request = SimpleNamespace(app=SimpleNamespace())

        with patch.object(media_api.Event, "get", side_effect=DoesNotExist):
            response = await media_api.event_plate(
                request,
                "missing",
                MediaEventsSnapshotQueryParams(),
            )

        self.assertEqual(response.status_code, 404)

    async def test_camera_access_denied_raises_403(self):
        request = SimpleNamespace(app=SimpleNamespace())
        denied = HTTPException(status_code=403, detail="Access denied")

        with (
            patch.object(media_api.Event, "get", return_value=self._event()),
            patch.object(
                media_api,
                "require_camera_access",
                new=AsyncMock(side_effect=denied),
            ),
        ):
            with self.assertRaises(HTTPException) as raised:
                await media_api.event_plate(
                    request,
                    "1000.0-abcdef",
                    MediaEventsSnapshotQueryParams(),
                )

        self.assertEqual(raised.exception.status_code, 403)


class TestEventPlateDeletion(unittest.IsolatedAsyncioTestCase):
    async def test_delete_single_event_removes_plate_crop(self):
        with tempfile.TemporaryDirectory() as clips_dir:
            event = SimpleNamespace(
                camera=CAMERA,
                id="1000.0-abcdef",
                has_snapshot=False,
                delete_instance=MagicMock(),
            )
            plate_path = os.path.join(clips_dir, "cam-1000.0-abcdef-plate.webp")
            with open(plate_path, "wb") as f:
                f.write(b"plate-image")
            request = SimpleNamespace(app=SimpleNamespace(embeddings=None))

            with (
                patch.object(event_api, "CLIPS_DIR", clips_dir),
                patch.object(file_util, "CLIPS_DIR", clips_dir),
                patch.object(event_api.Event, "get", return_value=event),
                patch.object(
                    event_api,
                    "require_camera_access",
                    new=AsyncMock(return_value=None),
                ),
                patch.object(event_api, "Timeline", MagicMock()),
            ):
                result = await event_api.delete_single_event("1000.0-abcdef", request)

            self.assertTrue(result["success"])
            self.assertFalse(os.path.exists(plate_path))
            event.delete_instance.assert_called_once_with()

    async def test_delete_single_event_plate_failure_does_not_block(self):
        with tempfile.TemporaryDirectory() as clips_dir:
            event = SimpleNamespace(
                camera=CAMERA,
                id="1000.0-abcdef",
                has_snapshot=False,
                delete_instance=MagicMock(),
            )
            plate_path = os.path.join(clips_dir, "cam-1000.0-abcdef-plate.webp")
            os.makedirs(plate_path)
            request = SimpleNamespace(app=SimpleNamespace(embeddings=None))

            with (
                patch.object(event_api, "CLIPS_DIR", clips_dir),
                patch.object(file_util, "CLIPS_DIR", clips_dir),
                patch.object(event_api.Event, "get", return_value=event),
                patch.object(
                    event_api,
                    "require_camera_access",
                    new=AsyncMock(return_value=None),
                ),
                patch.object(event_api, "Timeline", MagicMock()),
                self.assertLogs("myVision.util.file", level="WARNING"),
            ):
                result = await event_api.delete_single_event("1000.0-abcdef", request)

            self.assertTrue(result["success"])
            self.assertTrue(os.path.isdir(plate_path))
            event.delete_instance.assert_called_once_with()

    def test_bulk_expiry_deletes_all_plate_crops(self):
        events = [
            SimpleNamespace(camera=CAMERA, id=f"1000.0-event{i}") for i in range(3)
        ]

        with tempfile.TemporaryDirectory() as clips_dir:
            with patch.object(file_util, "CLIPS_DIR", clips_dir):
                for event in events:
                    with open(
                        os.path.join(
                            clips_dir,
                            f"cam-{event.id}-plate.webp",
                        ),
                        "wb",
                    ) as f:
                        f.write(b"plate-image")

                for event in events:
                    self.assertTrue(delete_event_snapshot(event))

            self.assertEqual(os.listdir(clips_dir), [])


if __name__ == "__main__":
    unittest.main()
