"""Tests for the frame privacy transform stage, kinds, regions and reports."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from myVision.config.frame_privacy import (
    FRAME_PRIVACY_SURFACES,
    FramePrivacySettings,
    NoRegionFallbackEnum,
    RegionModeEnum,
    resolve_frame_privacy,
)
from myVision.frame_privacy.kinds import get_kind, kind_choices, known_kind_names
from myVision.frame_privacy.regions import RegionBox, region_boxes
from myVision.frame_privacy.stage import FramePrivacyStage, SurfaceState
from myVision.frame_privacy.status import NOTICE_DEGRADED, get_store


class FakeClock:
    """A monotonic clock a test moves by hand."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _frame(height: int = 48, width: int = 64, value: int = 255) -> np.ndarray:
    return np.full((height, width, 3), value, dtype=np.uint8)


def _noisy_frame(height: int = 48, width: int = 64) -> np.ndarray:
    generator = np.random.default_rng(7)
    return generator.integers(0, 255, (height, width, 3), dtype=np.uint8)


def _settings(**overrides) -> FramePrivacySettings:
    values = {
        "enabled": True,
        "kind": "silhouette",
        "params": {"opacity": 1.0},
        "surfaces": {name: True for name in FRAME_PRIVACY_SURFACES},
        "max_fps": 10.0,
    }
    values.update(overrides)
    return FramePrivacySettings(**values)


def _stage(settings: FramePrivacySettings | None = None, **kwargs) -> FramePrivacyStage:
    kwargs.setdefault("reporter", lambda entry: None)
    kwargs.setdefault("clock", FakeClock())
    return FramePrivacyStage(
        "front",
        "preview",
        "jsmpeg",
        settings if settings is not None else _settings(),
        **kwargs,
    )


def _stub_kind(apply):
    return SimpleNamespace(
        name="stub",
        apply=apply,
        ffmpeg_filter=None,
        unavailable_reason=None,
    )


class FramePrivacyStageTestCase(unittest.TestCase):
    def setUp(self):
        get_store().clear()
        self.notices = []
        self.resolved = []

        raise_patch = patch(
            "myVision.frame_privacy.status.raise_notice",
            side_effect=lambda kind, **kwargs: self.notices.append((kind, kwargs)),
        )
        resolve_patch = patch(
            "myVision.frame_privacy.status.resolve_notice",
            side_effect=lambda kind, scope=None: self.resolved.append((kind, scope)),
        )
        raise_patch.start()
        resolve_patch.start()
        self.addCleanup(raise_patch.stop)
        self.addCleanup(resolve_patch.stop)
        self.addCleanup(get_store().clear)


class TestStageContract(FramePrivacyStageTestCase):
    """The stage returns the frame to output and whether it was transformed."""

    def test_a_successful_transform_is_applied(self):
        stage = _stage()
        frame = _frame()
        result = stage.apply(frame)

        self.assertTrue(result.applied)
        self.assertEqual(result.state, SurfaceState.applied)
        self.assertEqual(result.scope, "full_frame")
        self.assertIsNone(result.reason)
        self.assertIsNot(result.frame, frame)
        self.assertTrue(np.all(result.frame == 0))

    def test_an_exception_returns_the_untransformed_frame_and_a_reason(self):
        def explode(frame, params):
            raise RuntimeError("boom")

        stage = _stage()
        frame = _frame()

        with patch(
            "myVision.frame_privacy.stage.get_kind", return_value=_stub_kind(explode)
        ):
            result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.degraded)
        self.assertIn("RuntimeError", result.reason)
        self.assertIn("boom", result.reason)

    def test_a_transform_that_overruns_its_budget_is_not_applied(self):
        clock = FakeClock()

        def slow(frame, params):
            clock.advance(1.0)
            return frame

        stage = _stage(clock=clock, time_budget_seconds=0.5)
        frame = _frame()

        with patch(
            "myVision.frame_privacy.stage.get_kind", return_value=_stub_kind(slow)
        ):
            result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.degraded)
        self.assertIn("budget", result.reason)

    def test_an_invalid_result_returns_the_untransformed_frame(self):
        def wrong_shape(frame, params):
            return np.zeros((4, 4, 3), dtype=np.uint8)

        stage = _stage()
        frame = _frame()

        with patch(
            "myVision.frame_privacy.stage.get_kind",
            return_value=_stub_kind(wrong_shape),
        ):
            result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.degraded)
        self.assertIn("invalid frame", result.reason)

    def test_a_surface_that_is_not_selected_never_reaches_a_transform(self):
        settings = _settings(surfaces={name: False for name in FRAME_PRIVACY_SURFACES})
        stage = _stage(settings)
        frame = _frame()
        result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.off)
        self.assertIsNone(result.reason)


