"""Utilities for creating and manipulating image frames."""

import datetime
import logging
import os
import subprocess as sp
import threading
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from multiprocessing import resource_tracker as _mprt
from multiprocessing import shared_memory as _mpshm
from string import printable
from typing import Any, AnyStr

import cv2
import numpy as np
from unidecode import unidecode

logger = logging.getLogger(__name__)


def transliterate_to_latin(text: str) -> str:
    """
    Transliterate a given text to Latin.

    This function uses the unidecode library to transliterate the input text to Latin.
    It is useful for converting texts with diacritics or non-Latin characters to a
    Latin equivalent.

    Args:
        text (str): The text to be transliterated.

    Returns:
        str: The transliterated text.

    Example:
        >>> transliterate_to_latin('frégate')
        'fregate'
    """
    return unidecode(text)


def on_edge(box, frame_shape):
    if (
        box[0] == 0
        or box[1] == 0
        or box[2] == frame_shape[1] - 1
        or box[3] == frame_shape[0] - 1
    ):
        return True


def normalize_box(
    box: tuple[int, int, int, int] | list[int] | list[float] | None,
    width: int,
    height: int,
) -> tuple[int, int, int, int] | None:
    """Clamp a pixel box to the frame and fix inverted coordinates."""
    if box is None or len(box) != 4 or width <= 0 or height <= 0:
        return None

    x1, y1, x2, y2 = (int(value) for value in box)

    if x2 < x1:
        x1, x2 = x2, x1
    if y2 < y1:
        y1, y2 = y2, y1

    x1 = max(0, min(width, x1))
    x2 = max(0, min(width, x2))
    y1 = max(0, min(height, y1))
    y2 = max(0, min(height, y2))

    if x2 - x1 < 1 or y2 - y1 < 1:
        return None

    return (x1, y1, x2, y2)


def has_better_attr(current_thumb, new_obj, attr_label) -> bool:
    max_new_attr = max(
        [0]
        + [area(a["box"]) for a in new_obj["attributes"] if a["label"] == attr_label]
    )
    max_current_attr = max(
        [0]
        + [
            area(a["box"])
            for a in current_thumb["attributes"]
            if a["label"] == attr_label
        ]
    )

    # if the thumb has a higher scoring attr
    return max_new_attr > max_current_attr


def _extract_plate_observation(metadata: Any) -> dict[str, Any] | None:
    """Return a plate observation attached to object or thumbnail metadata."""
    if not metadata:
        return None

    observation = metadata.get("plate_observation")

    if observation:
        return observation

    evidence = metadata.get("plate_evidence")

    if evidence and (evidence.get("recognized_license_plate") or evidence.get("plate")):
        return evidence

    plate = metadata.get("recognized_license_plate")

    if not plate:
        return None

    score = metadata.get("recognized_license_plate_score")

    if isinstance(plate, (list, tuple)):
        if len(plate) > 1:
            score = plate[1]
        plate = plate[0] if plate else None

    if not plate:
        return None

    return {
        "recognized_license_plate": plate,
        "recognized_license_plate_score": score,
    }


def _get_plate_text(observation: dict[str, Any] | None) -> str | None:
    if not observation:
        return None

    plate = observation.get("recognized_license_plate") or observation.get("plate")

    if isinstance(plate, (list, tuple)):
        plate = plate[0] if plate else None

    return plate or None


def _get_plate_edge(
    observation: dict[str, Any] | None, frame_shape: tuple[int, int]
) -> bool:
    if not observation:
        return False

    if observation.get("edge_clipped"):
        return True

    plate_box = normalize_box(
        observation.get("plate_box"), frame_shape[1], frame_shape[0]
    )

    return plate_box is not None and bool(on_edge(plate_box, frame_shape))


def _is_vehicle_thumbnail_usable(
    thumbnail: dict[str, Any],
    frame_shape: tuple[int, int],
    min_snapshot_area: int,
) -> bool:
    """Whether the vehicle box is complete and large enough to keep."""
    if thumbnail.get("cropped"):
        return False

    box = normalize_box(thumbnail.get("box"), frame_shape[1], frame_shape[0])

    if box is None or on_edge(box, frame_shape):
        return False

    area = thumbnail.get("area") or 0
    return min_snapshot_area <= 0 or area >= min_snapshot_area


def is_better_thumbnail(
    label_attributes: list[str],
    current_thumb: dict[str, Any],
    new_obj: dict[str, Any],
    frame_shape: tuple[int, int],
    current_plate: dict[str, Any] | None = None,
    new_plate: dict[str, Any] | None = None,
    min_snapshot_area: int = 0,
) -> bool:
    frame_height = frame_shape[0]
    frame_width = frame_shape[1]
    normalized_new_box = normalize_box(new_obj.get("box"), frame_width, frame_height)
    normalized_current_box = normalize_box(
        current_thumb.get("box"), frame_width, frame_height
    )

    if normalized_new_box is not None:
        new_obj = {**new_obj, "box": normalized_new_box}

    if normalized_current_box is not None:
        current_thumb = {**current_thumb, "box": normalized_current_box}

    current_observation = (
        current_plate
        if current_plate is not None
        else _extract_plate_observation(current_thumb)
    )
    new_observation = (
        new_plate if new_plate is not None else _extract_plate_observation(new_obj)
    )
    current_has_plate = bool(_get_plate_text(current_observation))
    new_has_plate = bool(_get_plate_text(new_observation))

    current_area = current_thumb.get("area") or 0
    new_area = new_obj.get("area") or 0

    # A frame with a visible plate is preferred over a frame without one.
    if not current_has_plate and new_has_plate:
        new_on_edge = (
            normalized_new_box is not None and on_edge(normalized_new_box, frame_shape)
        ) or _get_plate_edge(new_observation, frame_shape)
        current_on_edge = (
            normalized_current_box is not None
            and on_edge(normalized_current_box, frame_shape)
        ) or _get_plate_edge(current_observation, frame_shape)

        if new_on_edge and not current_on_edge:
            return False

        if (
            _is_vehicle_thumbnail_usable(current_thumb, frame_shape, min_snapshot_area)
            and new_area < current_area * 0.5
        ):
            return False

        return True

    # Do not replace a frame with a visible plate just because the object
    # moved closer, unless the current vehicle image is unusable.
    if current_has_plate and not new_has_plate:
        if (
            not _is_vehicle_thumbnail_usable(
                current_thumb, frame_shape, min_snapshot_area
            )
            and new_area > current_area * 1.5
        ):
            return True

        return False

    # Both frames have a plate, or neither does; keep the existing rules.
    for attr_label in label_attributes:
        if has_better_attr(current_thumb, new_obj, attr_label):
            return True

        # if the current thumb has the attr, dont update unless it gets better
        if any([a["label"] == attr_label for a in current_thumb["attributes"]]):
            return False

    # if the new_thumb is on an edge, and the current thumb is not
    if (
        normalized_new_box is not None
        and normalized_current_box is not None
        and on_edge(normalized_new_box, frame_shape)
        and not on_edge(normalized_current_box, frame_shape)
    ):
        return False

    # if the score is better by more than 5%
    if new_obj["score"] > current_thumb["score"] + 0.05:
        return True

    # if the area is 10% larger
    if new_obj["area"] > current_thumb["area"] * 1.1:
        return True

    return False


