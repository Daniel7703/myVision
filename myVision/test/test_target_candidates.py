"""Tests for face and license plate target candidate construction."""

import unittest
from types import SimpleNamespace

import cv2
import numpy as np

from myVision.data_processing.common.face.detector import DetectionResult
from myVision.data_processing.common.license_plate.mixin import (
    LicensePlateProcessingMixin,
)
from myVision.data_processing.common.target_candidates import (
    FACE_KIND,
    HOST_SOURCE_EVENT,
    HOST_SOURCE_ONDEMAND,
    LICENSE_PLATE_LABEL,
    PERSON_HOST_KIND,
    PLATE_KIND,
    VEHICLE_HOST_KIND,
    TargetCandidate,
    TargetHost,
    build_candidate,
    build_event_host,
    build_face_candidates,
    build_plate_candidates,
    candidate_score,
    expand_box,
    exposure_score,
    host_detection_enabled,
    host_kind_for_label,
    map_box_to_source,
    normalized_box,
    polygon_to_box,
    resize_for_detection,
    runtime_vehicle_labels,
    select_hosts,
    selection_padding,
    sharpness_score,
    sort_candidates,
    sort_hosts,
    source_area_to_detect,
)


class TestDetectionScaling(unittest.TestCase):
    def test_caps_face_detection_height(self):
        image = np.zeros((2160, 3840, 3), np.uint8)

        resized, scale = resize_for_detection(image, max_height=1080)

        self.assertEqual(resized.shape[:2], (1080, 1920))
        self.assertAlmostEqual(scale, 0.5)

    def test_caps_plate_detection_long_side(self):
        image = np.zeros((800, 1200, 3), np.uint8)

        resized, scale = resize_for_detection(image, max_side=960)

        self.assertEqual(resized.shape[:2], (640, 960))
        self.assertAlmostEqual(scale, 0.8)

    def test_small_images_are_not_resized(self):
        image = np.zeros((480, 640, 3), np.uint8)

        resized, scale = resize_for_detection(image, max_height=1080, max_side=960)

        self.assertIs(resized, image)
        self.assertEqual(scale, 1.0)

    def test_maps_4k_detection_boxes_back_within_one_pixel(self):
        scale = 1080 / 2160
        detection_box = (101, 203, 157, 261)

        mapped = map_box_to_source(detection_box, scale, 3840, 2160)

        self.assertLessEqual(abs(mapped[0] - 202), 1)
        self.assertLessEqual(abs(mapped[1] - 406), 1)
        self.assertLessEqual(abs(mapped[2] - 314), 1)
        self.assertLessEqual(abs(mapped[3] - 522), 1)

    def test_mapped_boxes_are_clamped_to_the_image(self):
        self.assertEqual(
            map_box_to_source((-10, -10, 5000, 5000), 1.0, 640, 480),
            (0, 0, 640, 480),
        )


class TestAreaScaling(unittest.TestCase):
    def test_same_size_is_unchanged(self):
        self.assertEqual(
            source_area_to_detect(20000, 1000, 500, 1000, 500),
            20000.0,
        )

    def test_upscaled_detect_area(self):
        self.assertEqual(
            source_area_to_detect(20000, 1000, 500, 2000, 1000),
            80000.0,
        )

    def test_downscaled_detect_area(self):
        self.assertAlmostEqual(
            source_area_to_detect(80000, 4000, 2000, 1000, 500),
            5000.0,
        )

    def test_aspect_ratio_change_applies_both_axes(self):
        self.assertAlmostEqual(
            source_area_to_detect(32400, 1920, 1080, 640, 640),
            6400.0,
        )

    def test_invalid_dimensions_return_source_area(self):
        for dimensions in (
            (0, 500, 1000, 500),
            (1000, 0, 1000, 500),
            (1000, 500, 0, 500),
            (1000, 500, 1000, 0),
            (-1000, 500, 1000, 500),
        ):
            with self.subTest(dimensions=dimensions):
                self.assertEqual(
                    source_area_to_detect(20000, *dimensions),
                    20000.0,
                )

    def test_zero_or_negative_area_is_zero(self):
        self.assertEqual(source_area_to_detect(0, 1000, 500, 1000, 500), 0.0)
        self.assertEqual(source_area_to_detect(-5, 1000, 500, 1000, 500), 0.0)

    def test_area_boundary_against_min_area(self):
        at_limit = source_area_to_detect(1800, 1920, 1080, 640, 360)
        below_limit = source_area_to_detect(1799, 1920, 1080, 640, 360)

        self.assertEqual(at_limit, 200.0)
        self.assertGreaterEqual(at_limit, 200)
        self.assertLess(below_limit, 200)


