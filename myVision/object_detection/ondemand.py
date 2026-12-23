"""On-demand object detection through the existing detector processes."""

import logging
import math
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import cv2
import numpy as np

from myVision.comms.object_detector_signaler import ObjectDetectorSubscriber
from myVision.detectors.detector_config import ModelConfig, PixelFormatEnum
from myVision.util.image import (
    SharedMemoryFrameManager,
    UntrackedSharedMemory,
    yuv_to_3_channel_yuv,
)
from myVision.util.object import is_object_filtered
from myVision.util.overlap import box_nms

from .util import ONDEMAND_CONNECTION_PREFIX, SHARED_OUTPUT_SHAPE

logger = logging.getLogger(__name__)

DEFAULT_ONDEMAND_TIMEOUT = 3.0
ONDEMAND_SCORE_THRESHOLD = 0.4
ONDEMAND_NMS_IOU = 0.5
MAX_ONDEMAND_TILES = 4
MIN_ONDEMAND_BOX_SIZE = 2


class OnDemandDetectionError(RuntimeError):
    """Raised when an on-demand detection request fails."""


class OnDemandDetectionTimeout(OnDemandDetectionError):
    """Raised when an on-demand detection request times out."""


class DetectionQueue(Protocol):
    def put(self, item: str) -> None:
        """Submit a connection id to the detector process."""


class DetectionSubscriber(Protocol):
    def check_for_update(self, timeout: float = 5) -> str | None:
        """Return the published topic or None when nothing arrived."""

    def stop(self) -> None:
        """Release the subscriber socket."""


SubscriberFactory = Callable[[str], DetectionSubscriber]


@dataclass(frozen=True)
class DetectionTile:
    """A source-frame region and its model-ready tensor."""

    region: tuple[int, int, int, int]
    tensor: np.ndarray


@dataclass(frozen=True)
class OnDemandDetection:
    """A host detection mapped back to source pixels."""

    label: str
    confidence: float
    box: tuple[int, int, int, int]
    detection_index: int = 0

    @property
    def width(self) -> int:
        return max(self.box[2] - self.box[0], 0)

    @property
    def height(self) -> int:
        return max(self.box[3] - self.box[1], 0)

    @property
    def area(self) -> int:
        return self.width * self.height


def new_connection_id() -> str:
    """Return a unique connection id for a transient detection request."""
    return f"{ONDEMAND_CONNECTION_PREFIX}{uuid.uuid4().hex}"


def _positions(length: int, side: int, count: int) -> list[int]:
    """Return evenly spaced tile offsets along one axis."""
    if count <= 1 or side >= length:
        return [0]

    step = (length - side) / (count - 1)
    positions: list[int] = []

    for index in range(count):
        position = int(round(index * step))

        if position not in positions:
            positions.append(position)

    return positions


def detection_tile_regions(
    width: int,
    height: int,
    model_width: int,
    model_height: int,
    max_tiles: int = MAX_ONDEMAND_TILES,
) -> list[tuple[int, int, int, int]]:
    """Return source regions for bounded overlapping detection tiles.

    Small frames use one full-frame tile. Larger frames use up to four
    overlapping tiles so small hosts have a chance to survive the model resize.
    """
    if width <= 0 or height <= 0 or model_width <= 0 or model_height <= 0:
        return []

    if max_tiles <= 1:
        return [(0, 0, width, height)]

    if max(width, height) <= max(model_width, model_height) * 1.5:
        return [(0, 0, width, height)]

    aspect_ratio = width / height

    if aspect_ratio >= 1.25:
        side = max(height, math.ceil(width / max_tiles))

        if side >= width:
            return [(0, 0, width, height)]

        return [(x, 0, x + side, height) for x in _positions(width, side, max_tiles)]

    if (height / width) >= 1.25:
        side = max(width, math.ceil(height / max_tiles))

        if side >= height:
            return [(0, 0, width, height)]

        return [(0, y, width, y + side) for y in _positions(height, side, max_tiles)]

    side = min(max(width, height), math.ceil(max(width, height) * 0.55))
    x_positions = _positions(width, min(side, width), 2)
    y_positions = _positions(height, min(side, height), 2)

    return [
        (x, y, min(x + side, width), min(y + side, height))
        for y in y_positions
        for x in x_positions
    ]


