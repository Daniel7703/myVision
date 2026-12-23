"""Tests for directional flow counting."""

import unittest
from dataclasses import dataclass, field
from typing import Any

from myVision.config.camera.flow import (
    FlowAnchorEnum,
    FlowCountingConfig,
    FlowLineConfig,
)
from myVision.track.flow_counter import FlowCounter


@dataclass
class FakeObject:
    id: str
    label: str
    box: list[int]
    false_positive: bool = False
    end_time: float | None = None
    obj_data: dict[str, Any] = field(init=False)

    def __post_init__(self) -> None:
        self.obj_data = {
            "id": self.id,
            "label": self.label,
            "box": self.box,
        }
        if self.end_time is not None:
            self.obj_data["end_time"] = self.end_time


def build_counter(
    *,
    labels: list[str] | None = None,
    cooldown: float = 2.0,
    hysteresis: float = 0.01,
    anchor: FlowAnchorEnum = FlowAnchorEnum.bottom_center,
    coordinates: list[list[float]] | None = None,
    min_consecutive_frames: int = 2,
    max_absent_seconds: float = 2.0,
) -> FlowCounter:
    config = FlowCountingConfig(
        enabled=True,
        lines=[
            FlowLineConfig(
                name="gate",
                coordinates=coordinates or [[0.0, 0.5], [1.0, 0.5]],
                labels=labels or ["person"],
                forward="in",
                reverse="out",
                anchor=anchor,
                hysteresis=hysteresis,
                cooldown=cooldown,
                min_consecutive_frames=min_consecutive_frames,
                max_absent_seconds=max_absent_seconds,
            )
        ],
    )
    return FlowCounter("cam", config, (100, 100))


