"""Directional crossing counts for configured counting lines."""

import logging
import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Protocol

from myVision.config.camera.flow import (
    FlowAnchorEnum,
    FlowCountingConfig,
    FlowLineConfig,
)

logger = logging.getLogger(__name__)


class FlowObject(Protocol):
    """The subset of a tracked object needed to evaluate a counting line."""

    obj_data: dict[str, Any]

    @property
    def false_positive(self) -> bool: ...


@dataclass(frozen=True)
class FlowCrossing:
    """A single tracked object passing a counting line."""

    camera: str
    line: str
    direction: str
    label: str
    frame_time: float


@dataclass
class _LineState:
    confirmed_side: int = 0
    pending_side: int = 0
    pending_frames: int = 0
    last_count_time: float = float("-inf")
    last_seen_time: float = float("-inf")


class FlowCounter:
    """Evaluate counting lines against tracked objects on every frame.

    A point's signed side is the cross product of the line vector P1 -> P2 and
    the vector P1 -> P. Crossing from the negative side to the positive side
    counts as the line's ``forward`` direction; the opposite crossing counts as
    ``reverse``.
    """

    def __init__(
        self,
        camera: str,
        config: FlowCountingConfig,
        frame_shape: tuple[int, int],
    ) -> None:
        self.camera = camera
        self.config = config
        self.height, self.width = frame_shape if len(frame_shape) == 2 else (0, 0)
        self.lines = [line for line in config.lines if line.enabled]
        self.lines_by_name = {line.name: line for line in self.lines}
        self.states: dict[tuple[str, str], _LineState] = {}

    def process(
        self, frame_time: float, objects: Iterable[FlowObject]
    ) -> list[FlowCrossing]:
        """Return crossings produced by the current frame's tracked objects."""
        if not self.config.enabled or not self.lines:
            return []

        if not self.width or not self.height:
            return []

        objects_list = list(objects)
        present_ids: set[str] = set()
        ended_ids: set[str] = set()

        for obj in objects_list:
            obj_data = obj.obj_data
            object_id = obj_data.get("id")

            if not object_id:
                continue

            if obj_data.get("end_time") is not None:
                ended_ids.add(object_id)
            else:
                present_ids.add(object_id)

        if ended_ids:
            self._remove_objects(ended_ids)

        self._prune(frame_time, present_ids)

        crossings: list[FlowCrossing] = []

        for obj in objects_list:
            obj_data = obj.obj_data
            object_id = obj_data.get("id")

            if not object_id or object_id in ended_ids:
                continue

            label = obj_data.get("label", "")

            if obj.false_positive or not label:
                continue

            for line in self.lines:
                if line.labels and label not in line.labels:
                    continue

                crossing = self._evaluate(line, obj_data, object_id, label, frame_time)

                if crossing is not None:
                    crossings.append(crossing)

        self._prune(frame_time, present_ids)
        return crossings

    def _anchor_point(
        self, line: FlowLineConfig, obj_data: dict[str, Any]
    ) -> tuple[float, float] | None:
        box = obj_data.get("box")

        if not box or len(box) != 4:
            return None

        x1, y1, x2, y2 = (float(value) for value in box)

        if line.anchor == FlowAnchorEnum.center:
            return ((x1 + x2) / 2, (y1 + y2) / 2)

        return ((x1 + x2) / 2, y2)

    def _evaluate(
        self,
        line: FlowLineConfig,
        obj_data: dict[str, Any],
        object_id: str,
        label: str,
        frame_time: float,
    ) -> FlowCrossing | None:
        point = self._anchor_point(line, obj_data)

        if point is None:
            return None

        geometry = self._side_and_projection(line, point)

        if geometry is None:
            return None

        side, projection = geometry
        state_key = (line.name, object_id)
        state = self.states.get(state_key)

        if state is None:
            state = self.states[state_key] = _LineState()

        state.last_seen_time = frame_time

        if projection < 0.0 or projection > 1.0:
            # Ignore observations outside the finite segment without changing
            # confirmed or pending crossing state.
            return None

        strong_enough = abs(side) > (line.hysteresis * min(self.height, self.width))

        if not strong_enough:
            # Stay inside the hysteresis band until the object clearly leaves it.
            state.pending_side = 0
            state.pending_frames = 0
            return None

        side_sign = 1 if side > 0 else -1

        if state.confirmed_side == 0:
            state.confirmed_side = side_sign
            state.pending_side = 0
            state.pending_frames = 0
            return None

        if side_sign == state.confirmed_side:
            state.pending_side = 0
            state.pending_frames = 0
            return None

        if state.pending_side == side_sign:
            state.pending_frames += 1
        else:
            state.pending_side = side_sign
            state.pending_frames = 1

        if state.pending_frames < line.min_consecutive_frames:
            return None

        previous_side = state.confirmed_side
        state.confirmed_side = side_sign
        state.pending_side = 0
        state.pending_frames = 0

        if frame_time - state.last_count_time < line.cooldown:
            return None

        state.last_count_time = frame_time
        direction = line.forward if previous_side < 0 < side_sign else line.reverse

        return FlowCrossing(
            camera=self.camera,
            line=line.name,
            direction=direction,
            label=label,
            frame_time=frame_time,
        )

    def _side_and_projection(
        self, line: FlowLineConfig, point: tuple[float, float]
    ) -> tuple[float, float] | None:
        (rx1, ry1), (rx2, ry2) = line.coordinates
        x1, y1 = rx1 * self.width, ry1 * self.height
        x2, y2 = rx2 * self.width, ry2 * self.height
        dx = x2 - x1
        dy = y2 - y1
        line_length_squared = dx * dx + dy * dy

        if line_length_squared == 0:
            return None

        px = point[0] - x1
        py = point[1] - y1
        projection = (px * dx + py * dy) / line_length_squared
        cross = dx * py - dy * px
        side = cross / math.sqrt(line_length_squared)

        # Normalize to a signed perpendicular distance in pixels so hysteresis
        # is independent of the line's length on screen.
        return side, projection

    def _remove_objects(self, object_ids: set[str]) -> None:
        stale = [key for key in self.states if key[1] in object_ids]

        for key in stale:
            del self.states[key]

    def _prune(self, frame_time: float, present_ids: set[str]) -> None:
        if not self.states:
            return

        stale: list[tuple[str, str]] = []

        for key, state in self.states.items():
            line = self.lines_by_name.get(key[0])

            if line is None:
                stale.append(key)
                continue

            if line.max_absent_seconds == 0 and key[1] in present_ids:
                continue

            if frame_time - state.last_seen_time >= line.max_absent_seconds:
                stale.append(key)

        for key in stale:
            del self.states[key]