def _convert_pixel_format(
    image: np.ndarray, pixel_format: PixelFormatEnum
) -> np.ndarray:
    """Convert a BGR tile to the detector model input color format."""
    if pixel_format == PixelFormatEnum.rgb:
        return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

    if pixel_format == PixelFormatEnum.yuv:
        if image.shape[0] % 2 == 0 and image.shape[1] % 2 == 0:
            return np.asarray(
                yuv_to_3_channel_yuv(cv2.cvtColor(image, cv2.COLOR_BGR2YUV_I420))
            )

        return cv2.cvtColor(image, cv2.COLOR_BGR2YUV)

    return image


def prepare_detection_tiles(
    frame: np.ndarray,
    model_config: ModelConfig,
    max_tiles: int = MAX_ONDEMAND_TILES,
) -> list[DetectionTile]:
    """Resize and convert a BGR source frame into model-ready tiles."""
    if frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError(f"Expected a BGR image shaped (h, w, 3), got {frame.shape}")

    height, width = frame.shape[:2]
    regions = detection_tile_regions(
        width,
        height,
        model_config.width,
        model_config.height,
        max_tiles,
    )
    tiles: list[DetectionTile] = []

    for x1, y1, x2, y2 in regions:
        crop = frame[y1:y2, x1:x2]
        resized = cv2.resize(
            crop,
            (model_config.width, model_config.height),
            interpolation=cv2.INTER_LINEAR,
        )
        converted = _convert_pixel_format(resized, model_config.input_pixel_format)
        tiles.append(DetectionTile((x1, y1, x2, y2), np.expand_dims(converted, axis=0)))

    return tiles


def map_tile_output(
    output: np.ndarray,
    model_config: ModelConfig,
    region: tuple[int, int, int, int],
    source_width: int,
    source_height: int,
    threshold: float = ONDEMAND_SCORE_THRESHOLD,
) -> list[tuple[str, float, tuple[int, int, int, int]]]:
    """Map normalized detector rows from one tile back to source pixels."""
    if source_width <= 0 or source_height <= 0:
        return []

    labelmap = model_config.merged_labelmap
    region_x1, region_y1, region_x2, region_y2 = region
    region_width = region_x2 - region_x1
    region_height = region_y2 - region_y1
    detections: list[tuple[str, float, tuple[int, int, int, int]]] = []

    for row in output:
        score = float(row[1])

        if score < threshold:
            break

        label = labelmap.get(int(row[0]))

        if label is None:
            continue

        left = int(round(region_x1 + float(row[3]) * region_width))
        top = int(round(region_y1 + float(row[2]) * region_height))
        right = int(round(region_x1 + float(row[5]) * region_width))
        bottom = int(round(region_y1 + float(row[4]) * region_height))
        left = max(0, min(left, source_width))
        top = max(0, min(top, source_height))
        right = max(0, min(right, source_width))
        bottom = max(0, min(bottom, source_height))

        if right - left < MIN_ONDEMAND_BOX_SIZE or bottom - top < MIN_ONDEMAND_BOX_SIZE:
            continue

        detections.append((label, score, (left, top, right, bottom)))

    return detections