class TestCandidateBuilding(unittest.TestCase):
    def test_polygon_to_box(self):
        points = np.array([[10, 20], [50, 18], [52, 40], [12, 42]])

        self.assertEqual(polygon_to_box(points), (10, 18, 52, 42))

    def test_builds_multiple_plate_candidates(self):
        image = np.zeros((200, 400, 3), np.uint8)
        boxes = [
            np.array([[10, 20], [60, 20], [60, 45], [10, 45]]),
            np.array([[200, 80], [280, 80], [280, 110], [200, 110]]),
        ]

        candidates = build_plate_candidates(image, boxes, [0.9, 0.8])

        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(c.kind == PLATE_KIND for c in candidates))
        self.assertEqual({c.confidence for c in candidates}, {0.9, 0.8})
        self.assertEqual(
            {c.box for c in candidates}, {(10, 20, 60, 45), (200, 80, 280, 110)}
        )

    def test_builds_no_plate_candidates_for_empty_detections(self):
        image = np.zeros((200, 400, 3), np.uint8)

        self.assertEqual(build_plate_candidates(image, [], []), [])

    def test_builds_face_candidate_with_landmarks(self):
        image = np.zeros((200, 200, 3), np.uint8)
        landmarks = (
            (10.0, 10.0),
            (30.0, 10.0),
            (20.0, 20.0),
            (12.0, 30.0),
            (28.0, 30.0),
        )
        detection = DetectionResult(
            face=(5, 5, 45, 55), landmarks=landmarks, confidence=0.95
        )

        candidates = build_face_candidates(image, [detection])

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0].kind, FACE_KIND)
        self.assertEqual(candidates[0].box, (5, 5, 45, 55))
        self.assertEqual(candidates[0].confidence, 0.95)
        self.assertEqual(candidates[0].landmarks, landmarks)

    def test_candidates_are_sorted_by_score_then_position(self):
        candidates = [
            TargetCandidate(PLATE_KIND, (0, 50, 10, 60), 0.5, score=0.5),
            TargetCandidate(PLATE_KIND, (0, 10, 10, 20), 0.9, score=0.9),
            TargetCandidate(PLATE_KIND, (20, 10, 30, 20), 0.9, score=0.9),
        ]

        sorted_candidates = sort_candidates(candidates)

        self.assertEqual(
            [c.box for c in sorted_candidates],
            [(0, 10, 10, 20), (20, 10, 30, 20), (0, 50, 10, 60)],
        )


class TestQualityScores(unittest.TestCase):
    def test_blurred_crops_score_lower_than_sharp_crops(self):
        sharp = np.zeros((100, 100, 3), np.uint8)
        sharp[::2, ::2] = 255
        blurred = cv2.GaussianBlur(sharp, (21, 21), 0)

        self.assertGreater(sharpness_score(sharp), sharpness_score(blurred))

    def test_mid_gray_exposure_scores_higher_than_clipped_images(self):
        mid = np.full((50, 50, 3), 127, np.uint8)
        dark = np.zeros((50, 50, 3), np.uint8)
        bright = np.full((50, 50, 3), 255, np.uint8)

        self.assertGreater(exposure_score(mid), exposure_score(dark))
        self.assertGreater(exposure_score(mid), exposure_score(bright))

    def test_candidate_score_stays_between_zero_and_one(self):
        scores = [
            candidate_score(FACE_KIND, (0, 0, 20, 20), 0.0, 0.0, 0.0),
            candidate_score(FACE_KIND, (0, 0, 500, 500), 1.0, 5000.0, 1.0),
            candidate_score(PLATE_KIND, (0, 0, 120, 60), 0.8, 250.0, 0.7),
        ]

        for score in scores:
            self.assertGreaterEqual(score, 0.0)
            self.assertLessEqual(score, 1.0)

    def test_larger_target_area_scores_higher(self):
        small = build_candidate(
            PLATE_KIND, (0, 0, 20, 10), 0.8, np.full((50, 50, 3), 127, np.uint8)
        )
        large = build_candidate(
            PLATE_KIND, (0, 0, 120, 60), 0.8, np.full((50, 50, 3), 127, np.uint8)
        )

        self.assertGreater(large.score, small.score)


