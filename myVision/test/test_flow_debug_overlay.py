"""Tests for flow counting line overlays on debug frames."""

import threading
import unittest
from types import SimpleNamespace

import numpy as np

from myVision.camera.state import CameraState
from myVision.config.camera.flow import FlowCountingConfig, FlowLineConfig


def _state(lines: list[FlowLineConfig]) -> CameraState:
    state = CameraState.__new__(CameraState)
    state.name = "test"
    state.camera_config = SimpleNamespace(
        motion=SimpleNamespace(rasterized_mask=None),
        detect=SimpleNamespace(width=320, height=180),
        zones={},
        flow_counting=FlowCountingConfig(enabled=True, lines=lines),
    )
    state._current_frame = np.zeros((270, 320), np.uint8)
    state.current_frame_time = 0.0
    state.tracked_objects = {}
    state.motion_boxes = []
    state.regions = []
    state.current_frame_lock = threading.Lock()
    return state


def _line(enabled: bool = True) -> FlowLineConfig:
    return FlowLineConfig(
        name="mid",
        enabled=enabled,
        coordinates=[[0.25, 0.5], [0.75, 0.5]],
    )


class TestFlowDebugOverlay(unittest.TestCase):
    def test_draws_enabled_line_when_requested(self) -> None:
        state = _state([_line()])
        frame = state.get_current_frame({"flow": 1})

        cyan = (frame[:, :, 0] == 255) & (frame[:, :, 1] == 255) & (frame[:, :, 2] == 0)
        self.assertGreater(int(cyan.sum()), 0)

    def test_does_not_draw_when_flow_is_not_requested(self) -> None:
        plain = _state([]).get_current_frame({})
        state = _state([_line()])

        np.testing.assert_array_equal(state.get_current_frame({}), plain)

    def test_skips_disabled_line(self) -> None:
        plain = _state([]).get_current_frame({})
        state = _state([_line(enabled=False)])

        np.testing.assert_array_equal(state.get_current_frame({"flow": 1}), plain)

    def test_no_lines_returns_plain_frame(self) -> None:
        plain = _state([]).get_current_frame({})
        state = _state([])

        np.testing.assert_array_equal(state.get_current_frame({"flow": 1}), plain)


if __name__ == "__main__":
    unittest.main()