class TestKinds(FramePrivacyStageTestCase):
    """The first batch kinds work without loading any extra model."""

    def test_the_three_builtin_kinds_are_available(self):
        frame = _noisy_frame()

        for name in ("blur", "pixelize", "silhouette"):
            with self.subTest(kind=name):
                spec = get_kind(name)

                self.assertIsNotNone(spec)
                self.assertTrue(spec.available)
                self.assertFalse(spec.requires_extra_runtime)
                self.assertIsNotNone(spec.apply)

                output = spec.apply(frame, spec.defaults())

                self.assertEqual(output.shape, frame.shape)
                self.assertEqual(output.dtype, frame.dtype)
                self.assertFalse(np.array_equal(output, frame))

    def test_every_kind_declares_its_parameters(self):
        choices = {choice["name"]: choice for choice in kind_choices()}

        self.assertEqual(set(choices), set(known_kind_names()))
        self.assertTrue(choices["blur"]["params"])
        self.assertIn(
            "strength", [param["name"] for param in choices["blur"]["params"]]
        )

        for param in choices["pixelize"]["params"]:
            self.assertLess(param["minimum"], param["maximum"])
            self.assertTrue(param["integer"])

    def test_an_unregistered_kind_is_rejected(self):
        with self.assertRaises(ValueError) as raised:
            resolve_frame_privacy("front", {"enabled": True, "kind": "invisible"}, None)

        self.assertIn("invisible", str(raised.exception))

        stage = _stage(_settings(kind="invisible"))
        frame = _frame()
        result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertIn("invisible", result.reason)


class TestDepthMapKind(FramePrivacyStageTestCase):
    """Depth map keeps a registration slot without an implementation."""

    def test_depth_map_is_registered_without_an_implementation(self):
        spec = get_kind("depth_map")

        self.assertIsNotNone(spec)
        self.assertFalse(spec.available)
        self.assertIsNone(spec.apply)
        self.assertTrue(spec.requires_extra_runtime)
        self.assertTrue(spec.unavailable_reason)

    def test_a_configured_depth_map_is_accepted_and_reported_as_not_applied(self):
        settings = resolve_frame_privacy(
            "front", {"enabled": True, "kind": "depth_map"}, None
        )
        self.assertEqual(settings.kind, "depth_map")

        stage = _stage(settings)
        frame = _frame()
        result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.degraded)
        self.assertIn("depth model", result.reason)
        self.assertEqual(stage.status()["kind"], "depth_map")

    def test_depth_map_is_not_applied_when_the_transform_is_off(self):
        stage = _stage(_settings(enabled=False, kind="depth_map"))
        frame = _frame()
        result = stage.apply(frame)

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.off)


