import base64
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import cv2
import numpy as np
from pydantic import ValidationError

from myVision.config import FrigateConfig
from myVision.config.classification import (
    CameraLicensePlateRecognitionConfig,
    LicensePlateRecognitionConfig,
)
from myVision.data_processing.common.license_plate.mixin import (
    LicensePlateProcessingMixin,
)
from myVision.data_processing.common.license_plate.normalize import (
    normalize_plate_text,
)
from myVision.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)

CHINA_PLATE_FORMAT = (
    r"^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]"
    r"[A-Z][A-Z0-9]{5,6}$"
)


class TestNormalizePlateText(unittest.TestCase):
    def test_removes_middle_dot(self) -> None:
        self.assertEqual(normalize_plate_text("京K·S0537"), "京KS0537")

    def test_removes_middle_dot_between_digits(self) -> None:
        self.assertEqual(normalize_plate_text("京M·76967"), "京M76967")

    def test_removes_middle_dot_before_letter(self) -> None:
        self.assertEqual(normalize_plate_text("京J·Z9445"), "京JZ9445")

    def test_converts_full_width_latin_and_digits(self) -> None:
        self.assertEqual(normalize_plate_text("ｊｚ９４４５"), "JZ9445")

    def test_removes_all_supported_separators(self) -> None:
        self.assertEqual(normalize_plate_text("·•・-_ \n\t"), "")

    def test_converts_full_width_province_and_plate(self) -> None:
        self.assertEqual(normalize_plate_text("京Ｋ·Ｓ０５３７"), "京KS0537")

    def test_returns_empty_for_none_and_blank(self) -> None:
        self.assertEqual(normalize_plate_text(None), "")
        self.assertEqual(normalize_plate_text(""), "")
        self.assertEqual(normalize_plate_text("   "), "")


class TestCameraPlateFormatConfig(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch(
            "myVision.detectors.detector_config.load_labels",
            return_value={},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _config(
        self,
        global_lpr: dict | None = None,
        camera_lpr: dict | None = None,
    ) -> FrigateConfig:
        config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "back": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {
                        "height": 1080,
                        "width": 1920,
                        "fps": 5,
                    },
                }
            },
        }

        if global_lpr is not None:
            config["lpr"] = global_lpr

        if camera_lpr is not None:
            config["cameras"]["back"]["lpr"] = camera_lpr

        return FrigateConfig(**config)

    def test_global_format_propagates_to_camera(self) -> None:
        config = self._config(global_lpr={"format": "^GLOBAL$"})

        self.assertEqual(config.lpr.format, "^GLOBAL$")
        self.assertEqual(config.cameras["back"].lpr.format, "^GLOBAL$")

    def test_camera_format_does_not_change_global(self) -> None:
        config = self._config(camera_lpr={"format": "^CAMERA$"})

        self.assertIsNone(config.lpr.format)
        self.assertEqual(config.cameras["back"].lpr.format, "^CAMERA$")

    def test_camera_format_overrides_global(self) -> None:
        config = self._config(
            global_lpr={"format": "^GLOBAL$"},
            camera_lpr={"format": "^CAMERA$"},
        )

        self.assertEqual(config.lpr.format, "^GLOBAL$")
        self.assertEqual(config.cameras["back"].lpr.format, "^CAMERA$")

    def test_invalid_global_format_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            self._config(global_lpr={"format": "("})

    def test_invalid_camera_format_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            self._config(camera_lpr={"format": "("})

    def test_documented_china_format_is_accepted(self) -> None:
        config = self._config(
            global_lpr={
                "format": CHINA_PLATE_FORMAT,
                "min_plate_length": 7,
            }
        )

        self.assertEqual(config.lpr.format, CHINA_PLATE_FORMAT)
        self.assertEqual(config.lpr.min_plate_length, 7)


