"""Build face and license plate candidates from detector output."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

if TYPE_CHECKING:
    from myVision.config.camera import CameraConfig
    from myVision.detectors.detector_config import ModelConfig
    from myVision.models import Event

FACE_KIND = "face"
PLATE_KIND = "plate"

PERSON_LABEL = "person"
LICENSE_PLATE_LABEL = "license_plate"

PERSON_HOST_KIND = "person"
VEHICLE_HOST_KIND = "vehicle"

HOST_SOURCE_EVENT = "event"
HOST_SOURCE_ONDEMAND = "ondemand"

MAX_HOSTS_PER_KIND = 6
MIN_HOST_SIZE = 2

FACE_MAX_DETECTION_HEIGHT = 1080
PLATE_MAX_DETECTION_SIDE = 960

# candidate sampling limits for the pause frame endpoint
DEFAULT_TARGET_WINDOW = 0.5
MAX_TARGET_WINDOW = 2.0
DEFAULT_TARGET_FRAMES = 5
MAX_TARGET_FRAMES = 5
TARGET_CANDIDATE_TIMEOUT_MS = 15000

# selection padding is a fraction of the detected box on each side
FACE_SELECTION_PADDING = 0.20
PLATE_SELECTION_PADDING = 0.125

# Laplacian variance above this is treated as fully sharp when ranking
SHARPNESS_REFERENCE = 500.0

# Detected area above this is treated as fully sized when ranking
AREA_REFERENCE = {
    FACE_KIND: 40000.0,
    PLATE_KIND: 12000.0,
}

SCORE_WEIGHTS = {
    "sharpness": 0.35,
    "confidence": 0.30,
    "area": 0.20,
    "exposure": 0.15,
}


def runtime_vehicle_labels(attributes_map: Mapping[str, list[str]]) -> set[str]:
    """Return the object labels that runtime LPR treats as vehicle hosts."""
    return {
        label
        for label, attributes in attributes_map.items()
        if label != LICENSE_PLATE_LABEL and LICENSE_PLATE_LABEL in attributes
    }


def host_labels_for_kind(
    kind: str, attributes_map: Mapping[str, list[str]]
) -> tuple[str, ...]:
    """Return the labels that can act as a host for a candidate kind."""
    if kind == FACE_KIND:
        return (PERSON_LABEL,)

    if kind == PLATE_KIND:
        return tuple(sorted(runtime_vehicle_labels(attributes_map)))

    return ()


def host_detection_enabled(
    kind: str,
    camera_config: CameraConfig,
    model_config: ModelConfig,
    attributes_map: Mapping[str, list[str]],
) -> bool:
    """Return whether the camera actively detects hosts for a candidate kind."""
    if not camera_config.detect.enabled:
        return False

    labels = host_labels_for_kind(kind, attributes_map)

    if not labels:
        return False

    tracked = set(camera_config.objects.track)
    supported = set(model_config.merged_labelmap.values())

    return any(label in tracked and label in supported for label in labels)


@dataclass(frozen=True)
class TargetCandidate:
    """A detected face or plate region in source image coordinates."""

    kind: str
    box: tuple[int, int, int, int]
    confidence: float
    landmarks: tuple[tuple[float, float], ...] | None = None
    sharpness: float = 0.0
    exposure: float = 0.0
    score: float = 0.0

    @property
    def width(self) -> int:
        return max(self.box[2] - self.box[0], 0)

    @property
    def height(self) -> int:
        return max(self.box[3] - self.box[1], 0)

    @property
    def area(self) -> int:
        return self.width * self.height


@dataclass(frozen=True)
class TargetHost:
    """A person or vehicle region that can contain a target candidate."""

    label: str
    kind: str
    box: tuple[int, int, int, int]
    source: str = HOST_SOURCE_EVENT
    event_id: str | None = None
    approximate: bool = False
    confidence: float = 0.0
    top_score: float = 0.0
    start_time: float = 0.0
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


def resize_for_detection(
    image: np.ndarray,
    max_height: int | None = None,
    max_side: int | None = None,
) -> tuple[np.ndarray, float]:
    """Downscale an image to the detector limit.

    Returns the image to run detection on and the scale factor from source to
    detection coordinates. The factor is 1.0 when no downscale is needed.
    """
    height, width = image.shape[:2]
    scale = 1.0

    if max_height is not None and height > max_height:
        scale = max_height / height

    if max_side is not None and max(height, width) > max_side:
        scale = min(scale, max_side / max(height, width))

    if scale >= 1.0:
        return image, 1.0

    resized = cv2.resize(
        image,
        (max(1, int(width * scale)), max(1, int(height * scale))),
        interpolation=cv2.INTER_AREA,
    )
    return resized, scale


def map_box_to_source(
    box: tuple[int, int, int, int],
    scale: float,
    source_width: int,
    source_height: int,
) -> tuple[int, int, int, int]:
    """Map a detection coordinate box back to source pixels."""
    if scale <= 0:
        return (0, 0, 0, 0)

    x1, y1, x2, y2 = box
    return (
        max(int(round(x1 / scale)), 0),
        max(int(round(y1 / scale)), 0),
        min(int(round(x2 / scale)), source_width),
        min(int(round(y2 / scale)), source_height),
    )


def polygon_to_box(points: np.ndarray) -> tuple[int, int, int, int]:
    """Convert a four point polygon to an axis aligned box."""
    x_coords = points[:, 0]
    y_coords = points[:, 1]
    return (
        int(np.min(x_coords)),
        int(np.min(y_coords)),
        int(np.max(x_coords)),
        int(np.max(y_coords)),
    )


def crop_box(image: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    """Crop a box from an image, clamping it to the image bounds."""
    height, width = image.shape[:2]
    x1 = max(0, min(box[0], width))
    y1 = max(0, min(box[1], height))
    x2 = max(x1, min(box[2], width))
    y2 = max(y1, min(box[3], height))
    return image[y1:y2, x1:x2]


def selection_padding(kind: str) -> float:
    """Return the context padding used for a candidate kind."""
    return FACE_SELECTION_PADDING if kind == FACE_KIND else PLATE_SELECTION_PADDING


def expand_box(
    box: tuple[int, int, int, int],
    padding: float,
    source_width: int,
    source_height: int,
) -> tuple[int, int, int, int]:
    """Expand a box by a fraction of its size on every side, then clamp."""
    width = max(box[2] - box[0], 0)
    height = max(box[3] - box[1], 0)
    pad_x = int(round(width * padding))
    pad_y = int(round(height * padding))
    return (
        max(box[0] - pad_x, 0),
        max(box[1] - pad_y, 0),
        min(box[2] + pad_x, source_width),
        min(box[3] + pad_y, source_height),
    )


def normalized_box(
    box: tuple[int, int, int, int], source_width: int, source_height: int
) -> tuple[float, float, float, float]:
    """Normalize a pixel box to the 0 to 1 range of the source frame."""
    if source_width <= 0 or source_height <= 0:
        return (0.0, 0.0, 0.0, 0.0)

    return (
        round(box[0] / source_width, 4),
        round(box[1] / source_height, 4),
        round(box[2] / source_width, 4),
        round(box[3] / source_height, 4),
    )


def sharpness_score(image: np.ndarray) -> float:
    """Return the variance of the Laplacian, higher is sharper."""
    if image.size == 0:
        return 0.0

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def exposure_score(image: np.ndarray) -> float:
    """Return a 0 to 1 score that penalizes clipping and bad brightness."""
    if image.size == 0:
        return 0.0

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    mean = float(gray.mean())
    brightness = 1.0 - abs(mean - 127.5) / 127.5
    clipped_high = np.count_nonzero(gray >= 250) / gray.size
    clipped_low = np.count_nonzero(gray <= 5) / gray.size
    clipping_penalty = min(1.0, (clipped_high + clipped_low) * 4.0)
    return float(max(0.0, min(1.0, brightness * (1.0 - clipping_penalty))))


def normalized_area(kind: str, box: tuple[int, int, int, int]) -> float:
    """Return a 0 to 1 area score against the reference size for the kind."""
    width = max(box[2] - box[0], 0)
    height = max(box[3] - box[1], 0)
    reference = AREA_REFERENCE.get(kind, AREA_REFERENCE[FACE_KIND])
    return min(1.0, (width * height) / reference)


def candidate_score(
    kind: str,
    box: tuple[int, int, int, int],
    confidence: float,
    sharpness: float,
    exposure: float,
) -> float:
    """Combine sharpness, confidence, area, and exposure into a 0 to 1 score."""
    sharpness_part = min(1.0, max(0.0, sharpness) / SHARPNESS_REFERENCE)
    confidence_part = min(1.0, max(0.0, confidence))
    exposure_part = min(1.0, max(0.0, exposure))
    area_part = normalized_area(kind, box)

    score = (
        SCORE_WEIGHTS["sharpness"] * sharpness_part
        + SCORE_WEIGHTS["confidence"] * confidence_part
        + SCORE_WEIGHTS["area"] * area_part
        + SCORE_WEIGHTS["exposure"] * exposure_part
    )
    return round(min(1.0, max(0.0, score)), 4)


def build_candidate(
    kind: str,
    box: tuple[int, int, int, int],
    confidence: float,
    image: np.ndarray,
    landmarks: tuple[tuple[float, float], ...] | None = None,
) -> TargetCandidate:
    """Measure a detected region on the source image and score it."""
    crop = crop_box(image, box)
    sharpness = sharpness_score(crop)
    exposure = exposure_score(crop)
    score = candidate_score(kind, box, confidence, sharpness, exposure)

    return TargetCandidate(
        kind=kind,
        box=box,
        confidence=float(confidence),
        landmarks=landmarks,
        sharpness=sharpness,
        exposure=exposure,
        score=score,
    )


def build_face_candidates(
    image: np.ndarray,
    detections: list,
) -> list[TargetCandidate]:
    """Build scored face candidates from FaceDetector detections."""
    candidates = [
        build_candidate(
            FACE_KIND,
            detection.face,
            detection.confidence,
            image,
            detection.landmarks,
        )
        for detection in detections
    ]
    return sort_candidates(candidates)


def build_plate_candidates(
    image: np.ndarray,
    boxes: list[np.ndarray],
    scores: list[float],
) -> list[TargetCandidate]:
    """Build scored plate candidates from LPR detector polygons and scores."""
    candidates = [
        build_candidate(PLATE_KIND, polygon_to_box(box), score, image)
        for box, score in zip(boxes, scores)
    ]
    return sort_candidates(candidates)


def sort_candidates(candidates: list[TargetCandidate]) -> list[TargetCandidate]:
    """Sort by score, then position, for a stable order."""
    return sorted(candidates, key=lambda c: (-c.score, c.box[1], c.box[0]))


def update_candidate_score(
    candidate: TargetCandidate, confidence: float | None = None
) -> TargetCandidate:
    """Recompute a candidate's score after its confidence changes."""
    return replace(
        candidate,
        confidence=candidate.confidence if confidence is None else confidence,
        score=candidate_score(
            candidate.kind,
            candidate.box,
            candidate.confidence if confidence is None else confidence,
            candidate.sharpness,
            candidate.exposure,
        ),
    )


