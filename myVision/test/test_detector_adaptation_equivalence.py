"""Tests for equivalence verification of an optimized artifact."""

import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

from myVision.detectors.adaptation.artifacts import ArtifactStore
from myVision.detectors.adaptation.capabilities import (
    BackendCapability,
    EquivalenceTolerance,
    capability_for,
)
from myVision.detectors.adaptation.equivalence import (
    FIXED_SEED,
    EquivalenceInputs,
    EquivalenceResult,
    ModelInputParams,
    build_equivalence_inputs,
    build_fixed_input,
    compare_outputs,
    verify,
)
from myVision.detectors.detector_config import (
    InputDTypeEnum,
    InputTensorEnum,
    ModelTypeEnum,
    PixelFormatEnum,
)

SOURCE_DIGEST = "d" * 64
SOURCE_PATH = "/models/detector.onnx"
TOLERANCE = EquivalenceTolerance(atol=0.01, rtol=0.01)


def _params(
    *,
    width: int = 8,
    height: int = 6,
    input_tensor: str = "nhwc",
    input_pixel_format: str = "rgb",
    input_dtype: str = "int",
    model_type: str | None = None,
) -> ModelInputParams:
    return ModelInputParams(
        width=width,
        height=height,
        input_tensor=input_tensor,
        input_pixel_format=input_pixel_format,
        input_dtype=input_dtype,
        model_type=model_type,
    )


def _inputs(
    params: ModelInputParams | None = None,
    *,
    reference_name: str = "images",
    artifact_name: str = "input",
    reference_transform: Callable[[np.ndarray], np.ndarray] | None = None,
) -> EquivalenceInputs:
    return build_equivalence_inputs(
        params or _params(),
        reference_name=reference_name,
        artifact_name=artifact_name,
        reference_transform=reference_transform,
    )


def _verify_with_built_inputs(
    params: ModelInputParams,
    reference_run: Callable[[dict[str, np.ndarray]], Any],
    artifact_run: Callable[[dict[str, np.ndarray]], Any],
    tolerance: EquivalenceTolerance,
) -> EquivalenceResult:
    """Verify the way a loader does, by building the fixed input first.

    The input has to exist before either side can run, so an input that cannot
    be constructed is a verification that could not complete.
    """
    try:
        inputs = _inputs(params)
    except ValueError as err:
        return EquivalenceResult(
            passed=False,
            completed=False,
            reason=f"the verification input could not be built: {err}",
        )

    return verify(reference_run, artifact_run, inputs, tolerance)


