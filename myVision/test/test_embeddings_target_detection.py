"""Tests for pause frame candidate detection requests and dispatch."""

import base64
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
import zmq

from myVision.comms import embeddings_updater
from myVision.comms.embeddings_updater import (
    EmbeddingsRequestor,
    EmbeddingsResponder,
)
from myVision.data_processing.common.face.detector import DetectionResult
from myVision.data_processing.common.target_candidates import (
    FACE_KIND,
    PLATE_KIND,
    TARGET_CANDIDATE_TIMEOUT_MS,
)
from myVision.data_processing.real_time.face import FaceRealTimeProcessor
from myVision.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)
from myVision.embeddings import EmbeddingsContext
from myVision.embeddings.maintainer import EmbeddingMaintainer


class StubFaceProcessor(FaceRealTimeProcessor):
    def __init__(self, detections: list[DetectionResult]) -> None:
        self.detections = detections
        self.images = []

    def detect_faces(self, image, threshold=None):
        self.images.append(image.copy())
        return self.detections


class FailingOnceFaceProcessor(StubFaceProcessor):
    def __init__(self, detections: list[DetectionResult]) -> None:
        super().__init__(detections)
        self.failures_remaining = 1

    def detect_faces(self, image, threshold=None):
        if self.failures_remaining:
            self.failures_remaining -= 1
            raise RuntimeError("face detector failed")

        return super().detect_faces(image, threshold)


class StubPlateProcessor(LicensePlateRealTimeProcessor):
    def __init__(self, detections) -> None:
        self.detections = list(detections)

    def _detect_license_plate_candidates(self, camera, image):
        if not self.detections:
            return []

        result = self.detections.pop(0)

        if isinstance(result, Exception):
            raise result

        return result


def _encode(image: np.ndarray) -> str:
    ok, buffer = cv2.imencode(".jpg", image)
    assert ok
    return base64.b64encode(buffer.tobytes()).decode("ascii")


def _face_row(box=(40, 50, 120, 150), confidence=0.9) -> DetectionResult:
    x1, y1, x2, y2 = box
    return DetectionResult(
        face=box,
        landmarks=(
            (x1 + 10.0, y1 + 10.0),
            (x2 - 10.0, y1 + 10.0),
            ((x1 + x2) / 2, (y1 + y2) / 2),
            (x1 + 10.0, y2 - 10.0),
            (x2 - 10.0, y2 - 10.0),
        ),
        confidence=confidence,
    )


def _maintainer(*processors) -> EmbeddingMaintainer:
    maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
    maintainer.realtime_processors = list(processors)
    return maintainer


class TestFaceRecognitionResult(unittest.TestCase):
    def _processor(self, classified) -> FaceRealTimeProcessor:
        processor = FaceRealTimeProcessor.__new__(FaceRealTimeProcessor)
        processor.face_detector = Mock()
        processor.face_detector.detect.return_value = _face_row(box=(10, 10, 110, 130))
        processor.recognizer = Mock()
        processor.recognizer.classify.return_value = classified
        processor.face_config = Mock(unknown_score=0.8)
        return processor

    def test_low_confidence_is_marked_unknown(self):
        processor = self._processor(("Alice", np.float32(0.6)))
        image = np.full((160, 160, 3), 127, np.uint8)

        result = processor.handle_request("recognize_face", {"image": _encode(image)})

        self.assertIsInstance(result["is_unknown"], bool)
        self.assertIsInstance(result["score"], float)
        self.assertTrue(result["is_unknown"])
        self.assertEqual(result["face_name"], "unknown")
        json.dumps(result)

    def test_confident_match_is_not_unknown(self):
        processor = self._processor(("Alice", np.float32(0.95)))
        image = np.full((160, 160, 3), 127, np.uint8)

        result = processor.handle_request("recognize_face", {"image": _encode(image)})

        self.assertIsInstance(result["is_unknown"], bool)
        self.assertIsInstance(result["score"], float)
        self.assertFalse(result["is_unknown"])
        self.assertEqual(result["face_name"], "Alice")
        json.dumps(result)