class TestPlateNormalizationFilters(unittest.TestCase):
    def _processor(
        self,
        global_lpr: dict | None = None,
        camera_lpr: dict | None = None,
    ) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(**(global_lpr or {}))
        processor.config = SimpleNamespace(
            cameras={
                "car1": SimpleNamespace(
                    lpr=CameraLicensePlateRecognitionConfig(**(camera_lpr or {}))
                )
            },
            lpr=processor.lpr_config,
        )
        processor.cluster_threshold = 0.85
        return processor

    def test_replace_rules_run_before_normalization(self) -> None:
        processor = self._processor(
            global_lpr={
                "replace_rules": [{"pattern": " ", "replacement": ""}],
            }
        )

        replaced = processor._apply_plate_replace_rules("car1", "京K · S0537")

        self.assertEqual(replaced, "京K·S0537")
        self.assertEqual(normalize_plate_text(replaced), "京KS0537")

    def test_camera_format_rejects_truncated_plates(self) -> None:
        processor = self._processor(camera_lpr={"format": CHINA_PLATE_FORMAT})

        self.assertTrue(processor._passes_plate_filters("car1", "京K·S0537"))
        self.assertFalse(processor._passes_plate_filters("car1", "87802"))
        self.assertFalse(processor._passes_plate_filters("car1", "JZ9445"))

    def test_truncated_plates_report_format_rejection(self) -> None:
        processor = self._processor(camera_lpr={"format": CHINA_PLATE_FORMAT})

        self.assertEqual(processor._get_plate_filter_reason("car1", "87802"), "format")
        self.assertEqual(processor._get_plate_filter_reason("car1", "JZ9445"), "format")
        self.assertIsNone(processor._get_plate_filter_reason("car1", "京K·S0537"))

    def test_short_plate_reports_length_rejection(self) -> None:
        processor = self._processor(global_lpr={"min_plate_length": 7})

        self.assertEqual(
            processor._get_plate_filter_reason("car1", "京K·S053"), "length"
        )

    def test_camera_format_overrides_global_format(self) -> None:
        processor = self._processor(
            global_lpr={"format": "^GLOBAL$"},
            camera_lpr={"format": CHINA_PLATE_FORMAT},
        )

        self.assertTrue(processor._passes_plate_filters("car1", "京KS0537"))

    def test_global_format_is_used_without_camera_override(self) -> None:
        processor = self._processor(global_lpr={"format": CHINA_PLATE_FORMAT})

        self.assertFalse(processor._passes_plate_filters("car1", "87802"))

    def test_normalization_runs_before_length_check(self) -> None:
        processor = self._processor(global_lpr={"min_plate_length": 7})

        self.assertTrue(processor._passes_plate_filters("car1", "京K·S0537"))
        self.assertFalse(processor._passes_plate_filters("car1", "京K·S053"))

    def test_invalid_format_rejects_plate(self) -> None:
        processor = self._processor()
        processor.config = SimpleNamespace(
            cameras={"car1": SimpleNamespace(lpr=SimpleNamespace(format="("))}
        )

        self.assertFalse(processor._passes_plate_filters("car1", "京KS0537"))


class TestManualPlateRecognition(unittest.TestCase):
    def setUp(self) -> None:
        encoded_ok, encoded = cv2.imencode(
            ".jpg", np.zeros((20, 40, 3), dtype=np.uint8)
        )
        self.assertTrue(encoded_ok)
        self.encoded_image = base64.b64encode(encoded.tobytes()).decode("ASCII")

    def _processor(
        self,
        *,
        min_area: int = 400,
        camera_format: str | None = None,
        min_plate_length: int = 4,
    ) -> LicensePlateRealTimeProcessor:
        processor = LicensePlateRealTimeProcessor.__new__(LicensePlateRealTimeProcessor)
        processor.lpr_config = LicensePlateRecognitionConfig(
            min_plate_length=min_plate_length
        )
        processor.config = SimpleNamespace(
            cameras={
                "car1": SimpleNamespace(
                    lpr=CameraLicensePlateRecognitionConfig(
                        min_area=min_area,
                        format=camera_format,
                    ),
                    detect=SimpleNamespace(width=640, height=360),
                )
            },
            lpr=processor.lpr_config,
        )
        return processor

    def _recognize(
        self,
        processor: LicensePlateRealTimeProcessor,
        plates: list[str],
        confidences: list[list[float]] | None = None,
        areas: list[int] | None = None,
        *,
        source_dimensions: bool = True,
    ) -> dict:
        processor._process_license_plate = Mock(
            return_value=(plates, confidences or [], areas or [])
        )
        request = {"image": self.encoded_image, "camera": "car1"}

        if source_dimensions:
            request["source_width"] = 1920
            request["source_height"] = 1080

        return processor._recognize_plate_crop(request)

    def test_returns_first_plate_that_passes_filters(self) -> None:
        processor = self._processor()

        result = self._recognize(
            processor,
            ["ABC123"],
            [[0.8, 0.6]],
            [4000],
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["plate"], "ABC123")
        self.assertAlmostEqual(result["confidence"], 0.7)
        self.assertIsNone(result["reason"])
        self.assertEqual(result["verification"], "manual_unverified")
        self.assertEqual(result["area"], 444)
        self.assertEqual(result["min_area"], 400)
        self.assertFalse(result["area_approximate"])

    def test_reports_scaled_area_for_success(self) -> None:
        processor = self._processor()

        result = self._recognize(
            processor,
            ["ABC123"],
            [[0.8, 0.6]],
            [4000],
        )

        self.assertEqual(result["area"], 444)
        self.assertFalse(result["area_approximate"])

    def test_uses_crop_area_and_marks_it_approximate_without_source_dimensions(
        self,
    ) -> None:
        processor = self._processor(min_area=4000)

        result = self._recognize(
            processor,
            ["ABC123"],
            [[0.8]],
            [4000],
            source_dimensions=False,
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["area"], 4000)
        self.assertEqual(result["min_area"], 4000)
        self.assertTrue(result["area_approximate"])

    def test_text_filters_apply_without_source_dimensions(self) -> None:
        processor = self._processor(camera_format=r"^[A-Z]{2}[0-9]{3}$")

        result = self._recognize(
            processor,
            ["ABC123"],
            [[0.9]],
            [4000],
            source_dimensions=False,
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "format")
        self.assertEqual(result["area"], 4000)
        self.assertTrue(result["area_approximate"])

    def test_rejects_plate_with_format_mismatch(self) -> None:
        processor = self._processor(camera_format=r"^[A-Z]{2}[0-9]{3}$")

        result = self._recognize(processor, ["ABC123"], [[0.9]], [4000])

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "format")

    def test_rejects_plate_below_minimum_length(self) -> None:
        processor = self._processor(min_plate_length=6)

        result = self._recognize(processor, ["ABC12"], [[0.9]], [4000])

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "length")

    def test_rejects_plate_below_minimum_area(self) -> None:
        processor = self._processor(min_area=500)

        result = self._recognize(processor, ["ABC123"], [[0.9]], [4000])

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "too_small")
        self.assertEqual(result["area"], 444)
        self.assertEqual(result["min_area"], 500)
        self.assertFalse(result["area_approximate"])
        self.assertIsNone(result["verification"])

    def test_text_rejection_takes_priority_over_small_area(self) -> None:
        processor = self._processor(
            min_area=500,
            camera_format=r"^[A-Z]{2}[0-9]{3}$",
        )

        result = self._recognize(
            processor,
            ["AB123", "ABC123"],
            [[0.9], [0.8]],
            [4000, 2000],
        )

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "format")
        self.assertEqual(result["area"], 222)
        self.assertEqual(result["min_area"], 500)
        self.assertFalse(result["area_approximate"])

    def test_skips_rejected_candidates_and_returns_next_valid_plate(self) -> None:
        processor = self._processor(camera_format=r"^[A-Z]{2}[0-9]{3}$")

        result = self._recognize(
            processor,
            ["ABC123", "AB123"],
            [[0.1, 0.2], [0.8, 0.6]],
            [4000, 4000],
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["plate"], "AB123")
        self.assertAlmostEqual(result["confidence"], 0.7)

    def test_returns_no_detection_when_no_plate_is_read(self) -> None:
        processor = self._processor()

        result = self._recognize(processor, [], [], [])

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "no_detection")
        self.assertIsNone(result["verification"])
        self.assertIsNone(result["area"])
        self.assertEqual(result["min_area"], 400)
        self.assertFalse(result["area_approximate"])