class TestFixedInput(unittest.TestCase):
    def test_the_same_parameters_always_produce_the_same_input(self) -> None:
        params = _params(width=32, height=24)

        first = build_fixed_input(params)
        second = build_fixed_input(params)

        self.assertTrue(np.array_equal(first, second))
        self.assertEqual(first.dtype, second.dtype)

    def test_the_input_respects_the_declared_width_and_height(self) -> None:
        for width, height in ((8, 6), (320, 320), (640, 480)):
            with self.subTest(width=width, height=height):
                frame = build_fixed_input(_params(width=width, height=height))
                self.assertEqual(frame.shape, (1, height, width, 3))

    def test_the_input_respects_the_declared_layout(self) -> None:
        expected = {
            "nhwc": (1, 6, 8, 3),
            "nchw": (1, 3, 6, 8),
            "hwnc": (6, 8, 1, 3),
            "hwcn": (6, 8, 3, 1),
        }

        for layout, shape in expected.items():
            with self.subTest(layout=layout):
                frame = build_fixed_input(_params(input_tensor=layout))
                self.assertEqual(frame.shape, shape)
                self.assertEqual(frame.size, 1 * 6 * 8 * 3)

    def test_every_layout_carries_the_same_pixels(self) -> None:
        nhwc = build_fixed_input(_params(input_tensor="nhwc"))

        self.assertTrue(
            np.array_equal(
                build_fixed_input(_params(input_tensor="nchw")),
                np.transpose(nhwc, (0, 3, 1, 2)),
            )
        )
        self.assertTrue(
            np.array_equal(
                build_fixed_input(_params(input_tensor="hwnc")),
                np.transpose(nhwc, (1, 2, 0, 3)),
            )
        )
        self.assertTrue(
            np.array_equal(
                build_fixed_input(_params(input_tensor="hwcn")),
                np.transpose(nhwc, (1, 2, 3, 0)),
            )
        )

    def test_the_input_respects_the_declared_pixel_format(self) -> None:
        rgb = build_fixed_input(_params(input_pixel_format="rgb"))
        bgr = build_fixed_input(_params(input_pixel_format="bgr"))

        self.assertTrue(np.array_equal(bgr, rgb[:, :, :, ::-1]))

    def test_the_pixel_format_is_applied_before_the_layout(self) -> None:
        rgb = build_fixed_input(_params(input_tensor="nchw", input_pixel_format="rgb"))
        bgr = build_fixed_input(_params(input_tensor="nchw", input_pixel_format="bgr"))

        self.assertTrue(np.array_equal(bgr, rgb[:, ::-1, :, :]))

    def test_the_input_respects_the_declared_dtype(self) -> None:
        as_int = build_fixed_input(_params(input_dtype="int"))
        as_float = build_fixed_input(_params(input_dtype="float"))
        as_denorm = build_fixed_input(_params(input_dtype="float_denorm"))

        self.assertEqual(as_int.dtype, np.uint8)
        self.assertEqual(as_float.dtype, np.float32)
        self.assertEqual(as_denorm.dtype, np.float32)

        self.assertGreaterEqual(int(as_int.min()), 0)
        self.assertLessEqual(int(as_int.max()), 255)
        self.assertGreaterEqual(float(as_float.min()), 0.0)
        self.assertLessEqual(float(as_float.max()), 1.0)
        self.assertGreaterEqual(float(as_denorm.min()), 0.0)
        self.assertLessEqual(float(as_denorm.max()), 255.0)

        # the normalized input is the same frame, scaled
        self.assertTrue(np.allclose(as_float, as_int.astype(np.float32) / 255))
        self.assertTrue(np.array_equal(as_denorm, as_int.astype(np.float32)))

    def test_the_input_rejects_an_unsupported_layout(self) -> None:
        with self.assertRaises(ValueError) as raised:
            build_fixed_input(_params(input_tensor="nwhc"))

        self.assertIn("nwhc", str(raised.exception))

    def test_the_input_is_a_contiguous_array(self) -> None:
        for layout in ("nhwc", "nchw", "hwnc", "hwcn"):
            with self.subTest(layout=layout):
                self.assertTrue(
                    build_fixed_input(_params(input_tensor=layout)).flags[
                        "C_CONTIGUOUS"
                    ]
                )

    def test_the_seed_is_fixed(self) -> None:
        expected = np.random.default_rng(FIXED_SEED).integers(
            0, 256, size=(1, 6, 8, 3), dtype=np.uint8
        )
        self.assertTrue(np.array_equal(build_fixed_input(_params()), expected))


class TestModelInputParams(unittest.TestCase):
    def test_parameters_are_read_from_a_model_config(self) -> None:
        model = SimpleNamespace(
            width=640,
            height=480,
            input_tensor=InputTensorEnum.nchw,
            input_pixel_format=PixelFormatEnum.bgr,
            input_dtype=InputDTypeEnum.float,
            model_type=ModelTypeEnum.yolox,
        )

        params = ModelInputParams.from_model_config(model)

        self.assertEqual(params.width, 640)
        self.assertEqual(params.height, 480)
        self.assertEqual(params.input_tensor, "nchw")
        self.assertEqual(params.input_pixel_format, "bgr")
        self.assertEqual(params.input_dtype, "float")
        self.assertEqual(params.model_type, "yolox")

    def test_plain_string_values_are_read_as_they_are(self) -> None:
        model = SimpleNamespace(
            width=320,
            height=320,
            input_tensor="hwcn",
            input_pixel_format="rgb",
            input_dtype="int",
            model_type="ssd",
        )

        params = ModelInputParams.from_model_config(model)

        self.assertEqual(params.input_tensor, "hwcn")
        self.assertEqual(params.model_type, "ssd")

    def test_defaults_are_used_for_a_model_that_declares_nothing(self) -> None:
        params = ModelInputParams.from_model_config(SimpleNamespace())

        self.assertEqual(params.width, 320)
        self.assertEqual(params.height, 320)
        self.assertEqual(params.input_tensor, "nhwc")
        self.assertEqual(params.input_pixel_format, "rgb")
        self.assertEqual(params.input_dtype, "int")
        self.assertIsNone(params.model_type)


