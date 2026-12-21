"""Regions a privacy transform is applied to.

Regions come from the detections of the same frame that is being output. A
box from an earlier frame is never applied to a later frame, a box that
leaves the frame is clipped to it and a box that has no area left is
dropped. Motion boxes and mask polygons are never read here.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["RegionBox", "region_boxes"]


@dataclass(frozen=True)
class RegionBox:
    """One region in pixel coordinates of the frame being output.

    Attributes:
        x1: Left edge, inclusive
        y1: Top edge, inclusive
        x2: Right edge, exclusive
        y2: Bottom edge, exclusive
    """

    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def width(self) -> int:
        """Width of the region in pixels."""
        return self.x2 - self.x1

    @property
    def height(self) -> int:
        """Height of the region in pixels."""
        return self.y2 - self.y1


def _to_region(
    raw_box: Any,
    padding: int,
    width: int,
    height: int,
) -> RegionBox | None:
    """Return one clipped region, or None when the box cannot be used.

    Args:
        raw_box: Box taken from a detection, expected as [x1, y1, x2, y2]
        padding: Pixels the box is grown by before it is clipped
        width: Width of the frame being output
        height: Height of the frame being output

    Returns:
        The clipped region, or None when the box is malformed, leaves the
        frame entirely or has no area left
    """
    if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
        return None

    try:
        x1, y1, x2, y2 = (int(round(float(value))) for value in raw_box)
    except (TypeError, ValueError):
        return None

    x1 -= padding
    y1 -= padding
    x2 += padding
    y2 += padding

    x1 = max(0, min(width, x1))
    y1 = max(0, min(height, y1))
    x2 = max(0, min(width, x2))
    y2 = max(0, min(height, y2))

    if x2 <= x1 or y2 <= y1:
        return None

    return RegionBox(x1, y1, x2, y2)


def region_boxes(
    tracked_objects: Iterable[Any] | None,
    frame_time: float | None,
    categories: Sequence[str],
    padding: int,
    frame_shape: tuple[int, int],
) -> list[RegionBox]:
    """Return the regions of one frame.

    Args:
        tracked_objects: Tracked object dictionaries of the frame, as
            published for the output surfaces. Anything that is not a
            dictionary is skipped
        frame_time: Frame time of the frame being output. An object whose
            frame time differs is from another frame and is not used
        categories: Labels whose boxes become regions
        padding: Pixels every region is grown by
        frame_shape: Shape of the frame being output, as (height, width)

    Returns:
        The usable regions of this frame, which may be empty
    """
    height, width = frame_shape
    wanted = set(categories)
    regions: list[RegionBox] = []

    for obj in tracked_objects or ():
        if not isinstance(obj, Mapping):
            continue

        # a region of another frame is never applied to this frame
        if frame_time is None or obj.get("frame_time") != frame_time:
            continue

        if obj.get("label") in wanted:
            region = _to_region(obj.get("box"), padding, width, height)

            if region is not None:
                regions.append(region)

        for attribute in obj.get("current_attributes") or ():
            if not isinstance(attribute, Mapping):
                continue

            if attribute.get("label") not in wanted:
                continue

            region = _to_region(attribute.get("box"), padding, width, height)

            if region is not None:
                regions.append(region)

    return regions
