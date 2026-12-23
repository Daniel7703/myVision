"""Unconfirmed annotation candidates: auto detection and prompt segmentation.

Nothing in this module writes into a dataset. A candidate only becomes an
annotation when an administrator confirms it, and that confirmation happens in
the annotation API.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import cv2
import numpy as np

from myVision.detection_dataset import storage
from myVision.detection_dataset.models import METHOD_AUTO_DETECT, METHOD_SEGMENTATION
from myVision.detection_dataset.storage import DatasetStorageError
from myVision.object_detection.ondemand import (
    DEFAULT_ONDEMAND_TIMEOUT,
    OnDemandDetectionError,
    OnDemandDetectionTimeout,
    SubscriberFactory,
    detect_hosts_on_demand,
)

logger = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"

SEGMENTATION_SUBDIR = "segmentation"
SEGMENTATION_MODEL_NAMES = ("model.onnx", "model.xml")
DEFAULT_SEGMENTATION_TIMEOUT = 5.0
SEGMENTATION_INPUT_SIZE = 256

# Number of prompt channels appended to the three image channels. A
# deployment provided segmentation model receives one channel for positive
# points, one for negative points and one for the box prompt.
SEGMENTATION_PROMPT_CHANNELS = 3


@dataclass(frozen=True)
class Candidate:
    """An unconfirmed region suggested for annotation."""

    label: str
    confidence: float
    box: tuple[float, float, float, float]
    source: str = METHOD_AUTO_DETECT
    confirmed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "confidence": self.confidence,
            "box": list(self.box),
            "source": self.source,
            "confirmed": self.confirmed,
        }


@dataclass(frozen=True)
class CandidateResult:
    """The outcome of a candidate request.

    ``status`` tells an empty candidate list that means nothing was detected
    apart from a detection that failed, timed out or was unavailable.
    """

    status: str = STATUS_OK
    message: str | None = None
    candidates: tuple[Candidate, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "message": self.message,
            "candidates": [candidate.to_dict() for candidate in self.candidates],
        }


def decode_image(data: bytes) -> np.ndarray:
    """Decode stored image bytes into a BGR array.

    Args:
        data: Encoded image bytes

    Returns:
        The decoded BGR image.

    Raises:
        DatasetStorageError: If the bytes are not a decodable image.
    """
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)

    if image is None:
        raise DatasetStorageError("The annotation image could not be decoded.")

    return image


def generate_detection_candidates(
    image: np.ndarray,
    *,
    detection_queue: Any,
    model_config: Any,
    labels: Sequence[str] | None = None,
    object_filters: Mapping[str, Any] | None = None,
    timeout: float = DEFAULT_ONDEMAND_TIMEOUT,
    subscriber_factory: SubscriberFactory | None = None,
) -> CandidateResult:
    """Suggest boxes with the existing on-demand detection capability.

    The request creates no event and changes no camera configuration. A failure
    is reported as a failure and never as "nothing was detected".

    Args:
        image: BGR annotation image
        detection_queue: Queue of the detector process of the running model
        model_config: Model the detector process runs
        labels: Labels the caller wants candidates for, the whole labelmap of
            the model when omitted
        object_filters: Optional object filters, empty by default
        timeout: Maximum seconds to wait for the detector result
        subscriber_factory: Optional subscriber factory, used by tests

    Returns:
        The candidate result with its status.
    """
    if detection_queue is None or model_config is None:
        return CandidateResult(
            status=STATUS_UNAVAILABLE,
            message="No detection model is available, so manual boxes are required.",
        )

    resolved_labels = (
        tuple(labels)
        if labels
        else tuple(getattr(model_config, "merged_labelmap", {}).values())
    )

    if not resolved_labels:
        return CandidateResult(
            status=STATUS_UNAVAILABLE,
            message=(
                "The running detection model exposes no labels, so manual boxes "
                "are required."
            ),
        )

    height, width = image.shape[:2]
    extra: dict[str, Any] = {}

    if subscriber_factory is not None:
        extra["subscriber_factory"] = subscriber_factory

    try:
        detections = detect_hosts_on_demand(
            detection_queue,
            model_config,
            image,
            resolved_labels,
            object_filters or {},
            width,
            height,
            timeout=timeout,
            **extra,
        )
    except OnDemandDetectionTimeout:
        return CandidateResult(
            status=STATUS_TIMEOUT,
            message=(
                f"Automatic detection timed out after {timeout:.2f}s, so manual "
                "boxes are required."
            ),
        )
    except OnDemandDetectionError as err:
        logger.warning("Automatic annotation detection failed: %s", err)
        return CandidateResult(
            status=STATUS_FAILED,
            message="Automatic detection failed, so manual boxes are required.",
        )
    except ValueError as err:
        logger.warning("Automatic annotation detection rejected the image: %s", err)
        return CandidateResult(
            status=STATUS_FAILED,
            message=(
                "The annotation image could not be prepared for detection, so "
                "manual boxes are required."
            ),
        )

    return CandidateResult(
        status=STATUS_OK,
        candidates=tuple(
            Candidate(
                label=detection.label,
                confidence=float(detection.confidence),
                box=(
                    float(detection.box[0]),
                    float(detection.box[1]),
                    float(detection.box[2]),
                    float(detection.box[3]),
                ),
                source=METHOD_AUTO_DETECT,
            )
            for detection in detections
        ),
    )


# ---- prompt assisted segmentation ----------------------------------------


@dataclass(frozen=True)
class PromptSet:
    """The prompts an administrator placed on an annotation image."""

    positive_points: tuple[tuple[float, float], ...] = ()
    negative_points: tuple[tuple[float, float], ...] = ()
    box: tuple[float, float, float, float] | None = None

    def is_empty(self) -> bool:
        return (
            not self.positive_points and not self.negative_points and self.box is None
        )


class PromptSegmenter(Protocol):
    """A deployment provided segmentation model."""

    def segment(
        self, image: np.ndarray, prompts: PromptSet, timeout: float
    ) -> list[tuple[float, float, float, float]]:
        """Return candidate regions for the prompts."""


class SegmentationUnavailable(DatasetStorageError):
    """Raised when no segmentation model is installed."""

    status_code = 503


def segmentation_root() -> str:
    """The controlled directory a deployment puts its segmentation model in."""
    return os.path.join(storage.dataset_root(), SEGMENTATION_SUBDIR)


def installed_segmentation_model() -> str | None:
    """Return the path of the installed segmentation model, if any."""
    root = segmentation_root()

    for name in SEGMENTATION_MODEL_NAMES:
        candidate = os.path.join(root, name)

        if os.path.isfile(candidate) and not os.path.islink(candidate):
            return candidate

    return None


def encode_prompt_tensor(image: np.ndarray, prompts: PromptSet) -> np.ndarray:
    """Build the input tensor of a prompt segmentation model.

    The contract is fixed so a deployment can provide a matching model: the
    image is resized to ``SEGMENTATION_INPUT_SIZE``, converted to RGB in
    ``[0, 1]`` and followed by three prompt channels of the same size. The
    first marks positive points, the second negative points and the third the
    box prompt, all as binary masks.

    Args:
        image: BGR annotation image
        prompts: Points and box the administrator placed

    Returns:
        A ``(1, 6, S, S)`` float32 tensor.
    """
    size = SEGMENTATION_INPUT_SIZE
    resized = cv2.resize(image, (size, size), interpolation=cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    height, width = image.shape[:2]

    def point_map(points: Sequence[tuple[float, float]]) -> np.ndarray:
        channel = np.zeros((size, size), dtype=np.float32)

        for x, y in points:
            column = int(
                round(min(max(x, 0.0), float(width)) / max(width, 1) * (size - 1))
            )
            row = int(
                round(min(max(y, 0.0), float(height)) / max(height, 1) * (size - 1))
            )
            cv2.circle(channel, (column, row), 3, (1.0,), -1)

        return channel

    box_channel = np.zeros((size, size), dtype=np.float32)

    if prompts.box is not None:
        x1, y1, x2, y2 = prompts.box
        scale_x = size / max(width, 1)
        scale_y = size / max(height, 1)
        left = int(round(max(min(x1, x2), 0.0) * scale_x))
        right = int(round(min(max(x1, x2), float(width)) * scale_x))
        top = int(round(max(min(y1, y2), 0.0) * scale_y))
        bottom = int(round(min(max(y1, y2), float(height)) * scale_y))
        box_channel[max(top, 0) : max(bottom, 0), max(left, 0) : max(right, 0)] = 1.0

    channels = [
        rgb[:, :, 0],
        rgb[:, :, 1],
        rgb[:, :, 2],
        point_map(prompts.positive_points),
        point_map(prompts.negative_points),
        box_channel,
    ]
    stacked = np.stack(channels, axis=0).astype(np.float32)

    if stacked.shape[0] != 3 + SEGMENTATION_PROMPT_CHANNELS:
        raise DatasetStorageError("The segmentation prompt tensor is malformed.")

    return np.expand_dims(stacked, axis=0)


class OnnxPromptSegmenter:
    """Prompt segmentation with a deployment provided ONNX model."""

    def __init__(self, model_path: str) -> None:
        import onnxruntime as ort

        self._session = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"]
        )
        self._input_name = self._session.get_inputs()[0].name

    def segment(
        self, image: np.ndarray, prompts: PromptSet, timeout: float
    ) -> list[tuple[float, float, float, float]]:
        tensor = encode_prompt_tensor(image, prompts)
        output = self._session.run(None, {self._input_name: tensor})[0]
        return mask_to_regions(np.asarray(output), image.shape[1], image.shape[0])


def mask_to_regions(
    mask: np.ndarray, width: int, height: int
) -> list[tuple[float, float, float, float]]:
    """Convert a segmentation mask into candidate bounding boxes.

    Args:
        mask: Mask logits or probabilities of any leading shape
        width: Source image width
        height: Source image height

    Returns:
        One bounding box per connected region of the mask.
    """
    squeezed = np.squeeze(np.asarray(mask, dtype=np.float32))

    if squeezed.ndim != 2:
        raise DatasetStorageError("The segmentation model returned an unusable mask.")

    binary = (squeezed > 0.5).astype(np.uint8)
    mask_height, mask_width = binary.shape
    contours, _hierarchy = cv2.findContours(
        binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    regions: list[tuple[float, float, float, float]] = []
    scale_x = width / max(mask_width, 1)
    scale_y = height / max(mask_height, 1)

    for contour in contours:
        x, y, contour_width, contour_height = cv2.boundingRect(contour)

        if contour_width <= 0 or contour_height <= 0:
            continue

        regions.append(
            (
                float(x) * scale_x,
                float(y) * scale_y,
                float(x + contour_width) * scale_x,
                float(y + contour_height) * scale_y,
            )
        )

    regions.sort()
    return regions


def generate_segmentation_candidates(
    image: np.ndarray,
    prompts: PromptSet,
    *,
    segmenter: PromptSegmenter | None = None,
    timeout: float = DEFAULT_SEGMENTATION_TIMEOUT,
) -> CandidateResult:
    """Suggest regions for point and box prompts.

    Args:
        image: BGR annotation image
        prompts: Points and box the administrator placed
        segmenter: Segmentation model, loaded from the controlled directory
            when omitted
        timeout: Maximum seconds to wait for the model

    Returns:
        The candidate result. A missing model, a failure or a timeout returns a
        status that tells the caller to keep annotating manually.
    """
    if prompts.is_empty():
        return CandidateResult(
            status=STATUS_FAILED,
            message="Place at least one point or a box prompt first.",
        )

    if segmenter is None:
        model_path = installed_segmentation_model()

        if model_path is None:
            return CandidateResult(
                status=STATUS_UNAVAILABLE,
                message=(
                    "No segmentation model is installed, so manual boxes are required."
                ),
            )

        try:
            segmenter = OnnxPromptSegmenter(model_path)
        except Exception as err:
            logger.warning("Unable to load the segmentation model: %s", err)
            return CandidateResult(
                status=STATUS_UNAVAILABLE,
                message=(
                    "The segmentation model could not be loaded, so manual boxes "
                    "are required."
                ),
            )

    outcome: dict[str, Any] = {}
    finished = threading.Event()

    def run() -> None:
        try:
            outcome["regions"] = segmenter.segment(image, prompts, timeout)
        except Exception as err:  # noqa: BLE001 - reported as a candidate status
            outcome["error"] = err
        finally:
            finished.set()

    worker = threading.Thread(target=run, name="prompt-segmentation", daemon=True)
    worker.start()

    if not finished.wait(timeout):
        return CandidateResult(
            status=STATUS_TIMEOUT,
            message=(
                f"Prompt segmentation timed out after {timeout:.2f}s, so manual "
                "boxes are required."
            ),
        )

    error = outcome.get("error")

    if error is not None:
        logger.warning("Prompt segmentation failed: %s", error)
        return CandidateResult(
            status=STATUS_FAILED,
            message=("Prompt segmentation failed, so manual boxes are required."),
        )

    height, width = image.shape[:2]
    candidates: list[Candidate] = []

    for region in outcome.get("regions", []):
        x1, y1, x2, y2 = region

        if x2 <= x1 or y2 <= y1:
            continue

        candidates.append(
            Candidate(
                label="",
                confidence=1.0,
                box=(
                    max(0.0, min(float(x1), float(width))),
                    max(0.0, min(float(y1), float(height))),
                    max(0.0, min(float(x2), float(width))),
                    max(0.0, min(float(y2), float(height))),
                ),
                source=METHOD_SEGMENTATION,
            )
        )

    return CandidateResult(status=STATUS_OK, candidates=tuple(candidates))


@dataclass(frozen=True)
class PromptRequest:
    """The parsed prompt payload of a segmentation request."""

    positive_points: tuple[tuple[float, float], ...] = field(default=())
    negative_points: tuple[tuple[float, float], ...] = field(default=())
    box: tuple[float, float, float, float] | None = None

    def to_prompt_set(self) -> PromptSet:
        return PromptSet(
            positive_points=self.positive_points,
            negative_points=self.negative_points,
            box=self.box,
        )