class TestEquivalenceInputs(unittest.TestCase):
    def test_both_sides_receive_the_same_logical_input(self) -> None:
        inputs = _inputs()

        reference = inputs.reference["images"]
        artifact = inputs.artifact["input"]

        self.assertTrue(np.array_equal(reference, artifact))
        self.assertEqual(reference.dtype, artifact.dtype)
        self.assertEqual(reference.shape, artifact.shape)

    def test_each_side_uses_its_own_input_name(self) -> None:
        inputs = _inputs(
            reference_name="original_input", artifact_name="optimized_input"
        )

        self.assertEqual(list(inputs.reference), ["original_input"])
        self.assertEqual(list(inputs.artifact), ["optimized_input"])

    def test_a_reference_transform_maps_the_artifact_input_domain(self) -> None:
        inputs = _inputs(
            reference_transform=lambda frame: frame.astype(np.float32) / 255
        )

        artifact = inputs.artifact["input"]
        reference = inputs.reference["images"]

        self.assertEqual(artifact.dtype, np.uint8)
        self.assertEqual(reference.dtype, np.float32)
        self.assertTrue(np.allclose(reference, artifact.astype(np.float32) / 255))

    def test_the_inputs_are_deterministic(self) -> None:
        first = _inputs()
        second = _inputs()

        self.assertTrue(
            np.array_equal(first.artifact["input"], second.artifact["input"])
        )
        self.assertTrue(
            np.array_equal(first.reference["images"], second.reference["images"])
        )


class TestCompareOutputs(unittest.TestCase):
    def test_passes_when_the_tensors_match_within_tolerance(self) -> None:
        reference = [np.array([[0.1, 0.2]]), np.array([[1.0, 2.0]])]
        candidate = [np.array([[0.1005, 0.2]]), np.array([[1.0, 2.001]])]

        result = compare_outputs(reference, candidate, TOLERANCE)

        self.assertTrue(result.passed)
        self.assertTrue(result.completed)
        self.assertEqual(result.output_count, 2)
        self.assertIsNotNone(result.max_abs_diff)
        self.assertIsNotNone(result.max_rel_diff)
        self.assertLessEqual(result.max_abs_diff, TOLERANCE.atol + 0.01)
        self.assertTrue(result.reason.strip())

    def test_passes_for_identical_outputs(self) -> None:
        reference = [np.array([[0.1, 0.2]])]

        result = compare_outputs(reference, [reference[0].copy()], TOLERANCE)

        self.assertTrue(result.passed)
        self.assertEqual(result.max_abs_diff, 0.0)
        self.assertEqual(result.max_rel_diff, 0.0)

    def test_records_the_deviation_when_a_value_exceeds_atol(self) -> None:
        tolerance = EquivalenceTolerance(atol=0.001, rtol=0.0)
        reference = [np.array([[0.0, 1.0]])]
        candidate = [np.array([[0.5, 1.0]])]

        result = compare_outputs(reference, candidate, tolerance)

        self.assertFalse(result.passed)
        self.assertTrue(result.completed)
        self.assertEqual(result.output_count, 1)
        self.assertAlmostEqual(result.max_abs_diff, 0.5)
        self.assertAlmostEqual(result.max_rel_diff, 1.0)
        self.assertIn("0.5", result.reason)

    def test_records_the_deviation_when_a_value_exceeds_rtol(self) -> None:
        tolerance = EquivalenceTolerance(atol=0.0, rtol=0.1)
        reference = [np.array([[1.0]])]
        candidate = [np.array([[1.2]])]

        result = compare_outputs(reference, candidate, tolerance)

        self.assertFalse(result.passed)
        self.assertTrue(result.completed)
        self.assertAlmostEqual(result.max_abs_diff, 0.2)
        self.assertAlmostEqual(result.max_rel_diff, 0.2 / 1.2)

    def test_passes_when_a_large_value_differs_within_rtol(self) -> None:
        tolerance = EquivalenceTolerance(atol=0.001, rtol=0.1)
        reference = [np.array([[100.0]])]
        candidate = [np.array([[105.0]])]

        result = compare_outputs(reference, candidate, tolerance)

        self.assertTrue(result.passed)
        self.assertAlmostEqual(result.max_abs_diff, 5.0)

    def test_fails_when_the_shapes_differ(self) -> None:
        reference = [np.array([[0.1, 0.2]])]
        candidate = [np.array([[0.1, 0.2, 0.3]])]

        result = compare_outputs(reference, candidate, TOLERANCE)

        self.assertFalse(result.passed)
        self.assertTrue(result.completed)
        self.assertIn("shape", result.reason)

    def test_fails_when_the_output_count_differs(self) -> None:
        reference = [np.array([[0.1]]), np.array([[0.2]])]
        candidate = [np.array([[0.1]])]

        result = compare_outputs(reference, candidate, TOLERANCE)

        self.assertFalse(result.passed)
        self.assertTrue(result.completed)
        self.assertEqual(result.output_count, 1)
        self.assertIn("output tensors", result.reason)

    def test_fails_when_an_output_is_not_finite(self) -> None:
        reference = [np.array([[0.1, 0.2]])]
        candidate = [np.array([[np.nan, 0.2]])]

        result = compare_outputs(reference, candidate, TOLERANCE)

        self.assertFalse(result.passed)
        self.assertTrue(result.completed)
        self.assertIn("finite", result.reason)

    def test_cannot_complete_when_the_outputs_cannot_be_read(self) -> None:
        result = compare_outputs([np.array([[0.1]])], "not an array", TOLERANCE)

        self.assertFalse(result.passed)
        self.assertFalse(result.completed)
        self.assertIn("could not be read", result.reason)

    def test_accepts_a_single_array_a_sequence_and_a_mapping(self) -> None:
        expected = np.array([[0.1, 0.2]])

        self.assertTrue(compare_outputs(expected, expected, TOLERANCE).passed)
        self.assertTrue(compare_outputs([expected], (expected,), TOLERANCE).passed)
        self.assertTrue(
            compare_outputs({"boxes": expected}, {"boxes": expected}, TOLERANCE).passed
        )

    def test_reports_the_result_as_a_dictionary(self) -> None:
        payload = compare_outputs([np.array([[0.1]])], [np.array([[0.1]])], TOLERANCE)

        self.assertEqual(
            sorted(payload.to_dict()),
            [
                "completed",
                "max_abs_diff",
                "max_rel_diff",
                "output_count",
                "passed",
                "reason",
            ],
        )


