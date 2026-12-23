"""Tests for refined debug-view drawing parameters."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from myVision.camera.state import FLOW_LINE_COLOR, CameraState
from myVision.config import ZoomingModeEnum
from myVision.util.image import LabelLayout, draw_box_with_label


def _tracked_object(
    *,
    frame_time: float = 100.0,
    stationary: bool = False,
    label: str = "person",
    obj_id: str = "1",
    box: list[int] | None = None,
    current_attributes: list | None = None,
    current_zones: list[str] | None = None,
    path_data: list | None = None,
    current_estimated_speed: float = 0.0,
) -> SimpleNamespace:
    return SimpleNamespace(
        to_dict=lambda: {
            "frame_time": frame_time,
            "stationary": stationary,
            "label": label,
            "id": obj_id,
            "box": box if box is not None else [20, 20, 80, 80],
            "sub_label": None,
            "recognized_license_plate": None,
            "score": 0.9,
            "area": 3600,
            "current_estimated_speed": current_estimated_speed,
            "current_attributes": current_attributes or [],
            "current_zones": current_zones or [],
            "path_data": path_data or [],
        }
    )


def _flow_line() -> SimpleNamespace:
    return SimpleNamespace(
        name="mid",
        enabled=True,
        coordinates=[[0.1, 0.5], [0.9, 0.5]],
    )


def _state(
    tracked_objects: dict | None = None,
    zones: dict | None = None,
    ptz: bool = False,
    zooming: ZoomingModeEnum = ZoomingModeEnum.disabled,
    motion_boxes: list | None = None,
    regions: list | None = None,
    flow_lines: list | None = None,
) -> CameraState:
    state = CameraState.__new__(CameraState)
    state.name = "test"
    state.model = SimpleNamespace(colormap={"person": (0, 255, 0)})
    state.camera_config = SimpleNamespace(
        motion=SimpleNamespace(rasterized_mask=None),
        detect=SimpleNamespace(width=320, height=180),
        zones=zones or {},
        flow_counting=SimpleNamespace(lines=flow_lines or []),
        onvif=SimpleNamespace(
            autotracking=SimpleNamespace(
                enabled=ptz,
                zooming=zooming,
                zoom_factor=1,
            )
        ),
    )
    state.ptz_autotracker_thread = SimpleNamespace(
        autotracker_init={"test": ptz},
        tracked_object={"test": SimpleNamespace(obj_data={"id": "1"}) if ptz else None},
    )
    state._current_frame = np.zeros((270, 320), np.uint8)
    state.current_frame_time = 100.0
    state.tracked_objects = tracked_objects or {}
    state.motion_boxes = motion_boxes or []
    state.regions = regions or []
    state.current_frame_lock = threading.Lock()
    return state


class TestDrawBoxWithLabelDefaults(unittest.TestCase):
    def test_default_parameters_match_explicit_line_8_and_thickness_two(self) -> None:
        default_frame = np.zeros((120, 160, 3), np.uint8)
        explicit_frame = np.zeros((120, 160, 3), np.uint8)

        draw_box_with_label(default_frame, 10, 20, 100, 90, "person", "90% 3600")
        draw_box_with_label(
            explicit_frame,
            10,
            20,
            100,
            90,
            "person",
            "90% 3600",
            line_type=cv2.LINE_8,
            text_thickness=2,
        )

        np.testing.assert_array_equal(default_frame, explicit_frame)

    def test_default_path_preserves_opencv_call_order_and_arguments(self) -> None:
        frame = np.zeros((120, 160, 3), np.uint8)

        with (
            patch(
                "myVision.util.image.cv2.getTextSize",
                return_value=((50, 10), 3),
            ) as get_text_size,
            patch("myVision.util.image.cv2.rectangle") as rectangle,
            patch("myVision.util.image.cv2.putText") as put_text,
        ):
            result = draw_box_with_label(
                frame,
                10,
                40,
                100,
                90,
                "person",
                "90% 3600",
                max_label_width=10,
            )

        self.assertIsNone(result)
        get_text_size.assert_called_once_with(
            "person: 90% 3600",
            cv2.FONT_HERSHEY_SIMPLEX,
            fontScale=0.5,
            thickness=2,
        )
        self.assertEqual(rectangle.call_count, 2)
        self.assertEqual(
            rectangle.call_args_list[0].args,
            (frame, (10, 40), (100, 90), (0, 0, 255), 2),
        )
        self.assertEqual(rectangle.call_args_list[0].kwargs, {"lineType": cv2.LINE_8})
        self.assertEqual(
            rectangle.call_args_list[1].args,
            (frame, (10, 19), (62, 32), (0, 0, 255), cv2.FILLED),
        )
        put_text.assert_called_once_with(
            frame,
            "person: 90% 3600",
            (10, 29),
            cv2.FONT_HERSHEY_SIMPLEX,
            fontScale=0.5,
            color=(0, 0, 0),
            thickness=2,
            lineType=cv2.LINE_8,
        )

    def test_layout_width_option_is_ignored_without_layout(self) -> None:
        default_frame = np.zeros((120, 160, 3), np.uint8)
        with_width_frame = np.zeros((120, 160, 3), np.uint8)

        draw_box_with_label(default_frame, 10, 40, 100, 90, "person", "90% 3600")
        draw_box_with_label(
            with_width_frame,
            10,
            40,
            100,
            90,
            "person",
            "90% 3600",
            max_label_width=10,
        )

        np.testing.assert_array_equal(default_frame, with_width_frame)


class TestDebugLabelLayout(unittest.TestCase):
    def _draw_label(
        self,
        frame: np.ndarray,
        box: tuple[int, int, int, int],
        layout: LabelLayout,
        *,
        label: str = "person",
        info: str = "90% 3600",
        position: str = "ul",
        max_label_width: int | None = None,
        color: tuple[int, int, int] = (0, 255, 0),
    ) -> tuple[int, int, int, int]:
        draw_box_with_label(
            frame,
            box[0],
            box[1],
            box[2],
            box[3],
            label,
            info,
            thickness=1,
            color=color,
            position=position,
            line_type=cv2.LINE_8,
            text_line_type=cv2.LINE_AA,
            text_thickness=1,
            label_layout=layout,
            max_label_width=max_label_width,
        )
        return layout.placed_boxes[-1]

    def _overlap_area(
        self,
        box_a: tuple[int, int, int, int],
        box_b: tuple[int, int, int, int],
    ) -> int:
        width = min(box_a[2], box_b[2]) - max(box_a[0], box_b[0])
        height = min(box_a[3], box_b[3]) - max(box_a[1], box_b[1])
        if width <= 0 or height <= 0:
            return 0
        return width * height

    def test_preferred_candidate_places_single_line_above_box(self) -> None:
        frame = np.zeros((140, 240, 3), np.uint8)
        layout = LabelLayout(margin=4, max_label_width=200)
        size = cv2.getTextSize("person: 90% 3600", cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
        expected_width = size[0][0] + 2
        expected_height = size[0][1] + size[1]

        rect = self._draw_label(frame, (40, 70, 100, 110), layout)

        self.assertEqual(
            rect,
            (
                40,
                70 - expected_height - 8,
                40 + expected_width,
                70 - 8,
            ),
        )

    def test_label_candidate_avoids_previously_placed_label(self) -> None:
        frame = np.zeros((140, 240, 3), np.uint8)
        layout = LabelLayout(margin=4, max_label_width=200)

        first = self._draw_label(frame, (20, 60, 70, 100), layout)
        second = self._draw_label(frame, (30, 60, 80, 100), layout)

        self.assertEqual(self._overlap_area(first, second), 0)
        for rect in (first, second):
            self.assertGreaterEqual(rect[0], 0)
            self.assertGreaterEqual(rect[1], 0)
            self.assertLessEqual(rect[2], 240)
            self.assertLessEqual(rect[3], 140)

    def test_falls_back_to_minimum_overlap_and_stays_in_bounds(self) -> None:
        frame = np.zeros((120, 300, 3), np.uint8)
        layout = LabelLayout(margin=0, max_label_width=200)
        occupied = (0, 0, 220, 120)
        layout.add_box(occupied)
        box = (100, 40, 140, 70)

        rect = self._draw_label(frame, box, layout)

        label_width = rect[2] - rect[0]
        label_height = rect[3] - rect[1]
        chosen_overlap = self._overlap_area(rect, occupied)
        primary_rect = (
            box[0],
            box[1] - label_height - 8,
            box[0] + label_width,
            box[1] - 8,
        )
        primary_overlap = self._overlap_area(primary_rect, occupied)

        self.assertGreater(chosen_overlap, 0)
        self.assertLess(chosen_overlap, primary_overlap)
        self.assertGreaterEqual(rect[0], 0)
        self.assertGreaterEqual(rect[1], 0)
        self.assertLessEqual(rect[2], 300)
        self.assertLessEqual(rect[3], 120)

    def test_label_stays_inside_frame_for_all_edges(self) -> None:
        frame_width = 200
        frame_height = 160
        margin = 4
        cases = [
            ("ul", (2, 2, 40, 30)),
            ("ur", (160, 2, 198, 30)),
            ("bl", (2, 130, 40, 158)),
            ("br", (160, 130, 198, 158)),
        ]

        for position, box in cases:
            with self.subTest(position=position):
                frame = np.zeros((frame_height, frame_width, 3), np.uint8)
                layout = LabelLayout(margin=margin, max_label_width=80)
                rect = self._draw_label(
                    frame,
                    box,
                    layout,
                    info="long description with several words 90% 3600",
                    position=position,
                    max_label_width=80,
                )

                self.assertGreaterEqual(rect[0], margin)
                self.assertGreaterEqual(rect[1], margin)
                self.assertLessEqual(rect[2], frame_width - margin)
                self.assertLessEqual(rect[3], frame_height - margin)

    def test_long_label_wraps_with_aligned_background_and_preserved_style(
        self,
    ) -> None:
        frame = np.zeros((200, 300, 3), np.uint8)
        layout = LabelLayout(margin=4, max_label_width=200)
        text = "person: description with several words 90% 3600"
        put_text_calls: list[tuple[tuple, dict]] = []
        rectangle_calls: list[tuple[tuple, dict]] = []
        original_put_text = cv2.putText
        original_rectangle = cv2.rectangle

        def record_put_text(*args, **kwargs):
            put_text_calls.append((args, kwargs))
            return original_put_text(*args, **kwargs)

        def record_rectangle(*args, **kwargs):
            rectangle_calls.append((args, kwargs))
            return original_rectangle(*args, **kwargs)

        with (
            patch(
                "myVision.util.image.cv2.putText",
                side_effect=record_put_text,
            ),
            patch(
                "myVision.util.image.cv2.rectangle",
                side_effect=record_rectangle,
            ),
        ):
            draw_box_with_label(
                frame,
                30,
                90,
                130,
                130,
                "person",
                "description with several words 90% 3600",
                thickness=1,
                color=(0, 255, 0),
                position="ul",
                line_type=cv2.LINE_8,
                text_line_type=cv2.LINE_AA,
                text_thickness=1,
                label_layout=layout,
                max_label_width=70,
            )

        left, top, right, bottom = layout.placed_boxes[0]
        lines = [call[0][1] for call in put_text_calls]
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), text)

        max_line_width = 0
        total_height = 0
        cursor_y = top
        for (args, kwargs), line in zip(put_text_calls, lines):
            line_size = cv2.getTextSize(line, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
            line_width = line_size[0][0]
            line_height = line_size[0][1] + line_size[1]
            self.assertLessEqual(line_width, 70)
            max_line_width = max(max_line_width, line_width)
            self.assertIs(args[0], frame)
            self.assertEqual(args[2], (left, cursor_y + line_height - 3))
            self.assertEqual(args[3], cv2.FONT_HERSHEY_SIMPLEX)
            self.assertEqual(kwargs["fontScale"], 0.5)
            self.assertEqual(kwargs["color"], (0, 0, 0))
            self.assertEqual(kwargs["thickness"], 1)
            self.assertEqual(kwargs["lineType"], cv2.LINE_AA)
            cursor_y += line_height
            total_height += line_height

        self.assertEqual(right - left, max_line_width + 2)
        self.assertEqual(bottom - top, total_height)
        self.assertEqual(rectangle_calls[1][0][1], (left, top))
        self.assertEqual(rectangle_calls[1][0][2], (right, bottom))
        self.assertEqual(rectangle_calls[1][0][3], (0, 255, 0))
        self.assertEqual(rectangle_calls[1][0][4], cv2.FILLED)
        self.assertGreater(int(np.count_nonzero(frame)), 0)

    def test_layout_default_max_width_wraps_when_call_option_omitted(self) -> None:
        frame = np.zeros((160, 200, 3), np.uint8)
        layout = LabelLayout(margin=4, max_label_width=60)

        rect = self._draw_label(
            frame,
            (20, 80, 100, 120),
            layout,
            info="long description with several words 90% 3600",
        )

        self.assertLessEqual(rect[2] - rect[0], 62)
        self.assertGreater(rect[3] - rect[1], 17)


class TestDebugBoundingBoxDrawing(unittest.TestCase):
    def _draw(
        self,
        obj: SimpleNamespace,
        ptz: bool = False,
        draw_options: dict | None = None,
    ):
        state = _state({"1": obj}, ptz=ptz)
        options = {"bounding_boxes": 1}
        if draw_options:
            options.update(draw_options)
        with patch("myVision.camera.state.draw_box_with_label") as draw:
            state.get_current_frame(options)
        return draw.call_args_list

    def assert_crisp_box_with_smooth_label(self, call) -> None:
        self.assertEqual(call.kwargs["line_type"], cv2.LINE_8)
        self.assertEqual(call.kwargs["text_line_type"], cv2.LINE_AA)
        self.assertEqual(call.kwargs["text_thickness"], 1)

    def test_moving_box_uses_one_pixel_and_antialiasing(self) -> None:
        calls = self._draw(_tracked_object())

        self.assertEqual(calls[0].kwargs["thickness"], 1)
        self.assert_crisp_box_with_smooth_label(calls[0])
        self.assertEqual(calls[0].kwargs["color"], (0, 255, 0))

    def test_stationary_box_uses_one_pixel_and_antialiasing(self) -> None:
        calls = self._draw(_tracked_object(stationary=True))

        self.assertEqual(calls[0].kwargs["thickness"], 1)
        self.assert_crisp_box_with_smooth_label(calls[0])
        self.assertEqual(calls[0].kwargs["color"], (220, 220, 220))

    def test_stale_box_uses_one_pixel_and_antialiasing(self) -> None:
        calls = self._draw(_tracked_object(frame_time=50.0))

        self.assertEqual(calls[0].kwargs["thickness"], 1)
        self.assert_crisp_box_with_smooth_label(calls[0])
        self.assertEqual(calls[0].kwargs["color"], (255, 0, 0))

    def test_speed_label_is_shown_by_default_and_when_enabled(self) -> None:
        obj = _tracked_object(current_estimated_speed=2.5)

        default_calls = self._draw(obj)
        enabled_calls = self._draw(obj, draw_options={"speed": 1})

        self.assertEqual(default_calls[0].args[6], "90% 3600 2.5")
        self.assertEqual(enabled_calls[0].args[6], "90% 3600 2.5")

    def test_speed_label_can_be_hidden(self) -> None:
        calls = self._draw(
            _tracked_object(current_estimated_speed=2.5),
            draw_options={"speed": 0},
        )

        self.assertEqual(calls[0].args[6], "90% 3600")

    def test_area_label_is_shown_by_default_and_when_enabled(self) -> None:
        obj = _tracked_object()

        default_calls = self._draw(obj)
        enabled_calls = self._draw(obj, draw_options={"area": 1})

        self.assertEqual(default_calls[0].args[6], "90% 3600")
        self.assertEqual(enabled_calls[0].args[6], "90% 3600")

    def test_area_label_can_be_hidden(self) -> None:
        speed_calls = self._draw(
            _tracked_object(current_estimated_speed=2.5),
            draw_options={"area": 0},
        )
        hidden_calls = self._draw(
            _tracked_object(current_estimated_speed=2.5),
            draw_options={"area": 0, "speed": 0},
        )

        self.assertEqual(speed_calls[0].args[6], "90% 2.5")
        self.assertEqual(hidden_calls[0].args[6], "90%")

    def test_attribute_area_can_be_hidden(self) -> None:
        obj = _tracked_object(
            current_attributes=[
                {
                    "box": [30, 30, 50, 50],
                    "label": "face",
                    "score": 0.8,
                }
            ]
        )

        default_calls = self._draw(obj)
        hidden_calls = self._draw(obj, draw_options={"area": 0})

        self.assertEqual(default_calls[1].args[6], "80% 400")
        self.assertEqual(hidden_calls[1].args[6], "80%")

    def test_ptz_autotrack_box_is_at_most_two_pixels(self) -> None:
        calls = self._draw(_tracked_object(), ptz=True)

        self.assertLessEqual(calls[0].kwargs["thickness"], 2)
        self.assert_crisp_box_with_smooth_label(calls[0])

    def test_attribute_boxes_inherit_thin_antialiased_style(self) -> None:
        calls = self._draw(
            _tracked_object(
                current_attributes=[
                    {
                        "box": [30, 30, 50, 50],
                        "label": "face",
                        "score": 0.8,
                    }
                ]
            )
        )

        attribute_call = calls[1]
        self.assertEqual(attribute_call.kwargs["thickness"], 1)
        self.assert_crisp_box_with_smooth_label(attribute_call)

    def test_target_and_attribute_labels_share_one_layout_per_frame(self) -> None:
        state = _state(
            {
                "1": _tracked_object(
                    obj_id="1",
                    current_attributes=[
                        {"box": [30, 30, 50, 50], "label": "face", "score": 0.8},
                        {"box": [40, 40, 60, 60], "label": "plate", "score": 0.7},
                    ],
                ),
                "2": _tracked_object(
                    obj_id="2",
                    box=[100, 100, 150, 140],
                ),
            }
        )
        with patch("myVision.camera.state.draw_box_with_label") as draw:
            state.get_current_frame({"bounding_boxes": 1})

        calls = draw.call_args_list
        self.assertEqual(len(calls), 4)
        layouts = [call.kwargs["label_layout"] for call in calls]
        self.assertTrue(all(isinstance(layout, LabelLayout) for layout in layouts))
        self.assertTrue(all(layout is layouts[0] for layout in layouts))
        self.assertEqual(
            [call.args[5] for call in calls],
            ["person", "face", "plate", "person"],
        )

        with patch("myVision.camera.state.draw_box_with_label") as second_draw:
            state.get_current_frame({"bounding_boxes": 1})

        second_layout = second_draw.call_args_list[0].kwargs["label_layout"]
        self.assertIsNot(second_layout, layouts[0])

    def test_non_debug_frame_does_not_use_label_layout(self) -> None:
        plain = _state().get_current_frame({})
        state = _state({"1": _tracked_object()})
        with patch("myVision.camera.state.draw_box_with_label") as draw:
            frame = state.get_current_frame({})

        draw.assert_not_called()
        np.testing.assert_array_equal(frame, plain)

    def test_bounding_box_order_is_deterministic_across_dict_orders(self) -> None:
        person = _tracked_object(
            obj_id="person",
            label="person",
            box=[10, 20, 50, 60],
        )
        car = _tracked_object(
            obj_id="car",
            label="car",
            box=[120, 80, 160, 120],
        )
        state_forward = _state({"person": person, "car": car})
        state_reverse = _state({"car": car, "person": person})

        with patch("myVision.camera.state.draw_box_with_label") as draw:
            state_forward.get_current_frame({"bounding_boxes": 1})
        forward_boxes = [call.args[1:5] for call in draw.call_args_list]

        with patch("myVision.camera.state.draw_box_with_label") as draw:
            state_reverse.get_current_frame({"bounding_boxes": 1})
        reverse_boxes = [call.args[1:5] for call in draw.call_args_list]

        self.assertEqual(
            forward_boxes,
            [(10, 20, 50, 60), (120, 80, 160, 120)],
        )
        self.assertEqual(reverse_boxes, forward_boxes)
        np.testing.assert_array_equal(
            state_forward.get_current_frame({"bounding_boxes": 1}),
            state_reverse.get_current_frame({"bounding_boxes": 1}),
        )

    def test_equal_boxes_order_by_target_id(self) -> None:
        state = _state(
            {
                "b": _tracked_object(
                    obj_id="b",
                    label="car",
                    box=[20, 20, 80, 80],
                ),
                "a": _tracked_object(
                    obj_id="a",
                    label="person",
                    box=[20, 20, 80, 80],
                ),
            }
        )
        with patch("myVision.camera.state.draw_box_with_label") as draw:
            state.get_current_frame({"bounding_boxes": 1})

        self.assertEqual(
            [call.args[5] for call in draw.call_args_list],
            ["person", "car"],
        )


class TestOtherDebugOverlays(unittest.TestCase):
    def test_motion_boxes_use_one_pixel_crisp_outline(self) -> None:
        state = _state(motion_boxes=[(5, 5, 25, 25)])
        with patch("myVision.camera.state.cv2.rectangle") as draw:
            state.get_current_frame({"motion_boxes": 1})

        draw.assert_called_once()
        self.assertEqual(draw.call_args.args[4], 1)
        self.assertEqual(draw.call_args.kwargs["lineType"], cv2.LINE_8)

    def test_regions_use_one_pixel_crisp_outline(self) -> None:
        state = _state(regions=[(5, 5, 25, 25)])
        with patch("myVision.camera.state.cv2.rectangle") as draw:
            state.get_current_frame({"regions": 1})

        draw.assert_called_once()
        self.assertEqual(draw.call_args.args[4], 1)
        self.assertEqual(draw.call_args.kwargs["lineType"], cv2.LINE_8)

    def test_paths_use_small_dots_and_thin_lines(self) -> None:
        state = _state(
            {
                "1": _tracked_object(
                    path_data=[[(0.1, 0.2)], [(0.2, 0.3)]],
                )
            }
        )
        with (
            patch("myVision.camera.state.cv2.circle") as dot,
            patch("myVision.camera.state.cv2.line") as segment,
        ):
            state.get_current_frame({"paths": 1})

        self.assertEqual(dot.call_count, 2)
        for call in dot.call_args_list:
            self.assertEqual(call.args[2], 3)
        self.assertEqual(segment.call_count, 2)
        for call in segment.call_args_list:
            self.assertEqual(call.args[4], 1)
            self.assertEqual(call.kwargs["lineType"], cv2.LINE_AA)

    def test_flow_lines_use_thin_strokes(self) -> None:
        state = _state(flow_lines=[_flow_line()])
        with (
            patch("myVision.camera.state.cv2.line") as line,
            patch("myVision.camera.state.cv2.circle") as dot,
            patch("myVision.camera.state.cv2.arrowedLine") as arrow,
            patch("myVision.camera.state.cv2.putText") as text,
        ):
            state.get_current_frame({"flow": 1})

        line.assert_called_once()
        self.assertEqual(line.call_args.args[4], 1)
        self.assertEqual(line.call_args.kwargs["lineType"], cv2.LINE_AA)
        self.assertEqual(line.call_args.args[3], FLOW_LINE_COLOR)

        self.assertEqual(dot.call_count, 2)
        for call in dot.call_args_list:
            self.assertEqual(call.args[2], 3)

        arrow.assert_called_once()
        self.assertEqual(arrow.call_args.args[4], 1)
        self.assertEqual(arrow.call_args.args[5], cv2.LINE_AA)
        self.assertEqual(arrow.call_args.kwargs["tipLength"], 0.3)

        self.assertEqual(text.call_count, 2)
        self.assertEqual(text.call_args_list[0].args[6], 3)
        self.assertEqual(text.call_args_list[1].args[6], 1)

    def test_ptz_zoom_guide_uses_one_pixel(self) -> None:
        state = _state(
            {"1": _tracked_object()},
            ptz=True,
            zooming=ZoomingModeEnum.absolute,
        )
        with (
            patch("myVision.camera.state.draw_box_with_label"),
            patch("myVision.camera.state.cv2.rectangle") as draw,
        ):
            state.get_current_frame({"bounding_boxes": 1})

        draw.assert_called_once()
        self.assertEqual(draw.call_args.args[4], 1)
        self.assertEqual(draw.call_args.kwargs["lineType"], cv2.LINE_AA)


class TestDebugZoneDrawing(unittest.TestCase):
    def _draw(self, zones: dict, current_zones: list[str]):
        state = _state(
            {"1": _tracked_object(current_zones=current_zones)},
            zones=zones,
        )
        with patch("myVision.camera.state.cv2.drawContours") as draw:
            state.get_current_frame({"zones": 1})
        return draw

    def _zone(self, enabled: bool = True) -> SimpleNamespace:
        return SimpleNamespace(
            enabled=enabled,
            contour=np.array([[10, 10], [100, 10], [100, 100], [10, 100]]),
            color=(255, 0, 0),
        )

    def test_unoccupied_zone_uses_one_pixel_and_antialiasing(self) -> None:
        draw = self._draw({"yard": self._zone()}, [])

        draw.assert_called_once()
        self.assertEqual(draw.call_args.args[4], 1)
        self.assertEqual(draw.call_args.kwargs["lineType"], cv2.LINE_AA)

    def test_occupied_zone_stays_one_pixel(self) -> None:
        draw = self._draw({"yard": self._zone()}, ["yard"])

        draw.assert_called_once()
        self.assertEqual(draw.call_args.args[4], 1)
        self.assertEqual(draw.call_args.kwargs["lineType"], cv2.LINE_AA)

    def test_disabled_zone_is_not_drawn(self) -> None:
        draw = self._draw({"yard": self._zone(enabled=False)}, [])

        draw.assert_not_called()


if __name__ == "__main__":
    unittest.main()