class TestSelectionExpansion(unittest.TestCase):
    def test_face_padding_is_between_15_and_25_percent(self):
        self.assertGreaterEqual(selection_padding(FACE_KIND), 0.15)
        self.assertLessEqual(selection_padding(FACE_KIND), 0.25)

    def test_plate_padding_is_between_10_and_15_percent(self):
        self.assertGreaterEqual(selection_padding(PLATE_KIND), 0.10)
        self.assertLessEqual(selection_padding(PLATE_KIND), 0.15)

    def test_expands_face_box_on_every_side(self):
        self.assertEqual(
            expand_box((100, 100, 200, 220), 0.20, 1920, 1080),
            (80, 76, 220, 244),
        )

    def test_expanded_box_is_clamped_to_the_frame(self):
        self.assertEqual(
            expand_box((0, 0, 300, 200), 0.25, 320, 240),
            (0, 0, 320, 240),
        )
        self.assertEqual(
            expand_box((300, 220, 320, 240), 0.25, 320, 240),
            (295, 215, 320, 240),
        )

    def test_normalized_box_uses_source_dimensions(self):
        self.assertEqual(
            normalized_box((100, 50, 300, 250), 400, 500),
            (0.25, 0.1, 0.75, 0.5),
        )


class TestHostDetectionEnabled(unittest.TestCase):
    def setUp(self):
        self.attributes_map = {
            "car": ["license_plate"],
            "truck": ["license_plate"],
            "person": [],
        }

    def _camera(self, enabled=True, tracked=("person",)):
        return SimpleNamespace(
            detect=SimpleNamespace(enabled=enabled),
            objects=SimpleNamespace(track=list(tracked)),
        )

    def _model(self, *labels):
        return SimpleNamespace(merged_labelmap=dict(enumerate(labels)))

    def test_face_enabled_when_person_is_tracked_and_supported(self):
        self.assertTrue(
            host_detection_enabled(
                FACE_KIND,
                self._camera(tracked=("person",)),
                self._model("person", "car"),
                self.attributes_map,
            )
        )

    def test_face_disabled_when_camera_detection_is_disabled(self):
        self.assertFalse(
            host_detection_enabled(
                FACE_KIND,
                self._camera(enabled=False, tracked=("person",)),
                self._model("person"),
                self.attributes_map,
            )
        )

    def test_face_disabled_when_person_is_not_tracked(self):
        self.assertFalse(
            host_detection_enabled(
                FACE_KIND,
                self._camera(tracked=("car",)),
                self._model("person", "car"),
                self.attributes_map,
            )
        )

    def test_face_disabled_when_model_does_not_support_person(self):
        self.assertFalse(
            host_detection_enabled(
                FACE_KIND,
                self._camera(tracked=("person",)),
                self._model("car"),
                self.attributes_map,
            )
        )

    def test_vehicle_enabled_with_a_tracked_supported_vehicle_label(self):
        self.assertTrue(
            host_detection_enabled(
                PLATE_KIND,
                self._camera(tracked=("car",)),
                self._model("person", "car"),
                self.attributes_map,
            )
        )

    def test_vehicle_disabled_when_no_vehicle_label_is_tracked(self):
        self.assertFalse(
            host_detection_enabled(
                PLATE_KIND,
                self._camera(tracked=("person",)),
                self._model("person", "car"),
                self.attributes_map,
            )
        )

    def test_vehicle_disabled_when_tracked_label_is_not_supported(self):
        self.assertFalse(
            host_detection_enabled(
                PLATE_KIND,
                self._camera(tracked=("car",)),
                self._model("person"),
                self.attributes_map,
            )
        )

    def test_standalone_plate_label_is_not_a_vehicle_label(self):
        attributes_map = {"license_plate": ["license_plate"]}

        self.assertFalse(
            host_detection_enabled(
                PLATE_KIND,
                self._camera(tracked=("license_plate",)),
                self._model("license_plate"),
                attributes_map,
            )
        )

    def test_kind_decisions_are_independent(self):
        person_only = self._camera(tracked=("person",))
        car_only = self._camera(tracked=("car",))
        model = self._model("person", "car")

        self.assertTrue(
            host_detection_enabled(FACE_KIND, person_only, model, self.attributes_map)
        )
        self.assertFalse(
            host_detection_enabled(PLATE_KIND, person_only, model, self.attributes_map)
        )
        self.assertFalse(
            host_detection_enabled(FACE_KIND, car_only, model, self.attributes_map)
        )
        self.assertTrue(
            host_detection_enabled(PLATE_KIND, car_only, model, self.attributes_map)
        )