class TestClusterRepresentative(unittest.TestCase):
    def _processor(
        self, global_lpr: dict | None = None, camera_lpr: dict | None = None
    ) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(
            **(global_lpr or {"min_plate_length": 4})
        )
        processor.config = SimpleNamespace(
            cameras={
                "car1": SimpleNamespace(
                    lpr=CameraLicensePlateRecognitionConfig(**(camera_lpr or {}))
                )
            },
            lpr=processor.lpr_config,
        )
        processor.cluster_threshold = 0.85
        return processor

    def _variant(
        self,
        plate: str,
        conf: float,
        area: int,
        timestamp: float,
        chars: list[float] | None = None,
    ) -> dict:
        return {
            "plate": plate,
            "conf": conf,
            "char_confidences": chars or [conf],
            "area": area,
            "timestamp": timestamp,
        }

    def test_full_plate_beats_truncated_suffix(self) -> None:
        processor = self._processor()
        variants = [
            self._variant("87802", 0.9988, 9000, 0.0),
            self._variant("京L87802", 0.9737, 8000, 1.0),
            self._variant("京L87802", 0.9737, 8000, 2.0),
            self._variant("京L87802", 0.9737, 8000, 3.0),
            self._variant("京L87802", 0.9737, 8000, 4.0),
            self._variant("京L87802", 0.9737, 8000, 5.0),
        ]

        plate, conf, _, _ = processor._get_cluster_rep("car1", variants)

        self.assertEqual(plate, "京L87802")
        self.assertEqual(conf, 0.9737)

    def test_full_plate_beats_missing_province(self) -> None:
        processor = self._processor()
        variants = [
            self._variant("JZ9445", 0.9959, 8500, 0.0),
            self._variant("京JZ9445", 0.9989, 8000, 1.0),
            self._variant("京JZ9445", 0.9989, 8000, 2.0),
            self._variant("京JZ9445", 0.9989, 8000, 3.0),
            self._variant("京JZ9445", 0.9989, 8000, 4.0),
        ]

        plate, _, _, _ = processor._get_cluster_rep("car1", variants)

        self.assertEqual(plate, "京JZ9445")

    def test_normalizes_variants_before_clustering(self) -> None:
        processor = self._processor()
        variants = [
            self._variant("京K·S0537", 0.99, 8000, 0.0),
            self._variant("京KS0537", 0.98, 8000, 1.0),
        ]

        plate, _, _, _ = processor._get_cluster_rep("car1", variants)

        self.assertEqual(plate, "京KS0537")

    def test_single_variant_is_normalized(self) -> None:
        processor = self._processor()
        variants = [self._variant("京M·76967", 0.99, 8000, 0.0)]

        plate, _, _, _ = processor._get_cluster_rep("car1", variants)

        self.assertEqual(plate, "京M76967")

    def test_empty_variants_return_empty(self) -> None:
        processor = self._processor()

        self.assertEqual(processor._get_cluster_rep("car1", []), ("", 0.0, [], 0))

    def test_support_breaks_tie_between_complete_plates(self) -> None:
        processor = self._processor()
        variants = [
            self._variant("京M76967", 0.98, 8000, 0.0),
            self._variant("京M76967", 0.98, 8000, 1.0),
            self._variant("京M76967", 0.98, 8000, 2.0),
            self._variant("京B06498", 0.99, 8000, 3.0),
            self._variant("京B06498", 0.99, 8000, 4.0),
        ]

        plate, _, _, _ = processor._get_cluster_rep("car1", variants)

        self.assertEqual(plate, "京M76967")