def host_kind_for_label(
    label: str, attributes_map: Mapping[str, list[str]]
) -> str | None:
    """Return the host kind for an object label, or None when it cannot host."""
    if label == PERSON_LABEL:
        return PERSON_HOST_KIND

    if label in runtime_vehicle_labels(attributes_map):
        return VEHICLE_HOST_KIND

    return None


def event_is_eligible_host(
    event: Event,
    kind: str,
    attributes_map: Mapping[str, list[str]],
) -> bool:
    """Return whether an event can act as a host for a candidate kind."""
    if getattr(event, "false_positive", False):
        return False

    label = getattr(event, "label", None)

    if not isinstance(label, str):
        return False

    return label in host_labels_for_kind(kind, attributes_map)


def _event_data(event: Event) -> Mapping[str, Any] | None:
    data = getattr(event, "data", None)
    return data if isinstance(data, Mapping) else None


def _parse_relative_box(
    data: Mapping[str, Any],
) -> tuple[float, float, float, float] | None:
    try:
        x, y, width, height = (float(value) for value in data.get("box", ()))
    except (TypeError, ValueError):
        return None

    if width <= 0 or height <= 0:
        return None

    return x, y, width, height


def _parse_path_points(path_data: Any) -> list[tuple[float, float, float]]:
    points: list[tuple[float, float, float]] = []

    try:
        for point in path_data or ():
            points.append((float(point[0][0]), float(point[0][1]), float(point[1])))
    except (IndexError, TypeError, ValueError):
        return []

    return points