class TestEventHostResolution(unittest.TestCase):
    def setUp(self):
        self.attributes_map = {
            "person": [],
            "car": ["license_plate"],
            "truck": ["license_plate"],
            "license_plate": ["license_plate"],
            "dog": [],
        }

    def _event(
        self,
        label="person",
        box=(0.2, 0.2, 0.2, 0.4),
        path_data=None,
        false_positive=False,
        event_id="evt-1",
        top_score=0.8,
        start_time=100.0,
    ):
        return SimpleNamespace(
            id=event_id,
            label=label,
            false_positive=false_positive,
            top_score=top_score,
            start_time=start_time,
            data={"box": list(box), "path_data": path_data or []},
        )

    def test_derives_runtime_vehicle_labels_and_host_kinds(self):
        self.assertEqual(runtime_vehicle_labels(self.attributes_map), {"car", "truck"})
        self.assertEqual(
            host_kind_for_label("person", self.attributes_map), PERSON_HOST_KIND
        )
        self.assertEqual(
            host_kind_for_label("car", self.attributes_map), VEHICLE_HOST_KIND
        )
        self.assertIsNone(host_kind_for_label(LICENSE_PLATE_LABEL, self.attributes_map))
        self.assertIsNone(host_kind_for_label("dog", self.attributes_map))

    def test_interpolates_event_box_at_sample_time(self):
        event = self._event(
            path_data=[
                ((0.3, 0.6), 10.0),
                ((0.5, 0.6), 20.0),
            ]
        )

        host = build_event_host(
            event,
            FACE_KIND,
            sample_time=15.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.box, (300, 100, 500, 300))
        self.assertFalse(host.approximate)
        self.assertEqual(host.source, HOST_SOURCE_EVENT)
        self.assertEqual(host.event_id, "evt-1")
        self.assertEqual(host.label, "person")
        self.assertEqual(host.kind, PERSON_HOST_KIND)
        self.assertEqual(host.top_score, 0.8)
        self.assertEqual(host.start_time, 100.0)

    def test_snapshot_box_used_without_path(self):
        host = build_event_host(
            self._event(),
            FACE_KIND,
            sample_time=15.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.box, (200, 100, 400, 300))
        self.assertTrue(host.approximate)

    def test_snapshot_box_used_when_sample_time_is_outside_path(self):
        event = self._event(
            path_data=[
                ((0.3, 0.6), 10.0),
                ((0.5, 0.6), 20.0),
            ]
        )

        host = build_event_host(
            event,
            FACE_KIND,
            sample_time=30.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.box, (200, 100, 400, 300))
        self.assertTrue(host.approximate)

    def test_path_endpoint_is_marked_approximate(self):
        event = self._event(
            path_data=[
                ((0.3, 0.6), 10.0),
                ((0.5, 0.6), 20.0),
            ]
        )

        host = build_event_host(
            event,
            FACE_KIND,
            sample_time=10.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.box, (200, 100, 400, 300))
        self.assertTrue(host.approximate)

    def test_malformed_path_falls_back_to_snapshot(self):
        event = self._event(path_data=[((0.3,), 10.0)])

        host = build_event_host(
            event,
            FACE_KIND,
            sample_time=15.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.box, (200, 100, 400, 300))
        self.assertTrue(host.approximate)

    def test_false_positive_event_is_not_a_host(self):
        self.assertIsNone(
            build_event_host(
                self._event(false_positive=True),
                FACE_KIND,
                sample_time=15.0,
                source_width=1000,
                source_height=500,
                attributes_map=self.attributes_map,
            )
        )

    def test_wrong_label_is_not_a_host(self):
        self.assertIsNone(
            build_event_host(
                self._event(label="car"),
                FACE_KIND,
                sample_time=15.0,
                source_width=1000,
                source_height=500,
                attributes_map=self.attributes_map,
            )
        )
        self.assertIsNone(
            build_event_host(
                self._event(label=LICENSE_PLATE_LABEL),
                PLATE_KIND,
                sample_time=15.0,
                source_width=1000,
                source_height=500,
                attributes_map=self.attributes_map,
            )
        )

    def test_vehicle_event_resolves_to_a_vehicle_host(self):
        host = build_event_host(
            self._event(label="car"),
            PLATE_KIND,
            sample_time=15.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.kind, VEHICLE_HOST_KIND)
        self.assertEqual(host.label, "car")

    def test_host_box_is_clamped_to_the_frame(self):
        host = build_event_host(
            self._event(box=(-0.1, -0.1, 0.6, 0.6)),
            FACE_KIND,
            sample_time=15.0,
            source_width=1000,
            source_height=500,
            attributes_map=self.attributes_map,
        )

        self.assertIsNotNone(host)
        self.assertEqual(host.box, (0, 0, 500, 250))

    def test_small_host_is_skipped(self):
        self.assertIsNone(
            build_event_host(
                self._event(box=(0.1, 0.1, 0.001, 0.5)),
                FACE_KIND,
                sample_time=15.0,
                source_width=1000,
                source_height=500,
                attributes_map=self.attributes_map,
            )
        )