class TestRegions(FramePrivacyStageTestCase):
    """Regions come from the detections of the frame being output."""

    def test_a_region_of_the_same_frame_is_used(self):
        objects = [
            {
                "label": "person",
                "frame_time": 100.0,
                "box": [10, 10, 20, 20],
                "current_attributes": [{"label": "face", "box": [12, 12, 16, 16]}],
            }
        ]
        regions = region_boxes(objects, 100.0, ("person", "face"), 0, (48, 64))

        self.assertEqual(
            regions, [RegionBox(10, 10, 20, 20), RegionBox(12, 12, 16, 16)]
        )

    def test_a_region_of_another_frame_is_never_applied(self):
        objects = [{"label": "person", "frame_time": 99.0, "box": [10, 10, 20, 20]}]

        self.assertEqual(region_boxes(objects, 100.0, ("person",), 0, (48, 64)), [])
        self.assertEqual(region_boxes(objects, None, ("person",), 0, (48, 64)), [])

    def test_a_box_that_leaves_the_frame_is_clipped(self):
        objects = [{"label": "person", "frame_time": 1.0, "box": [-10, -10, 100, 100]}]
        regions = region_boxes(objects, 1.0, ("person",), 0, (48, 64))

        self.assertEqual(regions, [RegionBox(0, 0, 64, 48)])

    def test_a_degenerate_box_is_dropped(self):
        objects = [
            {"label": "person", "frame_time": 1.0, "box": [10, 10, 10, 20]},
            {"label": "person", "frame_time": 1.0, "box": [70, 70, 80, 80]},
            {"label": "person", "frame_time": 1.0, "box": [1, 2, 3]},
            {"label": "person", "frame_time": 1.0, "box": "nope"},
            {"label": "person", "frame_time": 1.0},
        ]
        regions = region_boxes(objects, 1.0, ("person",), 0, (48, 64))

        self.assertEqual(regions, [])

    def test_padding_grows_a_region_and_categories_select_it(self):
        objects = [
            {"label": "person", "frame_time": 1.0, "box": [10, 10, 20, 20]},
            {"label": "car", "frame_time": 1.0, "box": [30, 30, 40, 40]},
        ]

        self.assertEqual(
            region_boxes(objects, 1.0, ("person",), 5, (48, 64)),
            [RegionBox(5, 5, 25, 25)],
        )
        self.assertEqual(
            region_boxes(objects, 1.0, ("car",), 0, (48, 64)),
            [RegionBox(30, 30, 40, 40)],
        )

    def test_motion_boxes_and_masks_never_become_regions(self):
        objects = [
            {
                "label": "person",
                "frame_time": 1.0,
                "box": [10, 10, 20, 20],
                "motion": [[0, 0, 64, 48]],
                "mask": [[0, 0], [10, 0], [10, 10]],
                "current_attributes": [{"label": "license_plate", "box": [1, 1, 2, 2]}],
            }
        ]
        regions = region_boxes(objects, 1.0, ("person", "face"), 0, (48, 64))

        self.assertEqual(regions, [RegionBox(10, 10, 20, 20)])

    def test_only_the_regions_of_the_frame_are_transformed(self):
        settings = _settings(region_mode=RegionModeEnum.detections)
        stage = _stage(settings)
        frame = _frame()
        result = stage.apply(frame, [RegionBox(10, 10, 20, 20)])

        self.assertTrue(result.applied)
        self.assertEqual(result.scope, "regions")
        self.assertTrue(np.all(result.frame[10:20, 10:20] == 0))
        self.assertTrue(np.all(result.frame[:10, :] == 255))
        self.assertTrue(np.all(result.frame[20:, :] == 255))

    def test_the_default_fallback_transforms_the_whole_frame(self):
        settings = _settings(region_mode=RegionModeEnum.detections)
        stage = _stage(settings)
        frame = _frame()
        result = stage.apply(frame, [])

        self.assertTrue(result.applied)
        self.assertEqual(result.scope, "full_frame")
        self.assertTrue(np.all(result.frame == 0))

    def test_an_explicit_fallback_sends_the_untransformed_frame(self):
        settings = _settings(
            region_mode=RegionModeEnum.detections,
            no_region_fallback=NoRegionFallbackEnum.untransformed,
        )
        stage = _stage(settings)
        frame = _frame()
        result = stage.apply(frame, [])

        self.assertFalse(result.applied)
        self.assertIs(result.frame, frame)
        self.assertEqual(result.state, SurfaceState.degraded)
        self.assertIn("no region", result.reason)