class TestKnownPlateNormalization(unittest.TestCase):
    def _processor(
        self,
        known_plates: dict[str, list[str]],
        match_distance: int = 1,
    ) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(
            known_plates=known_plates,
            match_distance=match_distance,
            min_plate_length=4,
        )
        processor.config = SimpleNamespace(
            cameras={
                "car1": SimpleNamespace(
                    lpr=CameraLicensePlateRecognitionConfig(),
                )
            },
            lpr=processor.lpr_config,
        )
        processor.cluster_threshold = 0.85
        return processor

    def _variant(self, plate: str, timestamp: float) -> dict:
        return {
            "plate": plate,
            "conf": 0.97,
            "char_confidences": [0.97],
            "area": 8000,
            "timestamp": timestamp,
        }

    def test_literal_match_with_distance_one_normalizes_plate(self) -> None:
        processor = self._processor({"family_car": ["京L87802"]})
        state: dict = {}
        variants = [
            self._variant("京L87803", 0.0),
            self._variant("京L87803", 1.0),
        ]

        plate, _, _, _ = processor._apply_plate_canonical("car1", state, variants)

        self.assertEqual(plate, "京L87802")
        self.assertEqual(state["plate_canonical"], "京L87802")

    def test_regex_match_sets_label_without_rewriting_plate(self) -> None:
        processor = self._processor({"delivery_van": ["^京L[0-9]{5}$"]})
        state: dict = {}
        variants = [
            self._variant("京L87803", 0.0),
            self._variant("京L87803", 1.0),
        ]

        match = processor._get_known_plate_match("京L87803")
        plate, _, _, _ = processor._apply_plate_canonical("car1", state, variants)

        self.assertEqual(match, ("delivery_van", None))
        self.assertEqual(plate, "京L87803")

    def test_multiple_known_plates_use_literal_match(self) -> None:
        processor = self._processor(
            {
                "first_car": ["^京A[0-9]{5}$"],
                "family_car": ["京L87802"],
            }
        )

        match = processor._get_known_plate_match("京L87803")

        self.assertEqual(match, ("family_car", "京L87802"))

    def test_match_distance_zero_requires_exact_literal(self) -> None:
        processor = self._processor(
            {"family_car": ["京L87802"]},
            match_distance=0,
        )
        state: dict = {}
        variants = [
            self._variant("京L87803", 0.0),
            self._variant("京L87803", 1.0),
        ]

        self.assertIsNone(processor._get_known_plate_match("京L87803"))
        plate, _, _, _ = processor._apply_plate_canonical("car1", state, variants)

        self.assertEqual(plate, "京L87803")

    def test_match_distance_does_not_apply_to_regex(self) -> None:
        processor = self._processor({"delivery_van": ["^京L[0-9]{5}$"]})

        self.assertIsNone(processor._get_known_plate_match("京L8780X"))

    def test_literal_match_keeps_configured_separators(self) -> None:
        processor = self._processor({"family_car": ["京L-87802"]})

        match = processor._get_known_plate_match("京L87802")

        self.assertEqual(match, ("family_car", "京L-87802"))


class TestTruncationDetection(unittest.TestCase):
    def _processor(self) -> LicensePlateProcessingMixin:
        return LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)

    def test_suffix_is_truncated(self) -> None:
        processor = self._processor()
        variants = [{"plate": "京L87802"}]

        self.assertTrue(processor._is_truncated_variant("87802", variants))

    def test_missing_character_is_truncated(self) -> None:
        processor = self._processor()
        variants = [{"plate": "京L87802"}]

        self.assertTrue(processor._is_truncated_variant("京87802", variants))

    def test_missing_province_is_truncated(self) -> None:
        processor = self._processor()
        variants = [{"plate": "京JZ9445"}]

        self.assertTrue(processor._is_truncated_variant("JZ9445", variants))

    def test_separator_variant_is_not_truncated(self) -> None:
        processor = self._processor()
        variants = [{"plate": "京KS0537"}]

        self.assertFalse(processor._is_truncated_variant("京K·S0537", variants))

    def test_dotted_variant_is_not_truncated(self) -> None:
        processor = self._processor()
        variants = [{"plate": "京J·Z9445"}]

        self.assertFalse(processor._is_truncated_variant("京JZ9445", variants))

    def test_distinct_plate_is_not_truncated(self) -> None:
        processor = self._processor()
        variants = [{"plate": "京JZ9445"}]

        self.assertFalse(processor._is_truncated_variant("京J27373", variants))