def _interpolate_path(
    points: list[tuple[float, float, float]], sample_time: float
) -> tuple[float, float] | None:
    if not points:
        return None

    if any(later[2] < earlier[2] for earlier, later in zip(points, points[1:])):
        return None

    if sample_time < points[0][2] or sample_time > points[-1][2]:
        return None

    if len(points) == 1:
        return (points[0][0], points[0][1]) if sample_time == points[0][2] else None

    for (x1, y1, t1), (x2, y2, t2) in zip(points, points[1:]):
        if sample_time < t1 or sample_time > t2:
            continue

        if t2 == t1:
            return (x2, y2) if sample_time == t2 else None

        ratio = (sample_time - t1) / (t2 - t1)
        return (x1 + (x2 - x1) * ratio, y1 + (y2 - y1) * ratio)

    return None


def _clamp_host_box(
    box: tuple[float, float, float, float],
    source_width: int,
    source_height: int,
) -> tuple[int, int, int, int] | None:
    if source_width <= 0 or source_height <= 0:
        return None

    x1 = min(max(int(round(box[0])), 0), source_width)
    y1 = min(max(int(round(box[1])), 0), source_height)
    x2 = min(max(int(round(box[2])), 0), source_width)
    y2 = min(max(int(round(box[3])), 0), source_height)

    if x2 - x1 < MIN_HOST_SIZE or y2 - y1 < MIN_HOST_SIZE:
        return None

    return (x1, y1, x2, y2)


