"""Equivalence verification of an optimized artifact.

Verification runs the original model and the optimized artifact on the same
fixed-seed input and compares the RAW output tensors, shape and values, against
the tolerance the backend declares. Post-processed detections are deliberately
not compared: thresholds and NMS hide numerical differences that matter.

An input that cannot be constructed, or an inference that fails on either
side, counts as a failed verification, so an artifact is only adopted when it
was actually proven equivalent.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from myVision.detectors.adaptation.capabilities import EquivalenceTolerance

logger = logging.getLogger(__name__)

# The seed is fixed so the same model always produces the same verification
# input, which keeps a recorded verification result reproducible.
FIXED_SEED = 20240501

_LAYOUT_TRANSPOSES: Mapping[str, tuple[int, int, int, int] | None] = {
    "nhwc": None,
    "nchw": (0, 3, 1, 2),
    "hwnc": (1, 2, 0, 3),
    "hwcn": (1, 2, 3, 0),
}


@dataclass(frozen=True)
class ModelInputParams:
    """The declared input parameters of a detection model."""

    width: int
    height: int
    input_tensor: str
    input_pixel_format: str
    input_dtype: str
    model_type: str | None = None

    @classmethod
    def from_model_config(cls, model: Any) -> "ModelInputParams":
        """Read the parameters from a ModelConfig-like object."""

        def value(name: str, default: str) -> str:
            declared = getattr(model, name, default)
            return str(getattr(declared, "value", declared))

        return cls(
            width=int(getattr(model, "width", 320)),
            height=int(getattr(model, "height", 320)),
            input_tensor=value("input_tensor", "nhwc"),
            input_pixel_format=value("input_pixel_format", "rgb"),
            input_dtype=value("input_dtype", "int"),
            model_type=value("model_type", "") or None,
        )


@dataclass(frozen=True)
class EquivalenceInputs:
    """The same logical input, expressed for each side of the comparison."""

    reference: dict[str, np.ndarray]
    artifact: dict[str, np.ndarray]


@dataclass(frozen=True)
class EquivalenceResult:
    """The outcome of comparing an artifact against the original model."""

    passed: bool
    completed: bool
    reason: str
    max_abs_diff: float | None = None
    max_rel_diff: float | None = None
    output_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "completed": self.completed,
            "reason": self.reason,
            "max_abs_diff": self.max_abs_diff,
            "max_rel_diff": self.max_rel_diff,
            "output_count": self.output_count,
        }


def build_fixed_input(params: ModelInputParams) -> np.ndarray:
    """The fixed-seed input a detector would feed this model.

    Args:
        params: The model's declared input parameters

    Returns:
        An array in the model's declared layout and data type
    """
    rng = np.random.default_rng(FIXED_SEED)
    frame = rng.integers(
        0, 256, size=(1, params.height, params.width, 3), dtype=np.uint8
    )

    if params.input_pixel_format == "bgr":
        frame = frame[:, :, :, ::-1]

    transpose = _LAYOUT_TRANSPOSES.get(params.input_tensor)

    if transpose is None and params.input_tensor != "nhwc":
        raise ValueError(f"unsupported input tensor layout '{params.input_tensor}'")

    if transpose is not None:
        frame = np.transpose(frame, transpose)

    if params.input_dtype == "float":
        return np.ascontiguousarray(frame.astype(np.float32) / 255)

    if params.input_dtype == "float_denorm":
        return np.ascontiguousarray(frame.astype(np.float32))

    return np.ascontiguousarray(frame)


def build_equivalence_inputs(
    params: ModelInputParams,
    *,
    reference_name: str,
    artifact_name: str,
    reference_transform: Callable[[np.ndarray], np.ndarray] | None = None,
) -> EquivalenceInputs:
    """Build the input each side of the comparison must receive.

    Args:
        params: The model's declared input parameters
        reference_name: Input name of the original model
        artifact_name: Input name of the optimized artifact
        reference_transform: How the artifact's input domain maps onto the
            original model's, for backends that bake normalization into the
            exported graph

    Returns:
        The inputs for the original model and for the artifact
    """
    artifact_input = build_fixed_input(params)
    reference_input = (
        reference_transform(artifact_input)
        if reference_transform is not None
        else artifact_input
    )

    return EquivalenceInputs(
        reference={reference_name: reference_input},
        artifact={artifact_name: artifact_input},
    )


def _as_arrays(outputs: Any) -> list[np.ndarray]:
    if isinstance(outputs, np.ndarray):
        return [outputs]

    if isinstance(outputs, Sequence) and not isinstance(outputs, (str, bytes)):
        return [np.asarray(output) for output in outputs]

    if isinstance(outputs, Mapping):
        return [np.asarray(value) for value in outputs.values()]

    raise TypeError(f"unsupported model output type {type(outputs).__name__}")


def compare_outputs(
    reference: Any,
    candidate: Any,
    tolerance: EquivalenceTolerance,
) -> EquivalenceResult:
    """Compare the raw output tensors of both sides.

    Args:
        reference: Outputs of the original model
        candidate: Outputs of the optimized artifact
        tolerance: The tolerance the backend declares

    Returns:
        The comparison result, including the largest observed deviation
    """
    try:
        expected = _as_arrays(reference)
        actual = _as_arrays(candidate)
    except (TypeError, ValueError) as err:
        return EquivalenceResult(
            passed=False,
            completed=False,
            reason=f"the model outputs could not be read: {err}",
        )

    if not expected or not actual:
        # a runner that returns nothing ran no inference, for example
        # OpenVINO swallowing an inference error, so nothing was compared
        return EquivalenceResult(
            passed=False,
            completed=False,
            reason=(
                f"no output tensors were compared (the original model returned "
                f"{len(expected)}, the artifact returned {len(actual)})"
            ),
            output_count=len(actual),
        )

    if len(expected) != len(actual):
        return EquivalenceResult(
            passed=False,
            completed=True,
            reason=(
                f"the artifact returns {len(actual)} output tensors, the original "
                f"model returns {len(expected)}"
            ),
            output_count=len(actual),
        )

    max_abs_diff = 0.0
    max_rel_diff = 0.0

    for index, (expected_tensor, actual_tensor) in enumerate(zip(expected, actual)):
        if expected_tensor.shape != actual_tensor.shape:
            return EquivalenceResult(
                passed=False,
                completed=True,
                reason=(
                    f"output {index} has shape {actual_tensor.shape}, the original "
                    f"model has {expected_tensor.shape}"
                ),
                output_count=len(actual),
            )

        expected_float = expected_tensor.astype(np.float64)
        actual_float = actual_tensor.astype(np.float64)

        if not np.isfinite(expected_float).all() or not np.isfinite(actual_float).all():
            return EquivalenceResult(
                passed=False,
                completed=True,
                reason=f"output {index} contains values that are not finite",
                output_count=len(actual),
            )

        difference = np.abs(expected_float - actual_float)
        denominator = np.maximum(np.abs(expected_float), np.abs(actual_float))
        denominator = np.where(denominator == 0, 1.0, denominator)
        relative = difference / denominator

        max_abs_diff = max(
            max_abs_diff, float(difference.max()) if difference.size else 0.0
        )
        max_rel_diff = max(
            max_rel_diff, float(relative.max()) if relative.size else 0.0
        )

        if not np.allclose(
            expected_float,
            actual_float,
            atol=tolerance.atol,
            rtol=tolerance.rtol,
        ):
            return EquivalenceResult(
                passed=False,
                completed=True,
                reason=(
                    f"output {index} differs by up to {max_abs_diff:g} absolute and "
                    f"{max_rel_diff:g} relative, tolerance is atol "
                    f"{tolerance.atol:g} and rtol {tolerance.rtol:g}"
                ),
                max_abs_diff=max_abs_diff,
                max_rel_diff=max_rel_diff,
                output_count=len(actual),
            )

    return EquivalenceResult(
        passed=True,
        completed=True,
        reason=(
            f"all {len(expected)} output tensors match within atol "
            f"{tolerance.atol:g} and rtol {tolerance.rtol:g}"
        ),
        max_abs_diff=max_abs_diff,
        max_rel_diff=max_rel_diff,
        output_count=len(expected),
    )


def verify(
    reference_run: Callable[[dict[str, np.ndarray]], Any],
    artifact_run: Callable[[dict[str, np.ndarray]], Any],
    inputs: EquivalenceInputs,
    tolerance: EquivalenceTolerance,
) -> EquivalenceResult:
    """Run both sides on the fixed input and compare their raw outputs.

    Args:
        reference_run: Runs the original model
        artifact_run: Runs the optimized artifact
        inputs: The input each side must receive
        tolerance: The tolerance the backend declares

    Returns:
        The verification result; a verification that could not complete is
        reported as a failure so the artifact is never adopted unverified
    """
    try:
        reference_outputs = reference_run(inputs.reference)
    except Exception as err:
        logger.debug("The original model failed during verification", exc_info=True)
        return EquivalenceResult(
            passed=False,
            completed=False,
            reason=f"the original model could not run the verification input: {err}",
        )

    try:
        artifact_outputs = artifact_run(inputs.artifact)
    except Exception as err:
        logger.debug("The artifact failed during verification", exc_info=True)
        return EquivalenceResult(
            passed=False,
            completed=False,
            reason=f"the optimized artifact could not run the verification input: {err}",
        )

    return compare_outputs(reference_outputs, artifact_outputs, tolerance)