def draw_timestamp(
    frame,
    timestamp,
    timestamp_format,
    font_effect=None,
    font_thickness=2,
    font_color=(255, 255, 255),
    position="tl",
):
    time_to_show = datetime.datetime.fromtimestamp(timestamp).strftime(timestamp_format)

    # calculate a dynamic font size
    size = cv2.getTextSize(
        time_to_show,
        cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=1.0,
        thickness=font_thickness,
    )

    text_width = size[0][0]
    desired_size = max(150, 0.33 * frame.shape[1])
    font_scale = desired_size / text_width

    # calculate the actual size with the dynamic scale
    size = cv2.getTextSize(
        time_to_show,
        cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=font_scale,
        thickness=font_thickness,
    )

    image_width = frame.shape[1]
    image_height = frame.shape[0]
    text_width = size[0][0]
    text_height = size[0][1]
    line_height = text_height + size[1]

    if position == "tl":
        text_offset_x = 0
        text_offset_y = 0 if 0 < line_height else 0 - (line_height + 8)
    elif position == "tr":
        text_offset_x = image_width - text_width
        text_offset_y = 0 if 0 < line_height else 0 - (line_height + 8)
    elif position == "bl":
        text_offset_x = 0
        text_offset_y = image_height - (line_height + 8)
    elif position == "br":
        text_offset_x = image_width - text_width
        text_offset_y = image_height - (line_height + 8)

    if font_effect == "solid":
        # make the coords of the box with a small padding of two pixels
        timestamp_box_coords = np.array(
            [
                [text_offset_x, text_offset_y],
                [text_offset_x + text_width, text_offset_y],
                [text_offset_x + text_width, text_offset_y + line_height + 8],
                [text_offset_x, text_offset_y + line_height + 8],
            ]
        )

        cv2.fillPoly(
            frame,
            [timestamp_box_coords],
            # inverse color of text for background for max. contrast
            (255 - font_color[0], 255 - font_color[1], 255 - font_color[2]),
        )
    elif font_effect == "shadow":
        cv2.putText(
            frame,
            time_to_show,
            (text_offset_x + 3, text_offset_y + line_height),
            cv2.FONT_HERSHEY_SIMPLEX,
            fontScale=font_scale,
            color=(255 - font_color[0], 255 - font_color[1], 255 - font_color[2]),
            thickness=font_thickness,
        )

    cv2.putText(
        frame,
        time_to_show,
        (text_offset_x, text_offset_y + line_height - 3),
        cv2.FONT_HERSHEY_SIMPLEX,
        fontScale=font_scale,
        color=font_color,
        thickness=font_thickness,
    )


@dataclass
class LabelLayout:
    """Per-frame collection of debug label rectangles and layout limits.

    Attributes:
        margin: Minimum distance in pixels between label backgrounds and frame
            edges.
        max_label_width: Default maximum text width in pixels before labels wrap.
        placed_boxes: Background rectangles already reserved on this frame, stored
            as (x_min, y_min, x_max, y_max) tuples.
    """

    margin: int = 4
    max_label_width: int | None = 200
    placed_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)

    def add_box(self, box: tuple[int, int, int, int]) -> None:
        """Reserve a label background rectangle for later labels."""
        self.placed_boxes.append(box)


_LABEL_GAP = 8
_LABEL_SIDE_GAP = 4
_LABEL_BREAK_CHARS = frozenset(" :;,.-_/|")


def _wrap_label_text(
    display_text: str,
    max_width: int,
    font: int,
    font_scale: float,
    text_thickness: int,
) -> list[str]:
    """Split label text into lines whose measured width fits max_width."""
    width_cache: dict[str, int] = {}

    def text_width(text: str) -> int:
        if text not in width_cache:
            width_cache[text] = cv2.getTextSize(
                text, font, fontScale=font_scale, thickness=text_thickness
            )[0][0]
        return width_cache[text]

    if text_width(display_text) <= max_width:
        return [display_text]

    chunks: list[str] = []
    current = ""
    for character in display_text:
        current += character
        if character in _LABEL_BREAK_CHARS:
            chunks.append(current)
            current = ""
    if current:
        chunks.append(current)

    lines: list[str] = []
    line = ""
    for chunk in chunks:
        if line and text_width(line + chunk) > max_width:
            lines.append(line)
            line = ""

        if text_width(chunk) <= max_width:
            line += chunk
            continue

        # Split a single overlong run character by character so every line
        # respects the configured width without dropping any characters.
        for character in chunk:
            candidate = line + character
            if line and text_width(candidate) > max_width:
                lines.append(line)
                candidate = character
            line = candidate

    if line or not lines:
        lines.append(line)

    return lines


def _intersection_area(
    box_a: tuple[int, int, int, int], box_b: tuple[int, int, int, int]
) -> int:
    """Return the overlapping area of two (x_min, y_min, x_max, y_max) boxes."""
    overlap_width = min(box_a[2], box_b[2]) - max(box_a[0], box_b[0])
    overlap_height = min(box_a[3], box_b[3]) - max(box_a[1], box_b[1])
    if overlap_width <= 0 or overlap_height <= 0:
        return 0
    return overlap_width * overlap_height


def _clamp_label_rect(
    x: int,
    y: int,
    width: int,
    height: int,
    frame_width: int,
    frame_height: int,
    margin: int,
) -> tuple[int, int, int, int]:
    """Translate a label rectangle so it stays inside the frame bounds."""
    margin = max(0, margin)

    def clamp_axis(value: int, size: int, limit: int) -> int:
        min_position = margin
        max_position = limit - margin - size
        if max_position < min_position:
            min_position = 0
            max_position = max(0, limit - size)
        return max(min_position, min(max_position, value))

    clamped_x = clamp_axis(x, width, frame_width)
    clamped_y = clamp_axis(y, height, frame_height)
    return (clamped_x, clamped_y, clamped_x + width, clamped_y + height)


def _candidate_label_positions(
    position: str,
    x_min: int,
    y_min: int,
    x_max: int,
    y_max: int,
    label_width: int,
    label_height: int,
) -> list[tuple[int, int]]:
    """Return deterministic candidate top-left points for a debug label."""
    if position not in {"ul", "ur", "bl", "br"}:
        position = "ul"

    preferred_vertical = position[0]
    preferred_horizontal = position[1]
    other_vertical = "b" if preferred_vertical == "u" else "u"
    other_horizontal = "r" if preferred_horizontal == "l" else "l"

    def vertical_y(vertical: str, height: int) -> int:
        if vertical == "u":
            return y_min - height - _LABEL_GAP
        return y_max

    def horizontal_x(horizontal: str) -> int:
        if horizontal == "l":
            return x_min
        return x_max - label_width

    candidates: list[tuple[int, int]] = [
        (
            horizontal_x(preferred_horizontal),
            vertical_y(preferred_vertical, label_height),
        ),
        (
            horizontal_x(preferred_horizontal),
            vertical_y(other_vertical, label_height),
        ),
        (
            horizontal_x(other_horizontal),
            vertical_y(preferred_vertical, label_height),
        ),
        (
            horizontal_x(other_horizontal),
            vertical_y(other_vertical, label_height),
        ),
    ]

    # Add side placements and centered placements as horizontally shifted
    # alternatives when labels above and below the box are occupied.
    for vertical in (preferred_vertical, other_vertical):
        side_y = y_min if vertical == "u" else max(y_min, y_max - label_height)
        candidates.append((x_min - label_width - _LABEL_SIDE_GAP, side_y))
        candidates.append((x_max + _LABEL_SIDE_GAP, side_y))

    center_x = (x_min + x_max - label_width) // 2
    for vertical in (preferred_vertical, other_vertical):
        candidates.append((center_x, vertical_y(vertical, label_height)))

    return candidates