class TestFrameRateCap(FramePrivacyStageTestCase):
    """The cap reuses a transformed frame and never sends an untransformed one."""

    def test_every_frame_is_transformed_while_under_the_cap(self):
        clock = FakeClock()
        stage = _stage(clock=clock)
        frame = _noisy_frame()

        first = stage.apply(frame)
        clock.advance(1.0)
        second = stage.apply(frame)

        self.assertTrue(first.applied)
        self.assertTrue(second.applied)
        self.assertFalse(second.reused)

        status = stage.status()
        self.assertEqual(status["transformed_frames"], 2)
        self.assertEqual(status["reused_frames"], 0)

    def test_over_the_cap_the_last_transformed_frame_is_reused(self):
        clock = FakeClock()
        stage = _stage(clock=clock)
        first = stage.apply(_noisy_frame())
        second = stage.apply(_frame(value=7))

        self.assertTrue(second.applied)
        self.assertTrue(second.reused)
        self.assertIs(second.frame, first.frame)
        self.assertEqual(second.state, SurfaceState.applied)

        status = stage.status()
        self.assertEqual(status["transformed_frames"], 1)
        self.assertEqual(status["reused_frames"], 1)

        clock.advance(1.0)
        self.assertGreater(stage.status()["transform_fps"], 0)

    def test_an_on_demand_frame_is_never_skipped(self):
        clock = FakeClock()
        stage = _stage(clock=clock, on_demand=True)
        frame = _noisy_frame()

        first = stage.apply(frame)
        second = stage.apply(frame)

        self.assertTrue(first.applied)
        self.assertTrue(second.applied)
        self.assertFalse(second.reused)
        self.assertIsNot(second.frame, frame)

        status = stage.status()
        self.assertEqual(status["transformed_frames"], 2)
        self.assertEqual(status["reused_frames"], 0)

    def test_a_failed_transform_leaves_nothing_to_reuse(self):
        clock = FakeClock()
        calls = []

        def failing(frame, params):
            calls.append(frame)
            raise RuntimeError("boom")

        stage = _stage(clock=clock)

        with patch(
            "myVision.frame_privacy.stage.get_kind", return_value=_stub_kind(failing)
        ):
            stage.apply(_frame())

        # the next frame is transformed again instead of reusing a failure
        result = stage.apply(_frame())

        self.assertTrue(result.applied)
        self.assertFalse(result.reused)
        self.assertEqual(len(calls), 1)


class TestDegradedState(FramePrivacyStageTestCase):
    """A failure is readable, is never claimed as transformed and is not retried."""

    def test_the_degraded_state_is_readable_and_never_transformed(self):
        def explode(frame, params):
            raise RuntimeError("boom")

        stage = _stage()

        with patch(
            "myVision.frame_privacy.stage.get_kind", return_value=_stub_kind(explode)
        ):
            stage.apply(_frame())

        status = stage.status()

        self.assertEqual(status["state"], "degraded")
        self.assertFalse(status["transformed"])
        self.assertEqual(status["scope"], "none")
        self.assertIn("boom", status["reason"])

    def test_the_current_frame_is_not_retried(self):
        calls = []

        def failing(frame, params):
            calls.append(frame)
            raise RuntimeError("boom")

        stage = _stage()

        with patch(
            "myVision.frame_privacy.stage.get_kind", return_value=_stub_kind(failing)
        ):
            stage.apply(_frame())

        self.assertEqual(len(calls), 1)

    def test_a_degraded_surface_raises_a_notice_that_recovers(self):
        def explode(frame, params):
            raise RuntimeError("boom")

        stage = _stage()

        with patch(
            "myVision.frame_privacy.stage.get_kind", return_value=_stub_kind(explode)
        ):
            stage.apply(_frame())

        self.assertEqual(len(self.notices), 1)
        kind, kwargs = self.notices[0]
        self.assertEqual(kind, NOTICE_DEGRADED)
        self.assertEqual(kwargs["scope"], "front")
        self.assertEqual(kwargs["params"]["surface"], "preview")
        self.assertEqual(kwargs["params"]["component"], "jsmpeg")

        stage.apply(_frame())

        self.assertEqual(self.resolved, [(NOTICE_DEGRADED, "front")])

    def test_an_untransformable_component_is_reported_once(self):
        stage = _stage()
        stage.mark_untransformable("the path does not pass through frame processing")

        status = stage.status()
        self.assertEqual(status["state"], "untransformable")
        self.assertFalse(status["transformed"])
        self.assertEqual(len(self.notices), 1)


class TestStatusReports(FramePrivacyStageTestCase):
    """Reports go out on a state change, and counters refresh at most every 5s."""

    def test_a_report_is_sent_when_the_state_changes(self):
        reports: list[dict] = []
        clock = FakeClock()
        stage = _stage(reporter=reports.append, clock=clock)

        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["state"], "pending")

        stage.apply(_frame())

        self.assertEqual(len(reports), 2)
        self.assertEqual(reports[-1]["state"], "applied")
        self.assertTrue(reports[-1]["transformed"])

    def test_unchanged_state_does_not_report_every_frame(self):
        reports: list[dict] = []
        clock = FakeClock()
        stage = _stage(reporter=reports.append, clock=clock)

        stage.apply(_frame())
        stage.apply(_frame())

        self.assertEqual(len(reports), 2)

        clock.advance(6.0)
        stage.apply(_frame())

        self.assertEqual(len(reports), 3)
        self.assertEqual(reports[-1]["transformed_frames"], 2)


if __name__ == "__main__":
    unittest.main()