class TestPlateCanonicalLock(unittest.TestCase):
    def _processor(self) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(min_plate_length=4)
        processor.config = SimpleNamespace(
            cameras={
                "car1": SimpleNamespace(lpr=CameraLicensePlateRecognitionConfig())
            },
            lpr=processor.lpr_config,
        )
        processor.cluster_threshold = 0.85
        return processor

    def _variant(self, plate: str, conf: float = 0.99, timestamp: float = 0.0) -> dict:
        return {
            "plate": plate,
            "conf": conf,
            "char_confidences": [conf],
            "area": 8000,
            "timestamp": timestamp,
        }

    def _state(self) -> dict:
        return {
            "plates": [],
            "camera": "car1",
            "plate_conflict": False,
            "plate_conflict_plates": [],
            "plate_conflict_streak": 0,
        }

    def test_complete_plate_locks_after_two_supports(self) -> None:
        processor = self._processor()
        state = self._state()
        plates = [
            self._variant("京L87802", 0.97, 0.0),
            self._variant("京L87802", 0.98, 1.0),
        ]

        rep, _, _, _ = processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(rep, "京L87802")
        self.assertEqual(state["plate_canonical"], "京L87802")
        self.assertEqual(state["plate_canonical_support"], 2)
        self.assertFalse(state["plate_conflict"])

    def test_single_support_does_not_lock(self) -> None:
        processor = self._processor()
        state = self._state()
        plates = [self._variant("京L87802", 0.97, 0.0)]

        processor._apply_plate_canonical("car1", state, plates)

        self.assertNotIn("plate_canonical", state)

    def test_conflicting_plate_does_not_replace_locked_plate(self) -> None:
        processor = self._processor()
        state = self._state()
        plates = [
            self._variant("京L87802", 0.97, 0.0),
            self._variant("京L87802", 0.98, 1.0),
        ]
        processor._apply_plate_canonical("car1", state, plates)

        plates.append(self._variant("京M76967", 0.999, 2.0))
        rep, _, _, _ = processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(rep, "京L87802")
        self.assertEqual(state["plate_conflict_streak"], 1)
        self.assertFalse(state["plate_conflict"])

        plates.append(self._variant("京B06498", 0.999, 3.0))
        rep, _, _, _ = processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(rep, "京L87802")
        self.assertEqual(state["plate_conflict_streak"], 2)
        self.assertTrue(state["plate_conflict"])
        self.assertIn("京M76967", state["plate_conflict_plates"])

    def test_truncated_variant_does_not_break_lock(self) -> None:
        processor = self._processor()
        state = self._state()
        plates = [
            self._variant("京L87802", 0.97, 0.0),
            self._variant("京L87802", 0.98, 1.0),
        ]
        processor._apply_plate_canonical("car1", state, plates)

        plates.append(self._variant("87802", 0.999, 2.0))
        rep, _, _, _ = processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(rep, "京L87802")
        self.assertEqual(state["plate_conflict_streak"], 0)
        self.assertFalse(state["plate_conflict"])

    def test_first_complete_plate_locks_before_conflicts(self) -> None:
        processor = self._processor()
        state = self._state()
        plates = [
            self._variant("京M76967", 0.98, 0.0),
            self._variant("京M76967", 0.98, 1.0),
        ]
        processor._apply_plate_canonical("car1", state, plates)

        plates.extend(
            [
                self._variant("京B06498", 0.999, 2.0),
                self._variant("京B06498", 0.999, 3.0),
            ]
        )
        rep, _, _, _ = processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(rep, "京M76967")
        self.assertTrue(state["plate_conflict"])

    def test_conflict_plate_list_is_bounded(self) -> None:
        processor = self._processor()
        state = self._state()
        plates = [
            self._variant("京L87802", 0.97, 0.0),
            self._variant("京L87802", 0.98, 1.0),
        ]
        processor._apply_plate_canonical("car1", state, plates)

        for index, plate in enumerate(
            ["京M76967", "京B06498", "京J27373", "京KS0537", "京JZ9445", "京GPL768"]
        ):
            plates.append(self._variant(plate, 0.99, float(index + 2)))
            processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(len(state["plate_conflict_plates"]), 5)
        self.assertTrue(state["plate_conflict"])