class TestDetectTargetDispatch(unittest.TestCase):
    @staticmethod
    def _configure_camera(maintainer, min_area=1000):
        camera = Mock()
        camera.lpr.min_area = min_area
        maintainer.config = Mock()
        maintainer.config.cameras = {"front_door": camera}
        return maintainer

    def _plate_candidates(
        self,
        image,
        hosts,
        detections,
        min_area=1000,
        detect_width=None,
        detect_height=None,
    ):
        maintainer = self._configure_camera(
            _maintainer(StubPlateProcessor(detections)), min_area
        )
        source_height, source_width = image.shape[:2]

        result = maintainer._detect_targets(
            {
                "types": [PLATE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "stream_type": "main",
                        "image": _encode(image),
                        "camera": "front_door",
                        "source_width": source_width,
                        "source_height": source_height,
                        "detect_width": detect_width or source_width,
                        "detect_height": detect_height or source_height,
                        "hosts": hosts,
                    }
                ],
            }
        )

        return result["frames"][0]["candidates"]

    def test_returns_scored_face_candidates_with_source_crops(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 400, 300],
            "approximate": False,
        }
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "stream_type": "main",
                        "image": _encode(image),
                        "hosts": [host],
                    }
                ],
            }
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["unavailable_types"], [])
        frame = result["frames"][0]
        self.assertEqual((frame["width"], frame["height"]), (400, 300))
        self.assertEqual(frame["candidates"][0]["kind"], FACE_KIND)
        self.assertEqual(frame["candidates"][0]["box"], [40, 50, 120, 150])
        self.assertEqual(
            frame["candidates"][0]["normalized_box"], [0.1, 0.1667, 0.3, 0.5]
        )
        self.assertEqual(frame["candidates"][0]["selection_box"], [24, 30, 136, 170])
        self.assertEqual(frame["candidates"][0]["crop_width"], 112)
        self.assertEqual(frame["candidates"][0]["crop_height"], 140)

        crop = cv2.imdecode(
            np.frombuffer(
                base64.b64decode(frame["candidates"][0]["crop"]), dtype=np.uint8
            ),
            cv2.IMREAD_COLOR,
        )
        self.assertEqual(crop.shape[:2], (140, 112))

    def test_detects_faces_and_plates_in_the_same_frame(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        person_host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 400, 300],
            "approximate": False,
        }
        vehicle_host = {
            "event_id": "event-2",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [150, 50, 350, 250],
            "approximate": False,
        }
        maintainer = _maintainer(
            StubFaceProcessor([_face_row()]),
            StubPlateProcessor([[((100, 260, 300, 340), 0.8)]]),
        )
        self._configure_camera(maintainer)

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND, PLATE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "stream_type": "main",
                        "image": _encode(image),
                        "camera": "front_door",
                        "source_width": 400,
                        "source_height": 300,
                        "detect_width": 400,
                        "detect_height": 300,
                        "hosts": [person_host, vehicle_host],
                    }
                ],
            }
        )

        candidates = result["frames"][0]["candidates"]
        self.assertEqual(
            {candidate["kind"] for candidate in candidates}, {FACE_KIND, PLATE_KIND}
        )
        plate = next(
            candidate for candidate in candidates if candidate["kind"] == PLATE_KIND
        )
        self.assertEqual(plate["host"], vehicle_host)
        self.assertEqual(plate["box"], [200, 180, 300, 220])
        self.assertTrue(
            all(0.0 <= candidate["score"] <= 1.0 for candidate in candidates)
        )

    def test_plate_outside_vehicle_host_is_dropped(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 100, 300, 250],
            "approximate": False,
        }

        candidates = self._plate_candidates(
            image,
            [host],
            [[((120, 0, 320, 80), 0.9)]],
        )

        self.assertEqual(candidates, [])

    def test_plate_inside_another_vehicle_is_excluded(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 100, 300, 250],
            "approximate": False,
        }
        other = {
            "event_id": "event-2",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [150, 180, 250, 230],
            "approximate": False,
        }
        detections = [[((120, 160, 320, 240), 0.9)]]

        self.assertEqual(
            self._plate_candidates(image, [host, other], [detections[0], []]),
            [],
        )
        accepted = self._plate_candidates(image, [host], detections)
        self.assertEqual(accepted[0]["box"], [160, 180, 260, 220])

    def test_plate_edge_retry_uses_expanded_vehicle_crop(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        host = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 300, 300, 500],
            "approximate": False,
        }

        candidates = self._plate_candidates(
            image,
            [host],
            [
                [((150, 350, 250, 400), 0.95)],
                [((250, 420, 350, 470), 0.90)],
            ],
        )

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["box"], [185, 480, 235, 505])
        self.assertEqual(candidates[0]["host"], host)

    def test_plate_min_area_uses_detect_pixel_area(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 100, 300, 250],
            "approximate": False,
        }
        detections = [[((120, 160, 320, 240), 0.9)]]

        self.assertEqual(
            self._plate_candidates(
                image,
                [host],
                detections,
                min_area=1001,
                detect_width=200,
                detect_height=150,
            ),
            [],
        )
        accepted = self._plate_candidates(
            image,
            [host],
            detections,
            min_area=1000,
            detect_width=200,
            detect_height=150,
        )
        self.assertEqual(accepted[0]["box"], [160, 180, 260, 220])

    def test_rejected_plate_host_continues_to_next_vehicle(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        first = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 20, 300, 150],
            "approximate": False,
        }
        second = {
            "event_id": "event-2",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 180, 300, 290],
            "approximate": False,
        }

        candidates = self._plate_candidates(
            image,
            [first, second],
            [
                [((120, 0, 320, 40), 0.9)],
                [((140, 100, 260, 160), 0.85)],
            ],
        )

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["host"], second)
        self.assertEqual(candidates[0]["box"], [170, 230, 230, 260])

    def test_attaches_event_host_metadata_to_candidates_and_frame(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [20, 20, 200, 250],
            "approximate": False,
        }
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "stream_type": "main",
                        "image": _encode(image),
                        "hosts": [host],
                        "host_sources": {FACE_KIND: "event"},
                        "host_errors": {},
                        "no_host_types": [],
                        "hosts_truncated": False,
                    }
                ],
            }
        )

        frame = result["frames"][0]
        candidate = frame["candidates"][0]

        self.assertEqual(candidate["host"], host)
        self.assertEqual(candidate["verification"], "host_gated")
        self.assertEqual(frame["hosts"], [host])
        self.assertEqual(frame["host_sources"], {FACE_KIND: "event"})
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [])
        self.assertFalse(frame["hosts_truncated"])
        self.assertEqual(frame["detection_errors"], {})

    def test_attaches_ondemand_host_with_null_event_id(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": None,
            "label": "person",
            "kind": "person",
            "source": "ondemand",
            "box": [20, 20, 200, 250],
            "approximate": True,
        }
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [host],
                        "host_sources": {FACE_KIND: "ondemand"},
                        "host_errors": {},
                        "no_host_types": [],
                        "hosts_truncated": False,
                    }
                ],
            }
        )

        candidate = result["frames"][0]["candidates"][0]
        self.assertIsNone(candidate["host"]["event_id"])
        self.assertEqual(candidate["host"]["source"], "ondemand")
        self.assertTrue(candidate["host"]["approximate"])
        self.assertEqual(candidate["verification"], "host_gated")

    def test_face_outside_person_host_is_dropped(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [300, 200, 390, 290],
            "approximate": False,
        }
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [host],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(frame["candidates"], [])
        self.assertEqual(frame["score"], 0.0)

    def test_face_detection_runs_inside_person_host_crop(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [30, 40, 230, 270],
            "approximate": False,
        }
        processor = StubFaceProcessor([_face_row(box=(10, 10, 90, 110))])
        maintainer = _maintainer(processor)

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [host],
                    }
                ],
            }
        )

        candidate = result["frames"][0]["candidates"][0]
        self.assertEqual(candidate["box"], [40, 50, 120, 150])
        self.assertEqual(candidate["host"], host)
        self.assertEqual(processor.images[0].shape[:2], (230, 200))

    def test_face_landmarks_map_to_source_coordinates(self):
        detection = _face_row(box=(10, 10, 90, 110))

        mapped = EmbeddingMaintainer._map_face_detection(detection, 30, 40)

        self.assertEqual(mapped.face, (40, 50, 120, 150))
        self.assertEqual(mapped.landmarks[0], (50.0, 60.0))
        self.assertEqual(mapped.landmarks[2], (80.0, 100.0))
        self.assertEqual(mapped.confidence, detection.confidence)

    def test_face_crossing_host_boundary_needs_eighty_percent_inside(self):
        image = np.full((400, 500, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [100, 100, 300, 300],
            "approximate": False,
        }

        for box, expected in (
            ((100, 0, 210, 200), 1),
            ((100, 0, 225, 200), 1),
            ((100, 0, 240, 200), 0),
        ):
            with self.subTest(box=box):
                processor = StubFaceProcessor([_face_row(box=box)])
                maintainer = _maintainer(processor)

                result = maintainer._detect_targets(
                    {
                        "types": [FACE_KIND],
                        "frames": [
                            {
                                "index": 0,
                                "frame_time": 1000.0,
                                "image": _encode(image),
                                "hosts": [host],
                            }
                        ],
                    }
                )

                self.assertEqual(len(result["frames"][0]["candidates"]), expected)

    def test_face_detection_skips_non_person_hosts(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [20, 20, 200, 250],
            "approximate": False,
        }
        processor = StubFaceProcessor([_face_row()])
        maintainer = _maintainer(processor)

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [host],
                    }
                ],
            }
        )

        self.assertEqual(result["frames"][0]["candidates"], [])
        self.assertEqual(processor.images, [])

    def test_frames_without_hosts_return_no_face_candidates(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(frame["candidates"], [])
        self.assertEqual(frame["score"], 0.0)
        self.assertEqual(frame["hosts"], [])
        self.assertEqual(frame["host_sources"], {})
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [])
        self.assertFalse(frame["hosts_truncated"])
        self.assertEqual(frame["detection_errors"], {})

    def test_empty_candidates_still_return_host_metadata(self):
        image = np.full((100, 100, 3), 127, np.uint8)
        host = {
            "event_id": None,
            "label": "person",
            "kind": "person",
            "source": "ondemand",
            "box": [10, 10, 80, 90],
            "approximate": False,
        }
        maintainer = _maintainer(StubFaceProcessor([]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [host],
                        "host_sources": {FACE_KIND: "ondemand"},
                        "no_host_types": [],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(frame["candidates"], [])
        self.assertEqual(frame["hosts"], [host])
        self.assertEqual(frame["host_sources"], {FACE_KIND: "ondemand"})

    def test_frames_are_sorted_by_best_candidate_score(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        encoded = _encode(image)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 400, 300],
            "approximate": False,
        }
        maintainer = _maintainer(StubFaceProcessor([_face_row(box=(20, 20, 60, 70))]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1001.0,
                        "image": encoded,
                        "hosts": [host],
                    },
                    {
                        "index": 1,
                        "frame_time": 1000.0,
                        "image": encoded,
                        "hosts": [host],
                    },
                ],
            }
        )

        # the stubbed detector returns the same face for both frames, so the
        # earlier frame wins the score tie
        self.assertEqual(
            [frame["frame_time"] for frame in result["frames"]], [1000.0, 1001.0]
        )

    def test_no_host_state_is_separate_from_detection_failures(self):
        image = np.full((100, 100, 3), 127, np.uint8)
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [],
                        "host_sources": {FACE_KIND: "event"},
                        "host_errors": {},
                        "no_host_types": [FACE_KIND],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(result["unavailable_types"], [])
        self.assertEqual(frame["candidates"], [])
        self.assertEqual(frame["no_host_types"], [FACE_KIND])
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["detection_errors"], {})

    def test_host_source_failure_is_not_reported_as_no_host(self):
        image = np.full((100, 100, 3), 127, np.uint8)
        maintainer = _maintainer(StubFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [],
                        "host_sources": {FACE_KIND: "ondemand"},
                        "host_errors": {FACE_KIND: "timeout"},
                        "no_host_types": [],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(result["unavailable_types"], [])
        self.assertEqual(frame["candidates"], [])
        self.assertEqual(frame["host_errors"], {FACE_KIND: "timeout"})
        self.assertEqual(frame["no_host_types"], [])
        self.assertEqual(frame["detection_errors"], {})

    def test_missing_target_detector_is_reported_as_unavailable(self):
        image = np.full((100, 100, 3), 127, np.uint8)
        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 100, 100],
            "approximate": False,
        }
        maintainer = _maintainer()

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [host],
                        "host_sources": {FACE_KIND: "event"},
                        "host_errors": {},
                        "no_host_types": [],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(result["unavailable_types"], [FACE_KIND])
        self.assertEqual(frame["candidates"], [])
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [])
        self.assertEqual(frame["detection_errors"], {})

    def test_face_detection_error_does_not_stop_other_hosts(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        first_host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 150, 150],
            "approximate": False,
        }
        second_host = {
            "event_id": "event-2",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [200, 0, 400, 300],
            "approximate": False,
        }
        maintainer = _maintainer(FailingOnceFaceProcessor([_face_row()]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "hosts": [first_host, second_host],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(len(frame["candidates"]), 1)
        self.assertEqual(frame["candidates"][0]["host"], second_host)
        self.assertEqual(
            frame["detection_errors"], {FACE_KIND: "face_detection_failed"}
        )
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [])

    def test_plate_detection_error_does_not_stop_other_hosts(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        first_host = {
            "event_id": "event-1",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 20, 300, 150],
            "approximate": False,
        }
        second_host = {
            "event_id": "event-2",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [100, 180, 300, 290],
            "approximate": False,
        }
        maintainer = self._configure_camera(
            _maintainer(
                StubPlateProcessor(
                    [
                        RuntimeError("plate detector failed"),
                        [((140, 100, 260, 160), 0.85)],
                    ]
                )
            )
        )

        result = maintainer._detect_targets(
            {
                "types": [PLATE_KIND],
                "frames": [
                    {
                        "index": 0,
                        "frame_time": 1000.0,
                        "image": _encode(image),
                        "camera": "front_door",
                        "source_width": 400,
                        "source_height": 300,
                        "detect_width": 400,
                        "detect_height": 300,
                        "hosts": [first_host, second_host],
                    }
                ],
            }
        )

        frame = result["frames"][0]
        self.assertEqual(len(frame["candidates"]), 1)
        self.assertEqual(frame["candidates"][0]["box"], [170, 230, 230, 260])
        self.assertEqual(frame["candidates"][0]["host"], second_host)
        self.assertEqual(
            frame["detection_errors"], {PLATE_KIND: "plate_detection_failed"}
        )
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [])

    def test_host_detection_budget_processes_hosts_within_two_seconds(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        first_host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 200, 300],
            "approximate": False,
        }
        second_host = {
            "event_id": "event-2",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [200, 0, 400, 300],
            "approximate": False,
        }
        processor = StubFaceProcessor([_face_row()])
        maintainer = _maintainer(processor)

        with patch(
            "myVision.embeddings.maintainer.time.monotonic",
            side_effect=[0.0, 0.5, 1.9],
        ):
            result = maintainer._detect_targets(
                {
                    "types": [FACE_KIND],
                    "frames": [
                        {
                            "index": 0,
                            "frame_time": 1000.0,
                            "image": _encode(image),
                            "hosts": [first_host, second_host],
                        }
                    ],
                }
            )

        frame = result["frames"][0]
        self.assertEqual(len(frame["candidates"]), 2)
        self.assertEqual(len(processor.images), 2)
        self.assertEqual(frame["hosts_skipped"], 0)
        self.assertFalse(frame["hosts_truncated"])

    def test_host_detection_budget_skips_remaining_hosts(self):
        image = np.full((300, 400, 3), 127, np.uint8)
        person_host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [0, 0, 200, 300],
            "approximate": False,
        }
        vehicle_host = {
            "event_id": "event-2",
            "label": "car",
            "kind": "vehicle",
            "source": "event",
            "box": [200, 0, 400, 300],
            "approximate": False,
        }
        face_processor = StubFaceProcessor([_face_row()])
        plate_processor = StubPlateProcessor([[((40, 50, 120, 150), 0.9)]])
        maintainer = self._configure_camera(
            _maintainer(face_processor, plate_processor)
        )

        with patch(
            "myVision.embeddings.maintainer.time.monotonic",
            side_effect=[10.0, 10.5, 12.0],
        ):
            result = maintainer._detect_targets(
                {
                    "types": [FACE_KIND, PLATE_KIND],
                    "frames": [
                        {
                            "index": 0,
                            "frame_time": 1000.0,
                            "image": _encode(image),
                            "camera": "front_door",
                            "source_width": 400,
                            "source_height": 300,
                            "detect_width": 400,
                            "detect_height": 300,
                            "hosts": [person_host, vehicle_host],
                        }
                    ],
                }
            )

        frame = result["frames"][0]
        self.assertEqual(len(frame["candidates"]), 1)
        self.assertEqual(frame["candidates"][0]["kind"], FACE_KIND)
        self.assertEqual(frame["hosts_skipped"], 1)
        self.assertTrue(frame["hosts_truncated"])
        self.assertEqual(frame["detection_errors"], {})
        self.assertEqual(len(plate_processor.detections), 1)

    def test_reports_types_without_a_loaded_model(self):
        image = np.full((100, 100, 3), 127, np.uint8)
        maintainer = _maintainer(StubFaceProcessor([]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND, PLATE_KIND],
                "frames": [{"index": 0, "frame_time": 1000.0, "image": _encode(image)}],
            }
        )

        self.assertEqual(result["unavailable_types"], [PLATE_KIND])

    def test_invalid_frame_reports_an_error_without_failing_the_request(self):
        maintainer = _maintainer(StubFaceProcessor([]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [{"index": 3, "frame_time": 1000.0, "image": "not-base64"}],
            }
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["frames"][0]["error"], "Invalid image data")
        self.assertEqual(result["frames"][0]["candidates"], [])

    def test_frame_count_is_limited(self):
        image = np.zeros((50, 50, 3), np.uint8)
        encoded = _encode(image)
        maintainer = _maintainer(StubFaceProcessor([]))

        result = maintainer._detect_targets(
            {
                "types": [FACE_KIND],
                "frames": [
                    {"index": index, "frame_time": float(index), "image": encoded}
                    for index in range(8)
                ],
            }
        )

        self.assertEqual(len(result["frames"]), 5)