class TestFlowCounter(unittest.TestCase):
    def test_forward_and_reverse_crossings(self) -> None:
        counter = build_counter()

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        crossings = counter.process(2.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")
        self.assertEqual(crossings[0].line, "gate")
        self.assertEqual(crossings[0].label, "person")
        self.assertEqual(crossings[0].frame_time, 2.0)

        self.assertEqual(counter.process(3.0, [above]), [])
        crossings = counter.process(4.0, [above])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "out")
        self.assertEqual(crossings[0].frame_time, 4.0)

    def test_label_filtering(self) -> None:
        counter = build_counter(labels=["person"])

        above = FakeObject("obj1", "car", [40, 20, 60, 40])
        below = FakeObject("obj1", "car", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(2.0, [below]), [])

    def test_hysteresis_suppresses_jitter(self) -> None:
        counter = build_counter(hysteresis=0.05)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        near_line_above = FakeObject("obj1", "person", [40, 45, 60, 49])
        near_line_below = FakeObject("obj1", "person", [40, 51, 60, 52])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [near_line_above]), [])
        self.assertEqual(counter.process(2.0, [near_line_below]), [])
        self.assertEqual(counter.process(3.0, [near_line_above]), [])
        self.assertEqual(counter.states[("gate", "obj1")].confirmed_side, -1)

    def test_cooldown_suppresses_quick_return(self) -> None:
        counter = build_counter(cooldown=1.0, min_consecutive_frames=1)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        crossings = counter.process(0.5, [below])
        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")

        # The confirmed side changes even though cooldown suppresses the count.
        self.assertEqual(counter.process(1.0, [above]), [])
        self.assertEqual(counter.states[("gate", "obj1")].confirmed_side, -1)

        crossings = counter.process(1.5, [below])
        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")
        self.assertEqual(crossings[0].frame_time, 1.5)

    def test_center_anchor(self) -> None:
        counter = build_counter(anchor=FlowAnchorEnum.center)

        # The box bottom is below the line but the center is above it.
        above_center = FakeObject("obj1", "person", [40, 20, 60, 60])
        below_center = FakeObject("obj1", "person", [40, 40, 60, 80])

        self.assertEqual(counter.process(0.0, [above_center]), [])
        self.assertEqual(counter.process(1.0, [below_center]), [])
        crossings = counter.process(2.0, [below_center])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")

    def test_false_positive_objects_are_not_counted(self) -> None:
        counter = build_counter()

        above = FakeObject("obj1", "person", [40, 20, 60, 40], false_positive=True)
        below = FakeObject("obj1", "person", [40, 60, 60, 80], false_positive=True)

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(2.0, [below]), [])

    def test_disabled_config_does_not_count(self) -> None:
        counter = build_counter()
        counter.config.enabled = False

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(2.0, [below]), [])

    def test_observations_outside_finite_segment_are_ignored(self) -> None:
        counter = build_counter(coordinates=[[0.25, 0.5], [0.75, 0.5]])

        inside_above = FakeObject("obj1", "person", [40, 20, 60, 40])
        inside_below = FakeObject("obj1", "person", [40, 60, 60, 80])
        outside_below_left = FakeObject("obj1", "person", [5, 60, 15, 80])
        outside_below_right = FakeObject("obj1", "person", [85, 60, 95, 80])

        self.assertEqual(counter.process(0.0, [inside_above]), [])
        self.assertEqual(counter.process(1.0, [outside_below_left]), [])
        self.assertEqual(counter.process(2.0, [outside_below_right]), [])
        self.assertEqual(
            counter.states[("gate", "obj1")].confirmed_side,
            -1,
        )
        self.assertEqual(counter.process(3.0, [inside_below]), [])
        crossings = counter.process(4.0, [inside_below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")
        self.assertEqual(crossings[0].frame_time, 4.0)

    def test_outside_segment_does_not_interrupt_pending_confirmation(self) -> None:
        counter = build_counter(coordinates=[[0.25, 0.5], [0.75, 0.5]])

        inside_above = FakeObject("obj1", "person", [40, 20, 60, 40])
        inside_below = FakeObject("obj1", "person", [40, 60, 60, 80])
        outside_below = FakeObject("obj1", "person", [5, 60, 15, 80])

        self.assertEqual(counter.process(0.0, [inside_above]), [])
        self.assertEqual(counter.process(1.0, [inside_below]), [])
        self.assertEqual(counter.process(2.0, [outside_below]), [])
        crossings = counter.process(3.0, [inside_below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")
        self.assertEqual(crossings[0].frame_time, 3.0)

    def test_segment_endpoints_are_inclusive(self) -> None:
        counter = build_counter(coordinates=[[0.25, 0.5], [0.75, 0.5]])

        for name, above_box, below_box in [
            (
                "left",
                [20, 20, 30, 40],
                [20, 60, 30, 80],
            ),
            (
                "right",
                [70, 20, 80, 40],
                [70, 60, 80, 80],
            ),
        ]:
            with self.subTest(endpoint=name):
                counter.states.clear()
                above = FakeObject("obj1", "person", above_box)
                below = FakeObject("obj1", "person", below_box)

                self.assertEqual(counter.process(0.0, [above]), [])
                self.assertEqual(counter.process(1.0, [below]), [])
                crossings = counter.process(2.0, [below])

                self.assertEqual(len(crossings), 1)
                self.assertEqual(crossings[0].direction, "in")

    def test_single_frame_jump_does_not_count(self) -> None:
        counter = build_counter()

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(2.0, [above]), [])
        self.assertEqual(counter.process(3.0, [below]), [])
        crossings = counter.process(4.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].frame_time, 4.0)

    def test_single_frame_confirmation_config(self) -> None:
        counter = build_counter(min_consecutive_frames=1)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        crossings = counter.process(1.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")

    def test_hysteresis_band_clears_pending_without_changing_confirmed(self) -> None:
        counter = build_counter(hysteresis=0.05)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])
        in_band = FakeObject("obj1", "person", [40, 40, 60, 50])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(2.0, [in_band]), [])
        self.assertEqual(counter.states[("gate", "obj1")].confirmed_side, -1)
        self.assertEqual(counter.process(3.0, [below]), [])
        crossings = counter.process(4.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")
        self.assertEqual(crossings[0].frame_time, 4.0)

    def test_return_to_confirmed_side_clears_pending(self) -> None:
        counter = build_counter()

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(2.0, [above]), [])
        self.assertEqual(counter.process(3.0, [below]), [])
        crossings = counter.process(4.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].frame_time, 4.0)

    def test_brief_absence_retains_confirmed_side_and_pending(self) -> None:
        counter = build_counter()

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(1.5, []), [])
        crossings = counter.process(2.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")
        self.assertEqual(crossings[0].frame_time, 2.0)

    def test_missing_frames_do_not_increase_confirmation_count(self) -> None:
        counter = build_counter(min_consecutive_frames=3)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        self.assertEqual(counter.process(1.25, []), [])
        self.assertEqual(counter.process(1.5, [below]), [])
        self.assertEqual(counter.process(1.75, []), [])
        crossings = counter.process(2.0, [below])

        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].frame_time, 2.0)

    def test_absence_timeout_clears_state_at_threshold(self) -> None:
        counter = build_counter(max_absent_seconds=1.0)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(0.5, []), [])
        self.assertIn(("gate", "obj1"), counter.states)
        self.assertEqual(counter.process(1.0, []), [])
        self.assertEqual(counter.states, {})
        self.assertEqual(counter.process(1.1, [below]), [])
        self.assertEqual(counter.states[("gate", "obj1")].confirmed_side, 1)

    def test_zero_absence_timeout_clears_missing_but_keeps_present(self) -> None:
        counter = build_counter(max_absent_seconds=0)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(0.5, []), [])
        self.assertEqual(counter.states, {})

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [below]), [])
        crossings = counter.process(2.0, [below])
        self.assertEqual(len(crossings), 1)
        self.assertEqual(crossings[0].direction, "in")

    def test_explicit_track_end_clears_all_line_states(self) -> None:
        config = FlowCountingConfig(
            enabled=True,
            lines=[
                FlowLineConfig(
                    name="gate",
                    coordinates=[[0.0, 0.5], [1.0, 0.5]],
                    min_consecutive_frames=2,
                    max_absent_seconds=2.0,
                ),
                FlowLineConfig(
                    name="side",
                    coordinates=[[0.5, 0.0], [0.5, 1.0]],
                    min_consecutive_frames=2,
                    max_absent_seconds=2.0,
                ),
            ],
        )
        counter = FlowCounter("cam", config, (100, 100))
        above = FakeObject("obj1", "person", [40, 20, 60, 40])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertIn(("gate", "obj1"), counter.states)
        self.assertIn(("side", "obj1"), counter.states)

        ended = FakeObject("obj1", "person", [40, 20, 60, 40], end_time=1.0)
        self.assertEqual(counter.process(1.0, [ended]), [])
        self.assertEqual(counter.states, {})

    def test_explicit_track_end_is_not_evaluated_and_resets_same_id(self) -> None:
        counter = build_counter()

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])
        ended_below = FakeObject("obj1", "person", [40, 60, 60, 80], end_time=1.0)

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, [ended_below]), [])
        self.assertEqual(counter.states, {})

        self.assertEqual(counter.process(2.0, [below]), [])
        self.assertEqual(counter.process(3.0, [below]), [])
        self.assertEqual(counter.states[("gate", "obj1")].confirmed_side, 1)

    def test_same_id_after_timeout_starts_clean(self) -> None:
        counter = build_counter(max_absent_seconds=1.0)

        above = FakeObject("obj1", "person", [40, 20, 60, 40])
        below = FakeObject("obj1", "person", [40, 60, 60, 80])

        self.assertEqual(counter.process(0.0, [above]), [])
        self.assertEqual(counter.process(1.0, []), [])
        self.assertEqual(counter.states, {})
        self.assertEqual(counter.process(2.0, [below]), [])
        self.assertEqual(counter.states[("gate", "obj1")].confirmed_side, 1)


if __name__ == "__main__":
    unittest.main()