class TestPlateVariantsDebug(unittest.TestCase):
    def _processor(self, debug_save_plates: bool) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(
            min_plate_length=4, debug_save_plates=debug_save_plates
        )
        processor.config = SimpleNamespace(
            lpr=processor.lpr_config,
            cameras={
                "car1": SimpleNamespace(lpr=CameraLicensePlateRecognitionConfig())
            },
        )
        processor.cluster_threshold = 0.85
        return processor

    def _variant(self, plate: str, conf: float) -> dict:
        return {
            "plate": plate,
            "conf": conf,
            "char_confidences": [conf],
            "area": 8000,
            "timestamp": 0.0,
        }

    def test_plate_variants_are_empty_when_debug_is_disabled(self) -> None:
        processor = self._processor(False)
        state = {"plates": [], "camera": "car1"}

        processor._apply_plate_canonical(
            "car1",
            state,
            [self._variant("京K·S0537", 0.99)],
        )

        self.assertEqual(state["plate_variants"], [])

    def test_plate_variants_have_debug_fields(self) -> None:
        processor = self._processor(True)
        state = {"plates": [], "camera": "car1"}

        processor._apply_plate_canonical(
            "car1",
            state,
            [
                self._variant("京K·S0537", 0.9),
                self._variant("京KS0537", 0.99),
            ],
        )

        self.assertEqual(len(state["plate_variants"]), 1)
        variant = state["plate_variants"][0]

        self.assertEqual(variant["normalized_plate"], "京KS0537")
        self.assertEqual(variant["support_count"], 2)
        self.assertIn("raw_plate", variant)
        self.assertIn("confidence", variant)

    def test_plate_variants_are_limited_to_eight(self) -> None:
        processor = self._processor(True)
        state = {"plates": [], "camera": "car1"}
        plates = [self._variant(f"京A{index:05d}", 0.9) for index in range(12)]

        processor._apply_plate_canonical("car1", state, plates)

        self.assertEqual(len(state["plate_variants"]), 8)


class TestPlateDebugSaving(unittest.TestCase):
    def _processor(self, debug_save_plates: bool) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(
            min_plate_length=4, debug_save_plates=debug_save_plates
        )
        processor.config = SimpleNamespace(
            lpr=processor.lpr_config,
            cameras={
                "car1": SimpleNamespace(lpr=CameraLicensePlateRecognitionConfig())
            },
        )
        processor.cluster_threshold = 0.85
        return processor

    def _variant(self, plate: str, conf: float = 0.9) -> dict:
        return {
            "plate": plate,
            "conf": conf,
            "char_confidences": [conf],
            "area": 8000,
            "timestamp": 0.0,
        }

    def test_saves_raw_and_enhanced_ocr_crops(self) -> None:
        processor = self._processor(True)
        raw = np.full((20, 60, 3), 60, dtype=np.uint8)
        enhanced = np.full((20, 60, 3), 200, dtype=np.uint8)

        with (
            tempfile.TemporaryDirectory() as clips_dir,
            patch(
                "myVision.data_processing.common.license_plate.mixin.CLIPS_DIR",
                clips_dir,
            ),
            patch.object(
                processor,
                "_enhance_recognition_image",
                return_value=enhanced,
            ) as enhance,
        ):
            processor._save_debug_plate_crops("car1", "event1", 123, [2, 5], [raw, raw])

            output_dir = os.path.join(clips_dir, "lpr", "car1", "event1")
            raw_path = os.path.join(output_dir, "123_3_raw.jpg")
            ocr_path = os.path.join(output_dir, "123_3_ocr.jpg")

            self.assertTrue(os.path.exists(raw_path))
            self.assertTrue(os.path.exists(ocr_path))
            self.assertTrue(os.path.exists(os.path.join(output_dir, "123_6_raw.jpg")))
            self.assertTrue(os.path.exists(os.path.join(output_dir, "123_6_ocr.jpg")))

            saved_raw = cv2.imread(raw_path, cv2.IMREAD_COLOR)
            saved_ocr = cv2.imread(ocr_path, cv2.IMREAD_COLOR)

            self.assertEqual(saved_raw.shape, raw.shape)
            self.assertEqual(saved_ocr.shape, enhanced.shape)
            self.assertLess(float(saved_raw.mean()), 100)
            self.assertGreater(float(saved_ocr.mean()), 150)
            self.assertEqual(enhance.call_count, 2)

    def test_saves_event_plate_crop(self) -> None:
        processor = self._processor(False)
        image = np.full((20, 60, 3), 90, dtype=np.uint8)

        with tempfile.TemporaryDirectory() as clips_dir:
            with patch(
                "myVision.data_processing.common.license_plate.mixin.CLIPS_DIR",
                clips_dir,
            ):
                filename = processor._save_plate_crop_image("car1", "event1", image)

            self.assertEqual(filename, "car1-event1-plate.webp")
            saved = cv2.imread(os.path.join(clips_dir, filename), cv2.IMREAD_COLOR)
            self.assertEqual(saved.shape, image.shape)
            self.assertEqual(int(saved.mean()), 90)

    def test_process_saves_debug_crops_and_text_logs(self) -> None:
        processor = self._processor(True)
        processor.model_runner = SimpleNamespace(
            detection_model=SimpleNamespace(runner=object()),
            classification_model=SimpleNamespace(runner=object()),
            recognition_model=SimpleNamespace(runner=object()),
        )
        processor._detect = MagicMock(
            return_value=[
                np.array(
                    [[0, 0], [60, 0], [60, 20], [0, 20]],
                    dtype=np.int32,
                )
            ]
        )
        processor._merge_nearby_boxes = MagicMock(side_effect=lambda boxes, **_: boxes)
        processor._sort_boxes = MagicMock(side_effect=lambda boxes: boxes)
        processor._crop_license_plate = MagicMock(
            return_value=np.full((20, 60, 3), 80, dtype=np.uint8)
        )
        processor._recognize = MagicMock(return_value=(["京K · S0537"], [[0.99]]))

        with (
            tempfile.TemporaryDirectory() as clips_dir,
            patch(
                "myVision.data_processing.common.license_plate.mixin.CLIPS_DIR",
                clips_dir,
            ),
            self.assertLogs(
                "myVision.data_processing.common.license_plate.mixin",
                level="DEBUG",
            ) as logs,
        ):
            plates, _, _ = processor._process_license_plate(
                "car1",
                "event1",
                np.zeros((100, 100, 3), dtype=np.uint8),
                42,
            )

            output = "\n".join(logs.output)
            self.assertEqual(plates, ["京KS0537"])
            self.assertIn("raw_plate='京K · S0537'", output)
            self.assertIn("normalized_plate='京KS0537'", output)

            output_dir = os.path.join(clips_dir, "lpr", "car1", "event1")
            self.assertTrue(os.path.exists(os.path.join(output_dir, "42_1_raw.jpg")))
            self.assertTrue(os.path.exists(os.path.join(output_dir, "42_1_ocr.jpg")))

    def test_does_not_save_when_debug_is_disabled(self) -> None:
        processor = self._processor(False)
        raw = np.full((20, 60, 3), 60, dtype=np.uint8)

        with (
            tempfile.TemporaryDirectory() as clips_dir,
            patch(
                "myVision.data_processing.common.license_plate.mixin.CLIPS_DIR",
                clips_dir,
            ),
            patch.object(processor, "_enhance_recognition_image") as enhance,
        ):
            processor._save_debug_plate_crops("car1", "event1", 123, [2], [raw])

            self.assertFalse(os.path.exists(os.path.join(clips_dir, "lpr")))
            enhance.assert_not_called()

    def test_cluster_selection_logs_reason(self) -> None:
        processor = self._processor(True)

        with self.assertLogs(
            "myVision.data_processing.common.license_plate.mixin",
            level="DEBUG",
        ) as logs:
            processor._get_cluster_rep(
                "car1",
                [
                    self._variant("京K·S0537", 0.9),
                    self._variant("京KS0537", 0.99),
                ],
            )

        output = "\n".join(logs.output)
        self.assertIn("selected_plate", output)
        self.assertIn("selection_reason", output)
        self.assertIn("support=", output)