def _draw_label_with_layout(
    frame,
    x_min: int,
    y_min: int,
    x_max: int,
    y_max: int,
    display_text: str,
    color: tuple[int, int, int],
    position: str,
    label_layout: LabelLayout,
    max_label_width: int | None,
    font: int,
    font_scale: float,
    text_line_type: int,
    text_thickness: int,
) -> None:
    """Draw a wrapped label that avoids previously placed labels."""
    frame_height, frame_width = frame.shape[:2]
    margin = max(0, label_layout.margin)
    requested_width = (
        max_label_width if max_label_width is not None else label_layout.max_label_width
    )
    if requested_width is None:
        requested_width = frame_width - 2 * margin
    frame_text_width = max(1, frame_width - 2 * margin)
    effective_width = max(1, min(int(requested_width), frame_text_width))

    lines = _wrap_label_text(
        display_text, effective_width, font, font_scale, text_thickness
    )
    line_metrics: list[tuple[str, int, int]] = []
    for line in lines:
        size = cv2.getTextSize(
            line, font, fontScale=font_scale, thickness=text_thickness
        )
        line_metrics.append((line, size[0][0], size[0][1] + size[1]))

    background_width = max(metric[1] for metric in line_metrics) + 2
    background_height = sum(metric[2] for metric in line_metrics)

    # If the background padding pushes the label past the frame width, wrap
    # once more with the reduced available text width.
    if background_width > frame_width and effective_width > 1:
        effective_width = max(1, min(effective_width - 1, frame_width - 2))
        lines = _wrap_label_text(
            display_text, effective_width, font, font_scale, text_thickness
        )
        line_metrics = []
        for line in lines:
            size = cv2.getTextSize(
                line, font, fontScale=font_scale, thickness=text_thickness
            )
            line_metrics.append((line, size[0][0], size[0][1] + size[1]))
        background_width = max(metric[1] for metric in line_metrics) + 2
        background_height = sum(metric[2] for metric in line_metrics)

    target_box = (x_min, y_min, x_max, y_max)
    best_rect: tuple[int, int, int, int] | None = None
    best_score: tuple[int, int] | None = None

    for candidate_x, candidate_y in _candidate_label_positions(
        position,
        x_min,
        y_min,
        x_max,
        y_max,
        background_width,
        background_height,
    ):
        rect = _clamp_label_rect(
            candidate_x,
            candidate_y,
            background_width,
            background_height,
            frame_width,
            frame_height,
            margin,
        )
        label_overlap = sum(
            _intersection_area(rect, placed) for placed in label_layout.placed_boxes
        )
        box_overlap = _intersection_area(rect, target_box)
        score = (label_overlap, box_overlap)
        if best_score is None or score < best_score:
            best_score = score
            best_rect = rect

    if best_rect is None:
        best_rect = _clamp_label_rect(
            0,
            0,
            background_width,
            background_height,
            frame_width,
            frame_height,
            margin,
        )

    label_layout.add_box(best_rect)
    left, top, right, bottom = best_rect
    cv2.rectangle(frame, (left, top), (right, bottom), color, cv2.FILLED)

    line_top = top
    for line, _width, line_height in line_metrics:
        cv2.putText(
            frame,
            line,
            (left, line_top + line_height - 3),
            font,
            fontScale=font_scale,
            color=(0, 0, 0),
            thickness=text_thickness,
            lineType=text_line_type,
        )
        line_top += line_height


def draw_box_with_label(
    frame,
    x_min,
    y_min,
    x_max,
    y_max,
    label,
    info,
    thickness=2,
    color=None,
    position="ul",
    line_type=cv2.LINE_8,
    text_line_type=cv2.LINE_8,
    text_thickness=2,
    label_layout: LabelLayout | None = None,
    max_label_width: int | None = None,
):
    if color is None:
        color = (0, 0, 255)
    try:
        display_text = transliterate_to_latin("{}: {}".format(label, info))
    except Exception:
        display_text = "{}: {}".format(label, info)
    cv2.rectangle(
        frame, (x_min, y_min), (x_max, y_max), color, thickness, lineType=line_type
    )
    font_scale = 0.5
    font = cv2.FONT_HERSHEY_SIMPLEX
    if label_layout is not None:
        _draw_label_with_layout(
            frame,
            x_min,
            y_min,
            x_max,
            y_max,
            display_text,
            color,
            position,
            label_layout,
            max_label_width,
            font,
            font_scale,
            text_line_type,
            text_thickness,
        )
        return
    # get the width and height of the text box
    size = cv2.getTextSize(
        display_text, font, fontScale=font_scale, thickness=text_thickness
    )
    text_width = size[0][0]
    text_height = size[0][1]
    line_height = text_height + size[1]
    # get frame height
    frame_height = frame.shape[0]
    # set the text start position
    if position == "ul":
        text_offset_x = x_min
        text_offset_y = max(0, y_min - (line_height + 8))
    elif position == "ur":
        text_offset_x = max(0, x_max - (text_width + 8))
        text_offset_y = max(0, y_min - (line_height + 8))
    elif position == "bl":
        text_offset_x = x_min
        text_offset_y = min(frame_height - line_height, y_max)
    elif position == "br":
        text_offset_x = max(0, x_max - (text_width + 8))
        text_offset_y = min(frame_height - line_height, y_max)
    # Adjust position if it overlaps with the box or goes out of frame
    if position in {"ul", "ur"}:
        if text_offset_y < y_min + thickness:  # Label overlaps with the box
            if y_min - (line_height + 8) < 0 and y_max + line_height <= frame_height:
                # Not enough space above, and there is space below
                text_offset_y = y_max
            elif y_min - (line_height + 8) >= 0:
                # Enough space above, keep the label at the top
                text_offset_y = max(0, y_min - (line_height + 8))
    elif position in {"bl", "br"}:
        if text_offset_y + line_height > frame_height:
            # If there's not enough space below, try above the box
            text_offset_y = max(0, y_min - (line_height + 8))

    # make the coords of the box with a small padding of two pixels
    textbox_coords = (
        (text_offset_x, text_offset_y),
        (text_offset_x + text_width + 2, text_offset_y + line_height),
    )
    cv2.rectangle(frame, textbox_coords[0], textbox_coords[1], color, cv2.FILLED)
    cv2.putText(
        frame,
        display_text,
        (text_offset_x, text_offset_y + line_height - 3),
        font,
        fontScale=font_scale,
        color=(0, 0, 0),
        thickness=text_thickness,
        lineType=text_line_type,
    )


def get_image_quality_params(ext: str, quality: int | None) -> list[int]:
    if ext in ("jpg", "jpeg"):
        return [int(cv2.IMWRITE_JPEG_QUALITY), quality if quality is not None else 70]

    if ext == "webp":
        return [int(cv2.IMWRITE_WEBP_QUALITY), quality if quality is not None else 60]

    return []