def collect_host_detections(
    tile_outputs: Sequence[tuple[tuple[int, int, int, int], np.ndarray]],
    model_config: ModelConfig,
    source_width: int,
    source_height: int,
    detect_width: int,
    detect_height: int,
    labels: Sequence[str],
    object_filters: Mapping[str, Any],
    iou_threshold: float = ONDEMAND_NMS_IOU,
) -> list[OnDemandDetection]:
    """Map, filter, and deduplicate host detections from tile outputs."""
    allowed = set(labels)

    if (
        not allowed
        or source_width <= 0
        or source_height <= 0
        or detect_width <= 0
        or detect_height <= 0
    ):
        return []

    x_scale = detect_width / source_width
    y_scale = detect_height / source_height
    candidates: list[OnDemandDetection] = []

    for region, output in tile_outputs:
        for label, score, box in map_tile_output(
            output,
            model_config,
            region,
            source_width,
            source_height,
        ):
            if label not in allowed:
                continue

            detect_box = (
                max(0, min(int(round(box[0] * x_scale)), detect_width)),
                max(0, min(int(round(box[1] * y_scale)), detect_height)),
                max(0, min(int(round(box[2] * x_scale)), detect_width)),
                max(0, min(int(round(box[3] * y_scale)), detect_height)),
            )
            detect_width_px = max(detect_box[2] - detect_box[0], 0)
            detect_height_px = max(detect_box[3] - detect_box[1], 0)
            area = detect_width_px * detect_height_px
            ratio = detect_width_px / max(1, detect_height_px)

            if is_object_filtered(
                (label, score, detect_box, area, ratio, detect_box),
                allowed,
                object_filters,
            ):
                continue

            candidates.append(OnDemandDetection(label, score, box))

    kept: list[OnDemandDetection] = []

    for label in sorted({candidate.label for candidate in candidates}):
        label_candidates = [
            candidate for candidate in candidates if candidate.label == label
        ]
        boxes = np.array(
            [candidate.box for candidate in label_candidates], dtype=np.float64
        )
        scores = np.array(
            [candidate.confidence for candidate in label_candidates],
            dtype=np.float64,
        )
        kept.extend(
            label_candidates[index]
            for index in box_nms(boxes, scores, iou_threshold=iou_threshold)
        )

    kept.sort(
        key=lambda candidate: (-candidate.confidence, candidate.label, candidate.box)
    )

    return [
        OnDemandDetection(
            label=candidate.label,
            confidence=candidate.confidence,
            box=candidate.box,
            detection_index=index,
        )
        for index, candidate in enumerate(kept)
    ]


def detect_hosts_on_demand(
    detection_queue: DetectionQueue,
    model_config: ModelConfig,
    frame: np.ndarray,
    labels: Sequence[str],
    object_filters: Mapping[str, Any],
    detect_width: int,
    detect_height: int,
    timeout: float = DEFAULT_ONDEMAND_TIMEOUT,
    max_tiles: int = MAX_ONDEMAND_TILES,
    subscriber_factory: SubscriberFactory = ObjectDetectorSubscriber,
) -> list[OnDemandDetection]:
    """Detect host objects in a BGR frame using the existing detector process.

    The timeout covers all tiles in the request. The caller is responsible for
    checking that the model is running before calling this function.
    """
    if timeout <= 0:
        raise ValueError("timeout must be greater than zero")

    unique_labels = tuple(dict.fromkeys(labels))

    if not unique_labels:
        return []

    tiles = prepare_detection_tiles(frame, model_config, max_tiles)

    if not tiles:
        return []

    deadline = time.monotonic() + timeout
    tile_outputs: list[tuple[tuple[int, int, int, int], np.ndarray]] = []

    for tile in tiles:
        remaining = deadline - time.monotonic()

        if remaining <= 0:
            raise OnDemandDetectionTimeout(
                f"On-demand host detection timed out after {timeout:.2f}s"
            )

        output = detect_on_demand(
            detection_queue,
            model_config,
            tile.tensor,
            timeout=remaining,
            subscriber_factory=subscriber_factory,
        )
        tile_outputs.append((tile.region, output))

    height, width = frame.shape[:2]

    return collect_host_detections(
        tile_outputs,
        model_config,
        width,
        height,
        detect_width,
        detect_height,
        unique_labels,
        object_filters,
    )


def _prepare_tensor(tensor_input: np.ndarray, model_config: ModelConfig) -> np.ndarray:
    """Validate and normalize the model input tensor shape."""
    tensor = np.asarray(tensor_input, dtype=np.uint8)
    expected_shape = (1, model_config.height, model_config.width, 3)

    if tensor.shape == (model_config.height, model_config.width, 3):
        tensor = tensor.reshape(expected_shape)
    elif tensor.shape != expected_shape:
        raise ValueError(f"Expected tensor shape {expected_shape}, got {tensor.shape}")

    return tensor