class TestEmbeddingsContextDetection(unittest.TestCase):
    def setUp(self):
        self.context = EmbeddingsContext.__new__(EmbeddingsContext)
        self.context.requestor = Mock()

    def test_sends_encoded_frames_and_bounds_the_wait(self):
        self.context.requestor.send_data.return_value = {
            "success": True,
            "frames": [],
        }

        result = self.context.detect_targets(
            [
                {
                    "frame_time": 1000.0,
                    "stream_type": "main",
                    "image": b"frame-bytes",
                }
            ],
            [FACE_KIND],
        )

        self.assertTrue(result["success"])
        topic, payload = self.context.requestor.send_data.call_args.args
        self.assertEqual(topic, "detect_targets")
        self.assertEqual(payload["types"], [FACE_KIND])
        self.assertEqual(payload["frames"][0]["index"], 0)
        self.assertEqual(payload["frames"][0]["stream_type"], "main")
        self.assertEqual(
            base64.b64decode(payload["frames"][0]["image"]), b"frame-bytes"
        )
        self.assertEqual(
            self.context.requestor.send_data.call_args.kwargs,
            {"timeout_ms": TARGET_CANDIDATE_TIMEOUT_MS},
        )
        self.assertEqual(
            set(payload["frames"][0]),
            {"index", "frame_time", "stream_type", "image"},
        )

    def test_forwards_host_and_dimension_metadata(self):
        self.context.requestor.send_data.return_value = {
            "success": True,
            "frames": [],
        }

        host = {
            "event_id": "event-1",
            "label": "person",
            "kind": "person",
            "source": "event",
            "box": [10, 20, 110, 220],
            "approximate": False,
        }

        self.context.detect_targets(
            [
                {
                    "frame_time": 1000.0,
                    "stream_type": "main",
                    "image": b"frame-bytes",
                    "camera": "front_door",
                    "source_width": 1920,
                    "source_height": 1080,
                    "detect_width": 640,
                    "detect_height": 360,
                    "hosts": [host],
                    "host_sources": {FACE_KIND: "event"},
                    "host_errors": {},
                    "no_host_types": [],
                    "hosts_truncated": False,
                }
            ],
            [FACE_KIND],
        )

        _, payload = self.context.requestor.send_data.call_args.args
        frame = payload["frames"][0]

        self.assertEqual(frame["camera"], "front_door")
        self.assertEqual(frame["source_width"], 1920)
        self.assertEqual(frame["source_height"], 1080)
        self.assertEqual(frame["detect_width"], 640)
        self.assertEqual(frame["detect_height"], 360)
        self.assertEqual(frame["hosts"], [host])
        self.assertEqual(frame["host_sources"], {FACE_KIND: "event"})
        self.assertEqual(frame["host_errors"], {})
        self.assertEqual(frame["no_host_types"], [])
        self.assertFalse(frame["hosts_truncated"])

    def test_recognize_plate_forwards_source_dimensions(self):
        self.context.requestor.send_data.return_value = {"success": True}

        result = self.context.recognize_plate(
            b"crop-bytes",
            "front_door",
            source_width=1920,
            source_height=1080,
        )

        self.assertTrue(result["success"])
        topic, payload = self.context.requestor.send_data.call_args.args
        self.assertEqual(topic, "recognize_plate")
        self.assertEqual(base64.b64decode(payload["image"]), b"crop-bytes")
        self.assertEqual(payload["camera"], "front_door")
        self.assertEqual(payload["source_width"], 1920)
        self.assertEqual(payload["source_height"], 1080)

    def test_recognize_plate_omits_missing_source_dimensions(self):
        self.context.requestor.send_data.return_value = {"success": True}

        self.context.recognize_plate(b"crop-bytes", "front_door")

        _, payload = self.context.requestor.send_data.call_args.args
        self.assertNotIn("source_width", payload)
        self.assertNotIn("source_height", payload)

    def test_returns_none_when_the_request_times_out(self):
        self.context.requestor.send_data.return_value = ""

        self.assertIsNone(self.context.detect_targets([], [FACE_KIND]))

    def test_register_face_batch_encodes_every_sample(self):
        self.context.requestor.send_data.return_value = {"success": True}

        result = self.context.register_face_batch("Alice", [b"one", b"two", b"three"])

        self.assertTrue(result["success"])
        topic, payload = self.context.requestor.send_data.call_args.args
        self.assertEqual(topic, "register_face_batch")
        self.assertEqual(payload["face_name"], "Alice")
        self.assertEqual(
            [base64.b64decode(image) for image in payload["images"]],
            [b"one", b"two", b"three"],
        )