class TestHostSelection(unittest.TestCase):
    def _host(
        self,
        *,
        label: str = "person",
        box: tuple[int, int, int, int] = (0, 0, 10, 10),
        source: str = HOST_SOURCE_EVENT,
        event_id: str | None = None,
        top_score: float = 0.0,
        start_time: float = 0.0,
        confidence: float = 0.0,
        detection_index: int = 0,
    ) -> TargetHost:
        return TargetHost(
            label=label,
            kind=PERSON_HOST_KIND,
            box=box,
            source=source,
            event_id=event_id,
            top_score=top_score,
            start_time=start_time,
            confidence=confidence,
            detection_index=detection_index,
        )

    def test_event_hosts_sort_by_score_area_time_and_id(self):
        hosts = [
            self._host(event_id="d", top_score=0.8, start_time=10.0),
            self._host(event_id="a", top_score=0.9, start_time=1.0),
            self._host(event_id="c", top_score=0.8, start_time=20.0),
            self._host(
                event_id="b",
                top_score=0.8,
                start_time=1.0,
                box=(0, 0, 20, 20),
            ),
            self._host(event_id="e", top_score=0.8, start_time=10.0),
        ]

        ordered = sort_hosts(hosts)

        self.assertEqual([host.event_id for host in ordered], ["a", "b", "c", "d", "e"])

    def test_ondemand_hosts_sort_by_confidence_area_label_and_index(self):
        hosts = [
            self._host(
                label="car",
                source=HOST_SOURCE_ONDEMAND,
                confidence=0.9,
                detection_index=5,
            ),
            self._host(
                label="car",
                source=HOST_SOURCE_ONDEMAND,
                confidence=0.8,
                detection_index=2,
                box=(0, 0, 20, 20),
            ),
            self._host(
                label="truck",
                source=HOST_SOURCE_ONDEMAND,
                confidence=0.8,
                detection_index=0,
            ),
            self._host(
                label="car",
                source=HOST_SOURCE_ONDEMAND,
                confidence=0.8,
                detection_index=3,
            ),
            self._host(
                label="car",
                source=HOST_SOURCE_ONDEMAND,
                confidence=0.8,
                detection_index=1,
            ),
        ]

        ordered = sort_hosts(hosts)

        self.assertEqual(
            [(host.label, host.detection_index) for host in ordered],
            [("car", 5), ("car", 2), ("car", 1), ("car", 3), ("truck", 0)],
        )

    def test_select_hosts_caps_event_hosts_to_six(self):
        hosts = [
            self._host(
                event_id=str(index),
                top_score=1.0 - index * 0.1,
            )
            for index in range(8)
        ]

        selected, truncated = select_hosts(hosts)

        self.assertTrue(truncated)
        self.assertEqual(
            [host.event_id for host in selected], ["0", "1", "2", "3", "4", "5"]
        )

    def test_select_hosts_caps_ondemand_hosts_to_six(self):
        hosts = [
            self._host(
                source=HOST_SOURCE_ONDEMAND,
                confidence=1.0 - index * 0.1,
                detection_index=index,
            )
            for index in range(8)
        ]

        selected, truncated = select_hosts(hosts)

        self.assertTrue(truncated)
        self.assertEqual(
            [host.detection_index for host in selected], [0, 1, 2, 3, 4, 5]
        )

    def test_select_hosts_under_the_cap_is_not_truncated(self):
        hosts = [self._host(event_id=str(index)) for index in range(3)]

        selected, truncated = select_hosts(hosts)

        self.assertFalse(truncated)
        self.assertEqual(len(selected), 3)

    def test_select_hosts_handles_an_empty_list(self):
        self.assertEqual(select_hosts([]), ([], False))


class TestPlatePolygonFiltering(unittest.TestCase):
    def test_valid_polygons_keep_their_scores(self):
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        valid = np.array([[10, 20], [60, 20], [60, 45], [10, 45]], np.int32)
        out_of_bounds = np.array([[-10, 0], [10, 0], [10, 10], [-10, 10]], np.int32)

        boxes, scores = processor._filter_polygon_with_scores(
            [valid, out_of_bounds], [0.9, 0.4], (100, 100)
        )

        self.assertEqual(len(boxes), 1)
        self.assertEqual(scores, [0.9])
        np.testing.assert_array_equal(boxes[0], valid)


if __name__ == "__main__":
    unittest.main()