class TestVerify(unittest.TestCase):
    def test_passes_when_both_runs_agree(self) -> None:
        inputs = _inputs()

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            return {"scores": feed["images"].astype(np.float32) / 255}

        def artifact_run(feed: dict[str, np.ndarray]) -> Any:
            return {"scores": feed["input"].astype(np.float32) / 255 + 0.0001}

        result = verify(reference_run, artifact_run, inputs, TOLERANCE)

        self.assertTrue(result.passed)
        self.assertTrue(result.completed)
        self.assertEqual(result.output_count, 1)

    def test_both_runs_receive_the_same_input(self) -> None:
        inputs = _inputs()
        seen: list[np.ndarray] = []

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            seen.append(feed["images"])
            return [np.zeros((1, 2), dtype=np.float32)]

        def artifact_run(feed: dict[str, np.ndarray]) -> Any:
            seen.append(feed["input"])
            return [np.zeros((1, 2), dtype=np.float32)]

        verify(reference_run, artifact_run, inputs, TOLERANCE)

        self.assertEqual(len(seen), 2)
        self.assertTrue(np.array_equal(seen[0], seen[1]))

    def test_fails_when_the_artifact_output_exceeds_the_tolerance(self) -> None:
        inputs = _inputs()

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            return [np.array([[0.0, 1.0]], dtype=np.float32)]

        def artifact_run(feed: dict[str, np.ndarray]) -> Any:
            return [np.array([[0.5, 1.0]], dtype=np.float32)]

        result = verify(reference_run, artifact_run, inputs, TOLERANCE)

        self.assertFalse(result.passed)
        self.assertTrue(result.completed)
        self.assertAlmostEqual(result.max_abs_diff, 0.5)

    def test_cannot_complete_when_the_reference_run_raises(self) -> None:
        inputs = _inputs()
        artifact_calls: list[int] = []

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            raise RuntimeError("the original model cannot run")

        def artifact_run(feed: dict[str, np.ndarray]) -> Any:
            artifact_calls.append(1)
            return [np.zeros((1, 2), dtype=np.float32)]

        result = verify(reference_run, artifact_run, inputs, TOLERANCE)

        self.assertFalse(result.passed)
        self.assertFalse(result.completed)
        self.assertIn("original model", result.reason)
        self.assertIn("the original model cannot run", result.reason)
        self.assertEqual(artifact_calls, [])

    def test_cannot_complete_when_the_artifact_run_raises(self) -> None:
        inputs = _inputs()

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            return [np.zeros((1, 2), dtype=np.float32)]

        def artifact_run(feed: dict[str, np.ndarray]) -> Any:
            raise RuntimeError("the artifact cannot run")

        result = verify(reference_run, artifact_run, inputs, TOLERANCE)

        self.assertFalse(result.passed)
        self.assertFalse(result.completed)
        self.assertIn("optimized artifact", result.reason)
        self.assertIn("the artifact cannot run", result.reason)

    def test_cannot_complete_when_the_fixed_input_cannot_be_built(self) -> None:
        params = _params(input_tensor="nwhc")
        runs: list[int] = []

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            runs.append(1)
            return [np.zeros((1, 2), dtype=np.float32)]

        def artifact_run(feed: dict[str, np.ndarray]) -> Any:
            runs.append(1)
            return [np.zeros((1, 2), dtype=np.float32)]

        with self.assertRaises(ValueError):
            build_fixed_input(params)

        result = _verify_with_built_inputs(
            params, reference_run, artifact_run, TOLERANCE
        )

        self.assertFalse(result.passed)
        self.assertFalse(result.completed)
        self.assertIn("could not be built", result.reason)
        self.assertEqual(runs, [])