class TestDetectTargetsOverZMQ(unittest.TestCase):
    def test_round_trip_returns_candidate_structure(self):
        image = np.full((120, 160, 3), 127, np.uint8)
        maintainer = _maintainer(StubFaceProcessor([_face_row((20, 20, 80, 90))]))

        def handler(topic, data):
            if topic == "detect_targets":
                return maintainer._detect_targets(data)
            return None

        with tempfile.TemporaryDirectory() as tmp:
            address = f"ipc://{os.path.join(tmp, 'embeddings')}"

            with patch.object(embeddings_updater, "SOCKET_REP_REQ", address):
                responder = EmbeddingsResponder()
                requestor = EmbeddingsRequestor()

            stop = threading.Event()

            def serve() -> None:
                while not stop.is_set():
                    responder.check_for_request(handler)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()

            try:
                response = requestor.send_data(
                    "detect_targets",
                    {
                        "types": [FACE_KIND],
                        "frames": [
                            {
                                "index": 0,
                                "frame_time": 1000.0,
                                "stream_type": "main",
                                "image": base64.b64encode(
                                    cv2.imencode(".jpg", image)[1].tobytes()
                                ).decode("ascii"),
                                "hosts": [
                                    {
                                        "event_id": "event-1",
                                        "label": "person",
                                        "kind": "person",
                                        "source": "event",
                                        "box": [0, 0, 160, 120],
                                        "approximate": False,
                                    }
                                ],
                            }
                        ],
                    },
                    timeout_ms=2000,
                )
            finally:
                stop.set()
                thread.join(timeout=2)
                requestor.stop()
                responder.stop()

        self.assertIsInstance(response, dict)
        self.assertTrue(response["success"])
        self.assertEqual(response["frames"][0]["candidates"][0]["kind"], FACE_KIND)

    def test_timeout_resets_the_request_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            address = f"ipc://{os.path.join(tmp, 'unresponsive')}"
            context = zmq.Context()
            server = context.socket(zmq.REP)
            server.bind(address)

            with patch.object(embeddings_updater, "SOCKET_REP_REQ", address):
                requestor = EmbeddingsRequestor()

            original_socket = requestor.socket
            result = requestor.send_data("detect_targets", {}, timeout_ms=50)

            self.assertEqual(result, "")
            self.assertIsNot(requestor.socket, original_socket)

            requestor.stop()
            server.close(linger=0)
            context.destroy(linger=0)


if __name__ == "__main__":
    unittest.main()