def build_event_host(
    event: Event,
    kind: str,
    sample_time: float,
    source_width: int,
    source_height: int,
    attributes_map: Mapping[str, list[str]],
) -> TargetHost | None:
    """Resolve an event box to source pixels at a sample time.

    Event boxes are relative to the detect stream. The bottom center follows
    path_data when the path covers the sample time; otherwise the event
    snapshot box is used and marked approximate. A path endpoint is also
    marked approximate because there is no segment to interpolate.
    """
    if not event_is_eligible_host(event, kind, attributes_map):
        return None

    data = _event_data(event)

    if data is None:
        return None

    relative_box = _parse_relative_box(data)

    if relative_box is None:
        return None

    relative_x, relative_y, relative_width, relative_height = relative_box
    points = _parse_path_points(data.get("path_data"))
    position = _interpolate_path(points, sample_time)
    approximate = position is None

    if position is None:
        pixel_box = (
            relative_x * source_width,
            relative_y * source_height,
            (relative_x + relative_width) * source_width,
            (relative_y + relative_height) * source_height,
        )
    else:
        if sample_time in (points[0][2], points[-1][2]):
            approximate = True

        center_x, bottom_y = position
        pixel_box = (
            (center_x - relative_width / 2) * source_width,
            (bottom_y - relative_height) * source_height,
            (center_x + relative_width / 2) * source_width,
            bottom_y * source_height,
        )

    box = _clamp_host_box(pixel_box, source_width, source_height)

    if box is None:
        return None

    label = str(event.label)
    host_kind = host_kind_for_label(label, attributes_map)

    if host_kind is None:
        return None

    event_id = getattr(event, "id", None)

    return TargetHost(
        label=label,
        kind=host_kind,
        box=box,
        source=HOST_SOURCE_EVENT,
        event_id=str(event_id) if event_id is not None else None,
        approximate=approximate,
        top_score=float(getattr(event, "top_score", 0.0) or 0.0),
        start_time=float(getattr(event, "start_time", 0.0) or 0.0),
    )


def _event_host_sort_key(host: TargetHost) -> tuple[float, int, float, str]:
    return (-host.top_score, -host.area, -host.start_time, host.event_id or "")


def _ondemand_host_sort_key(host: TargetHost) -> tuple[float, int, str, int]:
    return (-host.confidence, -host.area, host.label, host.detection_index)


def sort_hosts(hosts: Sequence[TargetHost]) -> list[TargetHost]:
    """Sort hosts deterministically for their source."""
    event_hosts = [host for host in hosts if host.source != HOST_SOURCE_ONDEMAND]
    ondemand_hosts = [host for host in hosts if host.source == HOST_SOURCE_ONDEMAND]

    return sorted(event_hosts, key=_event_host_sort_key) + sorted(
        ondemand_hosts, key=_ondemand_host_sort_key
    )


def select_hosts(
    hosts: Sequence[TargetHost],
    max_hosts: int = MAX_HOSTS_PER_KIND,
) -> tuple[list[TargetHost], bool]:
    """Sort hosts and cap them for one candidate kind.

    Returns the retained hosts and whether any hosts were dropped.
    """
    ordered = sort_hosts(hosts)
    limit = max(max_hosts, 0)

    if len(ordered) <= limit:
        return ordered, False

    return ordered[:limit], True


def source_area_to_detect(
    area: float,
    source_width: int,
    source_height: int,
    detect_width: int,
    detect_height: int,
) -> float:
    """Convert a source pixel area to detect stream pixels.

    The horizontal and vertical scales are applied separately because the
    source and detect streams can have different aspect ratios. When any
    dimension is invalid the area is returned unchanged so callers can still
    apply format and length checks and mark the area as approximate.
    """
    if area <= 0:
        return 0.0

    dimensions = (source_width, source_height, detect_width, detect_height)

    if any(dimension <= 0 for dimension in dimensions):
        return float(area)

    return float(area) * (detect_width / source_width) * (detect_height / source_height)