def _release_shared_memory(shm: UntrackedSharedMemory | None) -> None:
    """Close and unlink a transient shared memory segment."""
    if shm is None:
        return

    try:
        shm.close()
    finally:
        try:
            shm.unlink()
        except FileNotFoundError:
            pass


def detect_on_demand(
    detection_queue: DetectionQueue,
    model_config: ModelConfig,
    tensor_input: np.ndarray,
    timeout: float = DEFAULT_ONDEMAND_TIMEOUT,
    subscriber_factory: SubscriberFactory = ObjectDetectorSubscriber,
) -> np.ndarray:
    """Run one detection request through an existing detector process.

    The caller is responsible for checking that the model is running. This
    function only submits the request, waits for the result, and releases its
    transient shared memory segments.

    Args:
        detection_queue: Queue shared with the detector process for this model
        model_config: Model that will process the request
        tensor_input: Model-ready input tensor, shaped ``(1, h, w, 3)`` or ``(h, w, 3)``
        timeout: Maximum seconds to wait for the detector result
        subscriber_factory: Subscriber factory, overridable for tests

    Returns:
        A copy of the ``(20, 6)`` detector output array

    Raises:
        ValueError: The input tensor does not match the model dimensions
        OnDemandDetectionTimeout: No result arrived within the timeout
        OnDemandDetectionError: The request failed before a result arrived
    """
    if timeout <= 0:
        raise ValueError("timeout must be greater than zero")

    tensor = _prepare_tensor(tensor_input, model_config)
    connection_id = new_connection_id()
    input_shm: UntrackedSharedMemory | None = None
    output_shm: UntrackedSharedMemory | None = None
    subscriber: DetectionSubscriber | None = None

    try:
        input_size = model_config.height * model_config.width * 3
        output_size = SHARED_OUTPUT_SHAPE[0] * SHARED_OUTPUT_SHAPE[1] * 4
        input_shm = UntrackedSharedMemory(
            name=connection_id, create=True, size=input_size
        )
        output_shm = UntrackedSharedMemory(
            name=f"out-{connection_id}", create=True, size=output_size
        )
        np.ndarray(
            (1, model_config.height, model_config.width, 3),
            dtype=np.uint8,
            buffer=input_shm.buf,
        )[:] = tensor

        subscriber = subscriber_factory(connection_id)
        detection_queue.put(connection_id)

        deadline = time.monotonic() + timeout

        while True:
            remaining = deadline - time.monotonic()

            if remaining <= 0:
                raise OnDemandDetectionTimeout(
                    f"On-demand detection timed out after {timeout:.2f}s"
                )

            if subscriber.check_for_update(timeout=remaining) is not None:
                break

        return np.array(
            np.ndarray(SHARED_OUTPUT_SHAPE, dtype=np.float32, buffer=output_shm.buf),
            copy=True,
        )
    except OnDemandDetectionTimeout:
        raise
    except Exception as err:
        raise OnDemandDetectionError(
            f"On-demand detection request {connection_id} failed: {err}"
        ) from err
    finally:
        if subscriber is not None:
            try:
                subscriber.stop()
            except Exception:
                logger.exception(
                    "Failed to stop on-demand detection subscriber %s",
                    connection_id,
                )

        _release_shared_memory(input_shm)
        _release_shared_memory(output_shm)


def cleanup_ondemand_detection(
    frame_manager: SharedMemoryFrameManager,
    outputs: dict[str, Any],
    connection_id: str,
) -> None:
    """Release detector-side mappings for a transient detection request.

    Camera connection ids are left alone because their shared memory lasts for
    the lifetime of the detector process.
    """
    if not connection_id.startswith(ONDEMAND_CONNECTION_PREFIX):
        return

    frame_manager.close(connection_id)
    output = outputs.pop(connection_id, None)

    if output is None:
        return

    shm: UntrackedSharedMemory = output["shm"]
    try:
        shm.close()
    finally:
        try:
            shm.unlink()
        except FileNotFoundError:
            pass