def write_image(path: str, image: np.ndarray, params: Sequence[int] = ()) -> bool:
    """Encode an image by the path's extension and write it to disk.

    OpenCV 4.11 keeps a reference to every path string passed to cv2.imwrite
    or cv2.imread (opencv/opencv#28047), so recurring writes encode in memory.
    """
    ok, encoded = cv2.imencode(os.path.splitext(path)[1], image, list(params))

    if not ok:
        return False

    try:
        encoded.tofile(path)
    except OSError:
        return False

    return True


def read_image(path: str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """Read and decode an image without passing the path to OpenCV."""
    try:
        data = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None

    if data.size == 0:
        return None

    return cv2.imdecode(data, flags)


def relative_box_to_absolute(
    frame_shape: tuple[int, ...], box: list[float] | tuple[float, ...] | None
) -> tuple[int, int, int, int] | None:
    if box is None or len(box) != 4:
        return None

    frame_height = frame_shape[0]
    frame_width = frame_shape[1]
    x_min = int(box[0] * frame_width)
    y_min = int(box[1] * frame_height)
    x_max = x_min + int(box[2] * frame_width)
    y_max = y_min + int(box[3] * frame_height)

    # Historical events may store inverted relative width or height.
    x_min, x_max = sorted((x_min, x_max))
    y_min, y_max = sorted((y_min, y_max))

    x_min = max(0, min(frame_width - 1, x_min))
    y_min = max(0, min(frame_height - 1, y_min))
    x_max = max(x_min + 1, min(frame_width - 1, x_max))
    y_max = max(y_min + 1, min(frame_height - 1, y_max))

    return (x_min, y_min, x_max, y_max)


def _format_snapshot_label(
    score: float | None,
    area: int | None,
    box: tuple[int, int, int, int] | None,
    estimated_speed: float = 0,
) -> str:
    score_value = score or 0
    score_text = (
        f"{int(score_value * 100)}%" if score_value <= 1 else f"{int(score_value)}%"
    )

    if area is None and box is not None:
        area = int((box[2] - box[0]) * (box[3] - box[1]))

    label = f"{score_text} {int(area or 0)}"
    if estimated_speed:
        label = f"{label} {estimated_speed:.1f}"

    return label


def draw_snapshot_bounding_boxes(
    frame: np.ndarray,
    label: str,
    box: tuple[int, int, int, int] | None,
    score: float | None,
    area: int | None,
    attributes: list[dict[str, Any]] | None,
    color: tuple[int, int, int],
    estimated_speed: float = 0,
) -> None:
    if box is None:
        return

    draw_box_with_label(
        frame,
        box[0],
        box[1],
        box[2],
        box[3],
        label,
        _format_snapshot_label(score, area, box, estimated_speed),
        thickness=2,
        color=color,
    )

    for attribute in attributes or []:
        attribute_box = attribute.get("box")
        if attribute_box is None:
            continue

        box_area = int(
            (attribute_box[2] - attribute_box[0])
            * (attribute_box[3] - attribute_box[1])
        )
        draw_box_with_label(
            frame,
            attribute_box[0],
            attribute_box[1],
            attribute_box[2],
            attribute_box[3],
            attribute.get("label", "attribute"),
            f"{attribute.get('score', 0):.0%} {box_area}",
            thickness=2,
            color=color,
        )


def _get_snapshot_overlay_box_label(
    score: float | int | None, box: tuple[int, int, int, int]
) -> str:
    area = int((box[2] - box[0]) * (box[3] - box[1]))

    if score is None:
        return f"- {area}"

    score_value = float(score)
    score_text = (
        f"{int(score_value * 100)}%" if score_value <= 1 else f"{int(score_value)}%"
    )
    return f"{score_text} {area}"


def draw_snapshot_overlay_boxes(
    frame: np.ndarray,
    overlay_boxes: list[dict[str, Any]] | None,
    default_label: str,
    default_color: tuple[int, int, int],
) -> None:
    for overlay_box in overlay_boxes or []:
        box = overlay_box.get("box")
        if box is None:
            continue

        box_color = overlay_box.get("color", default_color)
        color = (
            tuple(box_color) if isinstance(box_color, (list, tuple)) else default_color
        )
        draw_box_with_label(
            frame,
            box[0],
            box[1],
            box[2],
            box[3],
            overlay_box.get("label", default_label),
            _get_snapshot_overlay_box_label(overlay_box.get("score"), box),
            thickness=2,
            color=color,
        )


def get_snapshot_bytes(
    frame: np.ndarray,
    frame_time: float,
    ext: str,
    *,
    timestamp: bool = False,
    bounding_box: bool = False,
    crop: bool = False,
    height: int | None = None,
    quality: int | None = None,
    label: str,
    box: tuple[int, int, int, int] | None,
    score: float | None,
    area: int | None,
    attributes: list[dict[str, Any]] | None,
    color: tuple[int, int, int],
    overlay_boxes: list[dict[str, Any]] | None = None,
    timestamp_style: Any | None = None,
    estimated_speed: float = 0,
) -> tuple[bytes | None, float]:
    best_frame = frame.copy()
    frame_height, frame_width = frame.shape[:2]

    if box is not None:
        box = normalize_box(box, frame_width, frame_height)

    if overlay_boxes:
        normalized_overlay_boxes: list[dict[str, Any]] = []
        for overlay_box in overlay_boxes:
            overlay_image_box = normalize_box(
                overlay_box.get("box"), frame_width, frame_height
            )

            if overlay_image_box is None:
                continue

            normalized_overlay_boxes.append({**overlay_box, "box": overlay_image_box})

        overlay_boxes = normalized_overlay_boxes

    crop_box = box

    if crop_box is None and overlay_boxes and len(overlay_boxes) == 1:
        crop_box = overlay_boxes[0].get("box")

    if bounding_box and box:
        draw_snapshot_bounding_boxes(
            best_frame,
            label,
            box,
            score,
            area,
            attributes,
            color,
            estimated_speed,
        )

    if bounding_box and overlay_boxes:
        draw_snapshot_overlay_boxes(best_frame, overlay_boxes, label, color)

    if crop and crop_box:
        region = calculate_region(
            best_frame.shape,
            crop_box[0],
            crop_box[1],
            crop_box[2],
            crop_box[3],
            300,
            multiplier=1.1,
        )
        best_frame = best_frame[region[1] : region[3], region[0] : region[2]]

    if height:
        height = min(height, frame.shape[0])
        width = int(height * best_frame.shape[1] / best_frame.shape[0])
        best_frame = cv2.resize(
            best_frame, dsize=(width, height), interpolation=cv2.INTER_AREA
        )

    if timestamp and timestamp_style is not None:
        colors = timestamp_style.color
        draw_timestamp(
            best_frame,
            frame_time,
            timestamp_style.format,
            font_effect=timestamp_style.effect,
            font_thickness=timestamp_style.thickness,
            font_color=(colors.blue, colors.green, colors.red),
            position=timestamp_style.position,
        )

    ret, img = cv2.imencode(
        f".{ext}", best_frame, get_image_quality_params(ext, quality)
    )

    if ret:
        return img.tobytes(), frame_time

    return None, frame_time


def grab_cv2_contours(cnts):
    # if the length the contours tuple returned by cv2.findContours
    # is '2' then we are using either OpenCV v2.4, v4-beta, or
    # v4-official
    if len(cnts) == 2:
        return cnts[0]

    # if the length of the contours tuple is '3' then we are using
    # either OpenCV v3, v4-pre, or v4-alpha
    elif len(cnts) == 3:
        return cnts[1]


def is_label_printable(label) -> bool:
    """Check if label is printable."""
    return not bool(set(label) - set(printable))


def calculate_region(frame_shape, xmin, ymin, xmax, ymax, model_size, multiplier=2):
    # size is the longest edge and divisible by 4
    size = int((max(xmax - xmin, ymax - ymin) * multiplier) // 4 * 4)
    # dont go any smaller than the model_size
    if size < model_size:
        size = model_size

    # x_offset is midpoint of bounding box minus half the size
    x_offset = int((xmax - xmin) / 2.0 + xmin - size / 2.0)
    # if outside the image
    if x_offset < 0:
        x_offset = 0
    elif x_offset > (frame_shape[1] - size):
        x_offset = max(0, (frame_shape[1] - size))

    # y_offset is midpoint of bounding box minus half the size
    y_offset = int((ymax - ymin) / 2.0 + ymin - size / 2.0)
    # # if outside the image
    if y_offset < 0:
        y_offset = 0
    elif y_offset > (frame_shape[0] - size):
        y_offset = max(0, (frame_shape[0] - size))

    return (x_offset, y_offset, x_offset + size, y_offset + size)


def calculate_16_9_crop(frame_shape, xmin, ymin, xmax, ymax, multiplier=1.25):
    min_size = 200

    # size is the longest edge and divisible by 4
    x_size = int((xmax - xmin) * multiplier)

    if x_size < min_size:
        x_size = min_size

    y_size = int((ymax - ymin) * multiplier)

    if y_size < min_size:
        y_size = min_size

    if frame_shape[1] / frame_shape[0] > 16 / 9 and x_size / y_size > 4:
        return None

    # calculate 16x9 using height
    aspect_y_size = int(9 / 16 * x_size)

    # if 16:9 by height is too small
    if aspect_y_size < y_size or aspect_y_size > frame_shape[0]:
        x_size = int((16 / 9) * y_size) // 4 * 4

        if x_size / y_size > 1.8:
            return None
    else:
        y_size = aspect_y_size // 4 * 4

    # x_offset is midpoint of bounding box minus half the size
    x_offset = int((xmax - xmin) / 2.0 + xmin - x_size / 2.0)
    # if outside the image
    if x_offset < 0:
        x_offset = 0
    elif x_offset > (frame_shape[1] - x_size):
        x_offset = max(0, (frame_shape[1] - x_size))

    # y_offset is midpoint of bounding box minus half the size
    y_offset = int((ymax - ymin) / 2.0 + ymin - y_size / 2.0)
    # # if outside the image
    if y_offset < 0:
        y_offset = 0
    elif y_offset > (frame_shape[0] - y_size):
        y_offset = max(0, (frame_shape[0] - y_size))

    return (x_offset, y_offset, x_offset + x_size, y_offset + y_size)


def get_yuv_crop(frame_shape, crop):
    # crop should be (x1,y1,x2,y2)
    frame_height = frame_shape[0] // 3 * 2
    frame_width = frame_shape[1]

    # compute the width/height of the uv channels
    uv_width = frame_width // 2  # width of the uv channels
    uv_height = frame_height // 4  # height of the uv channels

    # compute the offset for upper left corner of the uv channels
    uv_x_offset = crop[0] // 2  # x offset of the uv channels
    uv_y_offset = crop[1] // 4  # y offset of the uv channels

    # compute the width/height of the uv crops
    uv_crop_width = (crop[2] - crop[0]) // 2  # width of the cropped uv channels
    uv_crop_height = (crop[3] - crop[1]) // 4  # height of the cropped uv channels

    # ensure crop dimensions are multiples of 2 and 4
    y = (crop[0], crop[1], crop[0] + uv_crop_width * 2, crop[1] + uv_crop_height * 4)

    u1 = (
        0 + uv_x_offset,
        frame_height + uv_y_offset,
        0 + uv_x_offset + uv_crop_width,
        frame_height + uv_y_offset + uv_crop_height,
    )

    u2 = (
        uv_width + uv_x_offset,
        frame_height + uv_y_offset,
        uv_width + uv_x_offset + uv_crop_width,
        frame_height + uv_y_offset + uv_crop_height,
    )

    v1 = (
        0 + uv_x_offset,
        frame_height + uv_height + uv_y_offset,
        0 + uv_x_offset + uv_crop_width,
        frame_height + uv_height + uv_y_offset + uv_crop_height,
    )

    v2 = (
        uv_width + uv_x_offset,
        frame_height + uv_height + uv_y_offset,
        uv_width + uv_x_offset + uv_crop_width,
        frame_height + uv_height + uv_y_offset + uv_crop_height,
    )

    return y, u1, u2, v1, v2


def yuv_crop_and_resize(frame, region, height=None):
    # Crops and resizes a YUV frame while maintaining aspect ratio
    # https://stackoverflow.com/a/57022634
    height = frame.shape[0] // 3 * 2
    width = frame.shape[1]

    # get the crop box if the region extends beyond the frame
    crop_x1 = max(0, region[0])
    crop_y1 = max(0, region[1])
    # ensure these are a multiple of 4
    crop_x2 = min(width, region[2])
    crop_y2 = min(height, region[3])
    crop_box = (crop_x1, crop_y1, crop_x2, crop_y2)

    y, u1, u2, v1, v2 = get_yuv_crop(frame.shape, crop_box)

    # if the region starts outside the frame, indent the start point in the cropped frame
    y_channel_x_offset = abs(min(0, region[0]))
    y_channel_y_offset = abs(min(0, region[1]))

    uv_channel_x_offset = y_channel_x_offset // 2
    uv_channel_y_offset = y_channel_y_offset // 4

    # create the yuv region frame
    # make sure the size is a multiple of 4
    # TODO: this should be based on the size after resize now
    size = (region[3] - region[1]) // 4 * 4
    yuv_cropped_frame = np.zeros((size + size // 2, size), np.uint8)
    # fill in black
    yuv_cropped_frame[:] = 128
    yuv_cropped_frame[0:size, 0:size] = 16

    # copy the y channel
    yuv_cropped_frame[
        y_channel_y_offset : y_channel_y_offset + y[3] - y[1],
        y_channel_x_offset : y_channel_x_offset + y[2] - y[0],
    ] = frame[y[1] : y[3], y[0] : y[2]]

    uv_crop_width = u1[2] - u1[0]
    uv_crop_height = u1[3] - u1[1]

    # copy u1
    yuv_cropped_frame[
        size + uv_channel_y_offset : size + uv_channel_y_offset + uv_crop_height,
        0 + uv_channel_x_offset : 0 + uv_channel_x_offset + uv_crop_width,
    ] = frame[u1[1] : u1[3], u1[0] : u1[2]]

    # copy u2
    yuv_cropped_frame[
        size + uv_channel_y_offset : size + uv_channel_y_offset + uv_crop_height,
        size // 2 + uv_channel_x_offset : size // 2
        + uv_channel_x_offset
        + uv_crop_width,
    ] = frame[u2[1] : u2[3], u2[0] : u2[2]]

    # copy v1
    yuv_cropped_frame[
        size + size // 4 + uv_channel_y_offset : size
        + size // 4
        + uv_channel_y_offset
        + uv_crop_height,
        0 + uv_channel_x_offset : 0 + uv_channel_x_offset + uv_crop_width,
    ] = frame[v1[1] : v1[3], v1[0] : v1[2]]

    # copy v2
    yuv_cropped_frame[
        size + size // 4 + uv_channel_y_offset : size
        + size // 4
        + uv_channel_y_offset
        + uv_crop_height,
        size // 2 + uv_channel_x_offset : size // 2
        + uv_channel_x_offset
        + uv_crop_width,
    ] = frame[v2[1] : v2[3], v2[0] : v2[2]]

    return yuv_cropped_frame


def yuv_to_3_channel_yuv(yuv_frame):
    height = yuv_frame.shape[0] // 3 * 2
    width = yuv_frame.shape[1]

    # flatten the image into array
    yuv_data = yuv_frame.ravel()

    # create a numpy array to hold all the 3 channel yuv data
    all_yuv_data = np.empty((height, width, 3), dtype=np.uint8)

    y_count = height * width
    uv_count = y_count // 4

    # copy the y_channel
    all_yuv_data[:, :, 0] = yuv_data[0:y_count].reshape((height, width))
    # copy the u channel doubling each dimension
    all_yuv_data[:, :, 1] = np.repeat(
        np.reshape(
            np.repeat(yuv_data[y_count : y_count + uv_count], repeats=2, axis=0),
            (height // 2, width),
        ),
        repeats=2,
        axis=0,
    )
    # copy the v channel doubling each dimension
    all_yuv_data[:, :, 2] = np.repeat(
        np.reshape(
            np.repeat(
                yuv_data[y_count + uv_count : y_count + uv_count + uv_count],
                repeats=2,
                axis=0,
            ),
            (height // 2, width),
        ),
        repeats=2,
        axis=0,
    )

    return all_yuv_data


def copy_yuv_to_position(
    destination_frame,
    destination_offset,
    destination_shape,
    source_frame=None,
    source_channel_dim=None,
    interpolation=cv2.INTER_LINEAR,
):
    # get the coordinates of the channels for this position in the layout
    y, u1, u2, v1, v2 = get_yuv_crop(
        destination_frame.shape,
        (
            destination_offset[1],
            destination_offset[0],
            destination_offset[1] + destination_shape[1],
            destination_offset[0] + destination_shape[0],
        ),
    )

    # clear y
    destination_frame[
        y[1] : y[3],
        y[0] : y[2],
    ] = 16

    # clear u1
    destination_frame[u1[1] : u1[3], u1[0] : u1[2]] = 128
    # clear u2
    destination_frame[u2[1] : u2[3], u2[0] : u2[2]] = 128
    # clear v1
    destination_frame[v1[1] : v1[3], v1[0] : v1[2]] = 128
    # clear v2
    destination_frame[v2[1] : v2[3], v2[0] : v2[2]] = 128

    if source_frame is not None:
        # calculate the resized frame, maintaining the aspect ratio
        source_aspect_ratio = source_frame.shape[1] / (source_frame.shape[0] // 3 * 2)
        dest_aspect_ratio = destination_shape[1] / destination_shape[0]

        if source_aspect_ratio <= dest_aspect_ratio:
            y_resize_height = int(destination_shape[0] // 4 * 4)
            y_resize_width = int((y_resize_height * source_aspect_ratio) // 4 * 4)
        else:
            y_resize_width = int(destination_shape[1] // 4 * 4)
            y_resize_height = int((y_resize_width / source_aspect_ratio) // 4 * 4)

        uv_resize_width = int(y_resize_width // 2)
        uv_resize_height = int(y_resize_height // 4)

        y_y_offset = int((destination_shape[0] - y_resize_height) / 4 // 4 * 4)
        y_x_offset = int((destination_shape[1] - y_resize_width) / 2 // 4 * 4)

        uv_y_offset = y_y_offset // 4
        uv_x_offset = y_x_offset // 2

        # resize/copy y channel
        destination_frame[
            y[1] + y_y_offset : y[1] + y_y_offset + y_resize_height,
            y[0] + y_x_offset : y[0] + y_x_offset + y_resize_width,
        ] = cv2.resize(
            source_frame[
                source_channel_dim["y"][1] : source_channel_dim["y"][3],
                source_channel_dim["y"][0] : source_channel_dim["y"][2],
            ],
            dsize=(y_resize_width, y_resize_height),
            interpolation=interpolation,
        )

        # resize/copy u1
        destination_frame[
            u1[1] + uv_y_offset : u1[1] + uv_y_offset + uv_resize_height,
            u1[0] + uv_x_offset : u1[0] + uv_x_offset + uv_resize_width,
        ] = cv2.resize(
            source_frame[
                source_channel_dim["u1"][1] : source_channel_dim["u1"][3],
                source_channel_dim["u1"][0] : source_channel_dim["u1"][2],
            ],
            dsize=(uv_resize_width, uv_resize_height),
            interpolation=interpolation,
        )
        # resize/copy u2
        destination_frame[
            u2[1] + uv_y_offset : u2[1] + uv_y_offset + uv_resize_height,
            u2[0] + uv_x_offset : u2[0] + uv_x_offset + uv_resize_width,
        ] = cv2.resize(
            source_frame[
                source_channel_dim["u2"][1] : source_channel_dim["u2"][3],
                source_channel_dim["u2"][0] : source_channel_dim["u2"][2],
            ],
            dsize=(uv_resize_width, uv_resize_height),
            interpolation=interpolation,
        )
        # resize/copy v1
        destination_frame[
            v1[1] + uv_y_offset : v1[1] + uv_y_offset + uv_resize_height,
            v1[0] + uv_x_offset : v1[0] + uv_x_offset + uv_resize_width,
        ] = cv2.resize(
            source_frame[
                source_channel_dim["v1"][1] : source_channel_dim["v1"][3],
                source_channel_dim["v1"][0] : source_channel_dim["v1"][2],
            ],
            dsize=(uv_resize_width, uv_resize_height),
            interpolation=interpolation,
        )
        # resize/copy v2
        destination_frame[
            v2[1] + uv_y_offset : v2[1] + uv_y_offset + uv_resize_height,
            v2[0] + uv_x_offset : v2[0] + uv_x_offset + uv_resize_width,
        ] = cv2.resize(
            source_frame[
                source_channel_dim["v2"][1] : source_channel_dim["v2"][3],
                source_channel_dim["v2"][0] : source_channel_dim["v2"][2],
            ],
            dsize=(uv_resize_width, uv_resize_height),
            interpolation=interpolation,
        )


def get_blank_yuv_frame(width: int, height: int) -> np.ndarray:
    """Creates a black YUV 4:2:0 frame."""
    yuv_height = height * 3 // 2
    yuv_frame = np.zeros((yuv_height, width), dtype=np.uint8)

    uv_height = height // 2

    # The U and V planes are stored after the Y plane.
    u_start = height  # U plane starts right after Y plane
    v_start = u_start + uv_height // 2  # V plane starts after U plane
    yuv_frame[u_start : u_start + uv_height, :width] = 128
    yuv_frame[v_start : v_start + uv_height, :width] = 128

    return yuv_frame


def yuv_region_2_yuv(frame, region):
    try:
        # TODO: does this copy the numpy array?
        yuv_cropped_frame = yuv_crop_and_resize(frame, region)
        return yuv_to_3_channel_yuv(yuv_cropped_frame)
    except:
        print(f"frame.shape: {frame.shape}")
        print(f"region: {region}")
        raise


def yuv_region_2_rgb(frame, region):
    try:
        # TODO: does this copy the numpy array?
        yuv_cropped_frame = yuv_crop_and_resize(frame, region)
        return cv2.cvtColor(yuv_cropped_frame, cv2.COLOR_YUV2RGB_I420)
    except:
        print(f"frame.shape: {frame.shape}")
        print(f"region: {region}")
        raise


def yuv_region_2_bgr(frame, region):
    try:
        yuv_cropped_frame = yuv_crop_and_resize(frame, region)
        return cv2.cvtColor(yuv_cropped_frame, cv2.COLOR_YUV2BGR_I420)
    except:
        print(f"frame.shape: {frame.shape}")
        print(f"region: {region}")
        raise


def intersection(box_a, box_b) -> list[int] | None:
    """Return intersection box or None if boxes do not intersect."""
    if (
        box_a[2] < box_b[0]
        or box_a[0] > box_b[2]
        or box_a[1] > box_b[3]
        or box_a[3] < box_b[1]
    ):
        return None

    return (
        max(box_a[0], box_b[0]),
        max(box_a[1], box_b[1]),
        min(box_a[2], box_b[2]),
        min(box_a[3], box_b[3]),
    )


def area(box):
    return (box[2] - box[0] + 1) * (box[3] - box[1] + 1)


def intersection_over_union(box_a, box_b):
    # determine the (x, y)-coordinates of the intersection rectangle
    intersect = intersection(box_a, box_b)

    if intersect is None:
        return 0.0

    # compute the area of intersection rectangle
    inter_area = max(0, intersect[2] - intersect[0] + 1) * max(
        0, intersect[3] - intersect[1] + 1
    )

    if inter_area == 0:
        return 0.0

    # compute the area of both the prediction and ground-truth
    # rectangles
    box_a_area = (box_a[2] - box_a[0] + 1) * (box_a[3] - box_a[1] + 1)
    box_b_area = (box_b[2] - box_b[0] + 1) * (box_b[3] - box_b[1] + 1)

    # compute the intersection over union by taking the intersection
    # area and dividing it by the sum of prediction + ground-truth
    # areas - the intersection area
    iou = inter_area / float(box_a_area + box_b_area - inter_area)

    # return the intersection over union value
    return iou


def clipped(obj, frame_shape):
    # if the object is within 5 pixels of the region border, and the region is not on the edge
    # consider the object to be clipped
    box = obj[2]
    region = obj[5]
    if (
        (region[0] > 5 and box[0] - region[0] <= 5)
        or (region[1] > 5 and box[1] - region[1] <= 5)
        or (frame_shape[1] - region[2] > 5 and region[2] - box[2] <= 5)
        or (frame_shape[0] - region[3] > 5 and region[3] - box[3] <= 5)
    ):
        return True
    else:
        return False


class FrameManager(ABC):
    @abstractmethod
    def create(self, name: str, size: int) -> AnyStr:
        pass

    @abstractmethod
    def write(self, name: str) -> memoryview | None:
        pass

    @abstractmethod
    def get(
        self, name: str, shape: tuple[int, ...], frame_time: float | None = None
    ) -> np.ndarray | None:
        pass

    @abstractmethod
    def frame_times(self, camera: str) -> np.ndarray | None:
        pass

    @abstractmethod
    def close(self, name: str):
        pass

    @abstractmethod
    def close_camera(self, camera: str) -> None:
        pass

    @abstractmethod
    def delete(self, name: str):
        pass

    @abstractmethod
    def cleanup(self):
        pass


class UntrackedSharedMemory(_mpshm.SharedMemory):
    # https://github.com/python/cpython/issues/82300#issuecomment-2169035092

    __lock = threading.Lock()

    def __init__(
        self,
        name: str | None = None,
        create: bool = False,
        size: int = 0,
        *,
        track: bool = False,
    ) -> None:
        self._track = track

        # if tracking, normal init will suffice
        if track:
            return super().__init__(name=name, create=create, size=size)

        # lock so that other threads don't attempt to use the
        # register function during this time
        with self.__lock:
            # temporarily disable registration during initialization
            orig_register = _mprt.register
            _mprt.register = self.__tmp_register

            # initialize; ensure original register function is
            # re-instated
            try:
                super().__init__(name=name, create=create, size=size)
            finally:
                _mprt.register = orig_register

    @staticmethod
    def __tmp_register(*args, **kwargs) -> None:
        return

    def unlink(self) -> None:
        if _mpshm._USE_POSIX and self._name:
            _mpshm._posixshmem.shm_unlink(self._name)
            if self._track:
                _mprt.unregister(self._name, "shared_memory")


class SharedMemoryFrameManager(FrameManager):
    def __init__(self):
        self.shm_store: dict[str, UntrackedSharedMemory] = {}

    def create(self, name: str, size) -> AnyStr:
        try:
            shm = UntrackedSharedMemory(
                name=name,
                create=True,
                size=size,
            )
        except FileExistsError:
            shm = UntrackedSharedMemory(name=name)

        self.shm_store[name] = shm
        return shm.buf

    def write(self, name: str) -> memoryview | None:
        try:
            if name in self.shm_store:
                shm = self.shm_store[name]
            else:
                shm = UntrackedSharedMemory(name=name)
                self.shm_store[name] = shm
            return shm.buf
        except FileNotFoundError:
            logger.info(f"the file {name} not found")
            return None

    def frame_times(self, camera: str) -> np.ndarray | None:
        """Per-slot write times for a camera's frame ring, stamped by capture."""
        buf = self.write(f"{camera}_frame_times")

        if buf is None:
            return None

        return np.ndarray((len(buf) // 8,), dtype=np.float64, buffer=buf)

    def _holds(self, name: str, frame_time: float) -> bool:
        camera, _, index = name.rpartition("_frame")
        times = self.frame_times(camera)
        return (
            times is not None
            and index.isdigit()
            and int(index) < len(times)
            and times[int(index)] == frame_time
        )

    def get(
        self, name: str, shape: tuple[int, ...], frame_time: float | None = None
    ) -> np.ndarray | None:
        """Map a frame slot as an array without copying it.

        The array points into shared memory, so it is only valid until the next
        close(), delete(), or get() of the same name, and capture overwrites its
        pixels once the ring wraps back to this slot. Copy it to keep it longer.

        Args:
            name: Slot name, such as front_door_frame3
            shape: Array shape, which must match the slot's size
            frame_time: Time of the frame the caller was told is in the slot

        Returns:
            The frame, or None when the slot is missing, the wrong size, or holds
            a different frame than frame_time
        """
        if frame_time is not None and not self._holds(name, frame_time):
            # a ledger left over from a same-size recreate of the camera looks
            # the same as a lapped slot, so reopen it by name once
            camera = name.rpartition("_frame")[0]
            self.close(f"{camera}_frame_times")

            if not self._holds(name, frame_time):
                logger.debug("%s no longer holds the frame from %s", name, frame_time)
                return None

            # the ledger was replaced, so every cached slot maps the old segments
            self.close_camera(camera)

        try:
            required = int(np.prod(shape))
            shm = self.shm_store.get(name)
            if shm is not None and shm.size != required:
                # stale cached ref from a same-name recreate — drop and reopen
                try:
                    shm.close()
                except Exception:
                    pass
                self.shm_store.pop(name, None)
                shm = None
            if shm is None:
                shm = UntrackedSharedMemory(name=name)
                if shm.size != required:
                    # mid-recreate: OS segment doesn't match shape yet; skip
                    try:
                        shm.close()
                    except Exception:
                        pass
                    return None
                self.shm_store[name] = shm
            return np.ndarray(shape, dtype=np.uint8, buffer=shm.buf)
        except FileNotFoundError:
            return None

    def close(self, name: str):
        if name in self.shm_store:
            self.shm_store[name].close()
            del self.shm_store[name]

    def close_camera(self, camera: str) -> None:
        """Drop every cached mapping for a camera's frame ring and ledger."""
        for name in list(self.shm_store):
            owner, _, suffix = name.rpartition("_frame")

            if owner == camera and (suffix.isdigit() or suffix == "_times"):
                self.close(name)

    def delete(self, name: str):
        if name in self.shm_store:
            self.shm_store[name].close()

            try:
                self.shm_store[name].unlink()
            except FileNotFoundError:
                pass

            del self.shm_store[name]
        else:
            try:
                shm = UntrackedSharedMemory(name=name)
                shm.close()
                shm.unlink()
            except FileNotFoundError:
                pass

    def cleanup(self) -> None:
        for shm in self.shm_store.values():
            shm.close()

            try:
                shm.unlink()
            except FileNotFoundError:
                pass


def create_mask(frame_shape, mask):
    mask_img = np.zeros(frame_shape, np.uint8)
    mask_img[:] = 255

    if isinstance(mask, list):
        for m in mask:
            add_mask(m, mask_img)

    elif isinstance(mask, str):
        add_mask(mask, mask_img)

    return mask_img


def add_mask(mask: str, mask_img: np.ndarray):
    points = mask.split(",")

    # masks and zones are saved as relative coordinates
    # we know if any points are > 1 then it is using the
    # old native resolution coordinates
    if any(float(x) > 1.0 for x in points):
        raise Exception("add mask expects relative coordinates only")

    contour = np.array(
        [
            [
                int(float(points[i]) * mask_img.shape[1]),
                int(float(points[i + 1]) * mask_img.shape[0]),
            ]
            for i in range(0, len(points), 2)
        ]
    )
    cv2.fillPoly(mask_img, pts=[contour], color=(0))


def run_ffmpeg_snapshot(
    ffmpeg,
    input_path: str,
    codec: str,
    seek_time: float | None = None,
    height: int | None = None,
    timeout: int | None = None,
) -> tuple[bytes | None, str]:
    """Run ffmpeg to extract a snapshot/image from a video source."""
    ffmpeg_cmd = [
        ffmpeg.ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "warning",
    ]

    if seek_time is not None:
        ffmpeg_cmd.extend(["-ss", f"00:00:{seek_time}"])

    ffmpeg_cmd.extend(
        [
            "-i",
            input_path,
            "-frames:v",
            "1",
            "-c:v",
            codec,
            "-f",
            "image2pipe",
            "-",
        ]
    )

    if height is not None:
        ffmpeg_cmd.insert(-3, "-vf")
        ffmpeg_cmd.insert(-3, f"scale=-1:'min({height},ih)'")

    try:
        process = sp.run(
            ffmpeg_cmd,
            capture_output=True,
            timeout=timeout,
        )

        if process.returncode == 0 and process.stdout:
            return process.stdout, ""
        else:
            return None, process.stderr.decode() if process.stderr else "ffmpeg failed"
    except sp.TimeoutExpired:
        return None, "timeout"


def get_image_from_recording(
    ffmpeg,  # Ffmpeg Config
    file_path: str,
    relative_frame_time: float,
    codec: str,
    height: int | None = None,
    timeout: int = 30,
) -> Any | None:
    """retrieve a frame from given time in recording file."""

    image_data, _ = run_ffmpeg_snapshot(
        ffmpeg,
        file_path,
        codec,
        seek_time=relative_frame_time,
        height=height,
        timeout=timeout,
    )

    return image_data


def get_histogram(
    image: np.ndarray, x_min: int, y_min: int, x_max: int, y_max: int
) -> np.ndarray:
    """Return a normalized 8x8x8 BGR histogram of a box in an I420 frame.

    The box is cropped from each YUV plane before color conversion, so the
    cost depends on the box size rather than the frame size. Box edges are
    widened to even coordinates to keep chroma alignment.
    """
    height = image.shape[0] * 2 // 3
    width = image.shape[1]
    x_min = max(0, x_min // 2 * 2)
    y_min = max(0, y_min // 2 * 2)
    x_max = min(width, (x_max + 1) // 2 * 2)
    y_max = min(height, (y_max + 1) // 2 * 2)

    if x_max - x_min < 2 or y_max - y_min < 2:
        return np.zeros(512, np.float32)

    flat = image.reshape(-1)
    y_size = height * width
    uv_size = y_size // 4
    y_plane = flat[:y_size].reshape(height, width)
    u_plane = flat[y_size : y_size + uv_size].reshape(height // 2, width // 2)
    v_plane = flat[y_size + uv_size : y_size + 2 * uv_size].reshape(
        height // 2, width // 2
    )

    crop = np.concatenate(
        (
            y_plane[y_min:y_max, x_min:x_max].ravel(),
            u_plane[y_min // 2 : y_max // 2, x_min // 2 : x_max // 2].ravel(),
            v_plane[y_min // 2 : y_max // 2, x_min // 2 : x_max // 2].ravel(),
        )
    ).reshape((y_max - y_min) * 3 // 2, x_max - x_min)
    image_bgr = cv2.cvtColor(crop, cv2.COLOR_YUV2BGR_I420)

    hist = cv2.calcHist(
        [image_bgr], [0, 1, 2], None, [8, 8, 8], [0, 256, 0, 256, 0, 256]
    )
    return cv2.normalize(hist, hist).flatten()


def create_thumbnail(
    yuv_frame: np.ndarray,
    box: tuple[int, int, int, int],
    height: int = 500,
    quality: int = 100,
) -> bytes | None:
    """Return jpg thumbnail of a region of the frame."""
    frame = cv2.cvtColor(yuv_frame, cv2.COLOR_YUV2BGR_I420)
    region = calculate_region(
        frame.shape, box[0], box[1], box[2], box[3], height, multiplier=1.4
    )
    frame = frame[region[1] : region[3], region[0] : region[2]]
    width = int(height * frame.shape[1] / frame.shape[0])
    frame = cv2.resize(frame, dsize=(width, height), interpolation=cv2.INTER_AREA)
    ret, jpg = cv2.imencode(
        ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), max(1, min(100, quality))]
    )

    if ret:
        return jpg.tobytes()

    return None


def ensure_jpeg_bytes(image_data: bytes) -> bytes:
    """Ensure image data is jpeg bytes for genai"""
    try:
        img_array = np.frombuffer(image_data, dtype=np.uint8)
        img = cv2.imdecode(img_array, cv2.IMREAD_COLOR)

        if img is None:
            return image_data

        success, encoded_img = cv2.imencode(".jpg", img)

        if success:
            return encoded_img.tobytes()
    except Exception as e:
        logger.warning(f"Error when converting thumbnail to jpeg for genai: {e}")

    return image_data