class TestArtifactAdoption(unittest.TestCase):
    """An artifact is only adopted when its verification actually passed."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = ArtifactStore(Path(self._tmp.name) / "optimized")
        self.capability = self._capability()

    @staticmethod
    def _capability() -> BackendCapability:
        capability = capability_for("rknn")

        if capability is None:
            raise RuntimeError(
                "the capability table no longer declares the rknn backend"
            )

        return capability

    def _publish(self, fingerprint: str, verification: dict[str, Any] | None) -> None:
        staging = self.store.new_staging_dir(fingerprint)
        artifact = staging / self.capability.artifact_subdir / "detector.rknn"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"rknn-artifact")

        metadata: dict[str, Any] = {
            "fingerprint": fingerprint,
            "backend": self.capability.key,
            "source_model": {
                "path": SOURCE_PATH,
                "digest": SOURCE_DIGEST,
                "model_id": None,
            },
        }

        if verification is not None:
            metadata["verification"] = verification

        self.store.publish(fingerprint, staging, artifact, metadata)

    def test_an_artifact_that_failed_verification_is_never_adopted(self) -> None:
        fingerprint = "a" * 64
        result = compare_outputs([np.array([[0.0]])], [np.array([[0.5]])], TOLERANCE)
        self.assertFalse(result.passed)
        self._publish(fingerprint, result.to_dict())

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("equivalence", reason)

    def test_an_artifact_whose_verification_could_not_complete_is_never_adopted(
        self,
    ) -> None:
        fingerprint = "b" * 64
        inputs = _inputs()

        def reference_run(feed: dict[str, np.ndarray]) -> Any:
            raise RuntimeError("the original model cannot run")

        result = verify(
            reference_run,
            lambda feed: [np.zeros((1, 2), dtype=np.float32)],
            inputs,
            TOLERANCE,
        )
        self.assertFalse(result.passed)
        self.assertFalse(result.completed)
        self._publish(fingerprint, result.to_dict())

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("equivalence", reason)

    def test_an_artifact_without_a_recorded_verification_is_never_adopted(self) -> None:
        fingerprint = "c" * 64
        self._publish(fingerprint, None)

        artifact, reason = self.store.validate(
            fingerprint, self.capability, SOURCE_DIGEST
        )

        self.assertIsNone(artifact)
        self.assertIn("equivalence", reason)

    def test_an_artifact_whose_verification_passed_is_recorded_as_usable(self) -> None:
        fingerprint = "d" * 64
        result = compare_outputs([np.array([[0.0]])], [np.array([[0.0]])], TOLERANCE)
        self.assertTrue(result.passed)
        self._publish(fingerprint, result.to_dict())

        metadata = self.store.read_metadata(fingerprint)

        self.assertIsNotNone(metadata)
        self.assertIs(metadata["verification"]["passed"], True)
        self.assertIs(metadata["verification"]["completed"], True)