class TestPlateVehicleAssociation(unittest.TestCase):
    def _processor(self) -> LicensePlateProcessingMixin:
        processor = LicensePlateProcessingMixin.__new__(LicensePlateProcessingMixin)
        processor.lpr_config = LicensePlateRecognitionConfig(min_plate_length=4)
        processor.config = SimpleNamespace(
            cameras={
                "car1": SimpleNamespace(lpr=CameraLicensePlateRecognitionConfig())
            },
            lpr=processor.lpr_config,
        )
        processor.cluster_threshold = 0.85
        return processor

    def _candidate(
        self,
        frame_box: tuple[int, int, int, int],
        score: float = 0.9,
    ) -> tuple:
        return (frame_box, score, (0, 0, 10, 10), (100, 100))

    def test_maps_plate_box_from_scaled_crop(self) -> None:
        processor = self._processor()

        mapped = processor._map_plate_box_to_frame(
            (10, 20, 110, 40), (100, 50, 300, 250), 2
        )

        self.assertEqual(mapped, (105, 60, 155, 70))

    def test_anchor_accepts_plate_in_lower_center(self) -> None:
        processor = self._processor()

        self.assertIsNotNone(
            processor._plate_anchor_distance((170, 220, 230, 250), (100, 100, 300, 300))
        )

    def test_anchor_rejects_plate_above_vehicle(self) -> None:
        processor = self._processor()

        self.assertIsNone(
            processor._plate_anchor_distance((170, 110, 230, 140), (100, 100, 300, 300))
        )

    def test_anchor_rejects_plate_left_of_vehicle(self) -> None:
        processor = self._processor()

        self.assertIsNone(
            processor._plate_anchor_distance((90, 220, 130, 250), (100, 100, 300, 300))
        )

    def test_anchor_rejects_plate_right_of_vehicle(self) -> None:
        processor = self._processor()

        self.assertIsNone(
            processor._plate_anchor_distance((270, 220, 310, 250), (100, 100, 300, 300))
        )

    def test_anchor_rejects_plate_outside_vehicle(self) -> None:
        processor = self._processor()

        self.assertIsNone(
            processor._plate_anchor_distance((170, 400, 230, 430), (100, 100, 300, 300))
        )

    def test_anchor_allows_bottom_overflow_when_car_is_clipped(self) -> None:
        processor = self._processor()

        self.assertIsNotNone(
            processor._plate_anchor_distance(
                (170, 440, 230, 490),
                (100, 300, 300, 479),
                (480, 852, 3),
            )
        )

    def test_selects_nearest_plate_instead_of_highest_score(self) -> None:
        processor = self._processor()
        car_box = (100, 300, 300, 500)
        own_plate = (170, 420, 230, 450)
        background_plate = (135, 405, 165, 420)
        candidates = [
            self._candidate(background_plate, 0.99),
            self._candidate(own_plate, 0.70),
        ]

        selected = processor._select_plate_candidate(
            candidates, car_box, [], (720, 1280, 3)
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected[0], own_plate)

    def test_excludes_plate_inside_another_vehicle(self) -> None:
        processor = self._processor()
        car_box = (100, 300, 300, 500)
        plate_box = (170, 420, 230, 450)
        other_car_box = (150, 400, 250, 470)

        without_other = processor._select_plate_candidate(
            [self._candidate(plate_box)], car_box, [], (720, 1280, 3)
        )
        with_other = processor._select_plate_candidate(
            [self._candidate(plate_box)],
            car_box,
            [other_car_box],
            (720, 1280, 3),
        )

        self.assertIsNotNone(without_other)
        self.assertIsNone(with_other)

    def test_edge_clipped_plate_is_recropped_with_context(self) -> None:
        processor = self._processor()
        detection_image = np.zeros((720, 1280, 3), dtype=np.uint8)
        context_image = np.zeros((720, 1280, 3), dtype=np.uint8)
        car_box = (100, 300, 300, 500)

        with patch.object(
            processor,
            "_detect_license_plate_candidates",
            side_effect=[
                [((150, 350, 250, 400), 0.95)],
                [((250, 420, 350, 470), 0.90)],
            ],
        ) as detect_mock:
            result = processor._detect_plate_candidates_for_car(
                "car1",
                detection_image,
                context_image,
                car_box,
                [],
                (720, 1280, 3),
            )

        self.assertEqual(detect_mock.call_count, 2)
        self.assertNotIn("rejected_reason", result)
        self.assertEqual(result["plate_box"], (185, 480, 235, 505))

    def test_still_clipped_plate_is_rejected(self) -> None:
        processor = self._processor()
        detection_image = np.zeros((720, 1280, 3), dtype=np.uint8)
        context_image = np.zeros((720, 1280, 3), dtype=np.uint8)
        car_box = (100, 300, 300, 500)

        with patch.object(
            processor,
            "_detect_license_plate_candidates",
            side_effect=[
                [((150, 350, 250, 400), 0.95)],
                [((0, 420, 100, 470), 0.90)],
            ],
        ):
            result = processor._detect_plate_candidates_for_car(
                "car1",
                detection_image,
                context_image,
                car_box,
                [],
                (720, 1280, 3),
            )

        self.assertEqual(result["rejected_reason"], "edge_clipped")

    def test_plate_outside_vehicle_is_rejected(self) -> None:
        processor = self._processor()
        detection_image = np.zeros((720, 1280, 3), dtype=np.uint8)
        context_image = np.zeros((720, 1280, 3), dtype=np.uint8)

        with patch.object(
            processor,
            "_detect_license_plate_candidates",
            return_value=[((150, 50, 250, 80), 0.95)],
        ):
            result = processor._detect_plate_candidates_for_car(
                "car1",
                detection_image,
                context_image,
                (100, 300, 300, 500),
                [],
                (720, 1280, 3),
            )

        self.assertEqual(result["rejected_reason"], "outside_vehicle")

    def test_context_motion_mask_preserves_pixels_inside_box(self) -> None:
        processor = self._processor()
        image = np.full((20, 20, 3), 255, dtype=np.uint8)
        motion_mask = np.zeros((20, 20), dtype=np.uint8)
        motion_mask[5:15, 5:15] = 1
        box = (5, 5, 15, 15)

        masked = processor._apply_context_motion_mask(image, motion_mask, box)

        self.assertTrue((masked[5:15, 5:15] == 255).all())
        self.assertTrue((masked[0:5, :] == 0).all())

    def test_low_motion_skips_lpr_only_when_moving(self) -> None:
        processor = self._processor()

        self.assertTrue(processor._should_skip_lpr_for_low_motion(0.0, False))
        self.assertFalse(processor._should_skip_lpr_for_low_motion(0.0, True))
        self.assertFalse(processor._should_skip_lpr_for_low_motion(0.5, False))


if __name__ == "__main__":
    unittest.main()
