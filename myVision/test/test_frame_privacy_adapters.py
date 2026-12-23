"""Tests for the frame privacy output surface adapters, products and status."""

import json
import logging
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from myVision.camera.state import CameraState
from myVision.config.frame_privacy import (
    DETECTION_INPUT_SURFACE,
    FRAME_PRIVACY_SURFACES,
    VISION_MODEL_SURFACE,
    FramePrivacySettings,
    NoRegionFallbackEnum,
    RegionModeEnum,
)
from myVision.data_processing.post.object_descriptions import ObjectDescriptionProcessor
from myVision.data_processing.post.review_descriptions import ReviewDescriptionProcessor
from myVision.frame_privacy import adapters as adapters_module
from myVision.frame_privacy import stage as stage_module
from myVision.frame_privacy import status as status_module
from myVision.frame_privacy.adapters import (
    SurfaceRequest,
    apply_transform,
    mark_untransformable,
    report_whole_frame_product,
    transform_bgr,
    transform_encoded_for_model,
    transform_frame_for_model,
    transform_yuv,
)
from myVision.frame_privacy.ffmpeg import (
    TRANSFORM_ENCODE_ARGS,
    add_whole_frame_filter,
    record_output_args,
    resolve_whole_frame_filter,
)
from myVision.frame_privacy.stage import FramePrivacyStage, SurfaceState
from myVision.frame_privacy.status import (
    NOTICE_UNTRANSFORMABLE,
    build_status_payload,
    clear_stats_channel,
    get_store,
    install_camera_channel,
    install_stats_channel,
    report_status,
    sanitize_reason,
)
from myVision.record.export import RecordingExporter, StreamRun


class StubCamera:
    """The camera surface the adapters read."""

    def __init__(self, name="front", settings=None, live_streams=None, track=None):
        self.name = name
        self._settings = settings if settings is not None else _settings()
        self.live = SimpleNamespace(streams=live_streams or {})
        self.objects = SimpleNamespace(
            track=list(track) if track is not None else ["person"]
        )
        self.ffmpeg = SimpleNamespace(
            inputs=[SimpleNamespace(path="rtsp://user:s3cr3t@10.0.0.1:554/video")]
        )

    def get_frame_privacy(self) -> FramePrivacySettings:
        return self._settings


class StubConfig:
    def __init__(self, cameras):
        self.cameras = cameras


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


def _frame(height=48, width=64, value=255):
    return np.full((height, width, 3), value, dtype=np.uint8)


def _noisy_frame(height=48, width=64):
    generator = np.random.default_rng(11)
    return generator.integers(0, 255, (height, width, 3), dtype=np.uint8)


def _yuv_frame(height=48, width=64, value=128):
    return np.full((height * 3 // 2, width), value, dtype=np.uint8)


def _encoded(frame):
    return cv2.imencode(".jpg", frame)[1].tobytes()


def _exporter(camera):
    """Return an exporter that never touches the clip directories on disk."""
    exporter = object.__new__(RecordingExporter)
    exporter.camera = camera.name
    exporter.export_id = "export_1"
    exporter.config = SimpleNamespace(
        cameras={camera.name: camera},
        ffmpeg=SimpleNamespace(ffmpeg_path="ffmpeg"),
        networking=SimpleNamespace(listen=SimpleNamespace(internal=5000)),
    )

    return exporter


class FramePrivacyAdapterTestCase(unittest.TestCase):
    def setUp(self):
        adapters_module._registry.clear()
        get_store().clear()
        clear_stats_channel()
        self.notices = []

        raise_patch = patch(
            "myVision.frame_privacy.status.raise_notice",
            side_effect=lambda kind, **kwargs: self.notices.append((kind, kwargs)),
        )
        resolve_patch = patch("myVision.frame_privacy.status.resolve_notice")
        raise_patch.start()
        resolve_patch.start()
        self.addCleanup(raise_patch.stop)
        self.addCleanup(resolve_patch.stop)
        self.addCleanup(clear_stats_channel)
        self.addCleanup(get_store().clear)
        self.addCleanup(adapters_module._registry.clear)


class TestPreviewAdapter(FramePrivacyAdapterTestCase):
    """The preview transform runs before any overlay, crop or scale."""

    def test_a_selected_surface_shows_the_transformed_frame(self):
        camera = StubCamera()
        frame = _noisy_frame()
        result = apply_transform(camera, SurfaceRequest("preview", "jsmpeg"), frame)

        self.assertIsNotNone(result)
        self.assertTrue(result.applied)
        self.assertTrue(np.all(result.frame == 0))

    def test_an_unselected_surface_stays_exactly_as_today(self):
        camera = StubCamera(
            settings=_settings(
                surfaces={name: False for name in FRAME_PRIVACY_SURFACES}
            )
        )
        frame = _noisy_frame()

        self.assertIsNone(
            apply_transform(camera, SurfaceRequest("preview", "jsmpeg"), frame)
        )
        self.assertIs(
            transform_bgr(camera, SurfaceRequest("preview", "jsmpeg"), frame), frame
        )

    def test_a_single_frame_endpoint_always_transforms(self):
        camera = StubCamera()
        request = SurfaceRequest("preview", "latest_frame", on_demand=True)
        first = apply_transform(camera, request, _noisy_frame())
        second = apply_transform(camera, request, _noisy_frame())

        self.assertTrue(first.applied)
        self.assertTrue(second.applied)
        self.assertFalse(second.reused)

    def test_a_yuv_frame_is_transformed_for_the_output_process(self):
        camera = StubCamera()
        frame = _yuv_frame()
        output = transform_yuv(camera, SurfaceRequest("preview", "jsmpeg"), frame)

        self.assertIsNot(output, frame)
        self.assertEqual(output.shape, frame.shape)

    def test_an_unselected_yuv_frame_is_handed_back_untouched(self):
        camera = StubCamera(
            settings=_settings(
                surfaces={name: False for name in FRAME_PRIVACY_SURFACES}
            )
        )
        frame = _yuv_frame()

        self.assertIs(
            transform_yuv(camera, SurfaceRequest("preview", "jsmpeg"), frame), frame
        )

    def test_the_overlay_is_drawn_after_the_transform_and_stays_readable(self):
        state = object.__new__(CameraState)
        state.current_frame_lock = threading.Lock()
        state._current_frame = _yuv_frame()
        state.current_frame_time = 100.0
        state.tracked_objects = {}
        state.motion_boxes = []
        state.regions = [(10, 10, 20, 20)]
        state.camera_config = StubCamera()

        frame = state.get_current_frame(
            {"regions": True}, SurfaceRequest("preview", "jsmpeg")
        )

        # the frame itself is transformed
        self.assertTrue(np.all(frame[:8, :8] == 0))
        # and the overlay drawn afterwards is not transformed away
        self.assertTrue(np.any(np.all(frame[10:21, 10:21] == (0, 255, 0), axis=-1)))


class TestModelInputAdapter(FramePrivacyAdapterTestCase):
    """An image handed to a vision model is transformed or not sent at all."""

    def test_a_selected_surface_hands_the_model_transformed_pixels(self):
        camera = StubCamera()
        frame = _noisy_frame()
        output = transform_frame_for_model(camera, "review_description", frame)

        self.assertIsNotNone(output)
        self.assertTrue(np.all(output == 0))

    def test_encoded_images_are_transformed(self):
        camera = StubCamera()
        output = transform_encoded_for_model(
            camera, "object_description", _encoded(_noisy_frame())
        )

        self.assertIsNotNone(output)
        decoded = cv2.imdecode(np.frombuffer(output, np.uint8), cv2.IMREAD_COLOR)
        self.assertLess(int(decoded.max()), 4)

    def test_an_image_that_could_not_be_transformed_is_never_sent(self):
        camera = StubCamera(settings=_settings(kind="depth_map"))

        self.assertIsNone(
            transform_frame_for_model(camera, "review_description", _frame())
        )
        self.assertIsNone(
            transform_encoded_for_model(
                camera, "review_description", _encoded(_frame())
            )
        )

    def test_an_image_that_cannot_be_decoded_is_never_sent(self):
        camera = StubCamera()

        self.assertIsNone(transform_encoded_for_model(camera, "chat", b"not an image"))

    def test_an_unselected_surface_sends_the_image_unchanged(self):
        surfaces = {name: True for name in FRAME_PRIVACY_SURFACES}
        surfaces[VISION_MODEL_SURFACE] = False
        camera = StubCamera(settings=_settings(surfaces=surfaces))
        data = _encoded(_noisy_frame())
        frame = _noisy_frame()

        self.assertIs(transform_encoded_for_model(camera, "chat", data), data)
        self.assertIs(transform_frame_for_model(camera, "chat", frame), frame)

    def test_the_object_description_choke_point_drops_untransformable_images(self):
        processor = SimpleNamespace(
            config=SimpleNamespace(
                cameras={"front": StubCamera(settings=_settings(kind="depth_map"))}
            )
        )
        images = [_encoded(_noisy_frame()), _encoded(_noisy_frame())]

        kept = ObjectDescriptionProcessor._model_images(processor, "front", images)

        self.assertEqual(kept, [])

    def test_the_object_description_choke_point_keeps_transformed_images(self):
        processor = SimpleNamespace(
            config=SimpleNamespace(cameras={"front": StubCamera()})
        )
        images = [_encoded(_noisy_frame())]

        kept = ObjectDescriptionProcessor._model_images(processor, "front", images)

        self.assertEqual(len(kept), 1)
        self.assertNotEqual(kept[0], images[0])

    def test_a_review_frame_of_an_unknown_camera_is_never_sent(self):
        processor = SimpleNamespace(config=SimpleNamespace(cameras={}))

        self.assertIsNone(
            ReviewDescriptionProcessor._model_frame(
                processor, "front", "review_fast_triage", _frame()
            )
        )
        self.assertIsNone(
            ReviewDescriptionProcessor._model_image(
                processor, "front", "review_description", _encoded(_frame())
            )
        )


class TestWholeFrameProducts(FramePrivacyAdapterTestCase):
    """Export and record products are transformed by a filter in the command."""

    def test_the_export_command_filters_before_the_existing_chain(self):
        command = [
            "ffmpeg",
            "-c:v",
            "h264_cuvid",
            "-i",
            "in.mp4",
            "-vf",
            "scale=1280:-1",
            "-c:a",
            "copy",
            "out.mp4",
        ]
        result = add_whole_frame_filter(command, "gblur=sigma=5")

        # the input options, including a decoder flag, are untouched
        self.assertEqual(result[:4], command[:4])
        self.assertEqual(result[result.index("-vf") + 1], "gblur=sigma=5,scale=1280:-1")
        self.assertEqual(result[-1], "out.mp4")
        self.assertEqual(result[result.index("-c:v", 4) + 1], "libx264")

    def test_a_copied_video_is_encoded_again(self):
        result = add_whole_frame_filter(
            ["ffmpeg", "-i", "in.mp4", "-c", "copy", "out.mp4"], "gblur=sigma=5"
        )

        self.assertEqual(result[result.index("-c:a") + 1], "copy")
        self.assertIn("gblur=sigma=5", result)
        for arg in TRANSFORM_ENCODE_ARGS:
            self.assertIn(arg, result)

    def test_a_command_that_names_a_video_codec_keeps_it(self):
        result = add_whole_frame_filter(
            ["ffmpeg", "-i", "in.mp4", "-c:v", "libx265", "out.mp4"], "gblur=sigma=5"
        )

        self.assertEqual(result.count("-c:v"), 1)
        self.assertEqual(result[result.index("-c:v") + 1], "libx265")

    def test_the_record_output_args_filter_and_encode(self):
        record_args = [
            "-f",
            "segment",
            "-segment_time",
            "10",
            "-reset_timestamps",
            "1",
            "-c",
            "copy",
            "-an",
        ]
        result = record_output_args(record_args, "gblur=sigma=5")

        self.assertEqual(result[result.index("-vf") + 1], "gblur=sigma=5")
        self.assertEqual(result[result.index("-c:a") + 1], "copy")
        self.assertIn("-an", result)
        self.assertEqual(
            result[-len(TRANSFORM_ENCODE_ARGS) :], list(TRANSFORM_ENCODE_ARGS)
        )

    def test_a_kind_without_a_filter_cannot_transform_a_product(self):
        filter_expr, reason = resolve_whole_frame_filter(_settings(kind="depth_map"))

        self.assertIsNone(filter_expr)
        self.assertIn("depth model", reason)

    def test_a_region_mode_without_detections_follows_the_fallback(self):
        untransformed = _settings(
            region_mode=RegionModeEnum.detections,
            no_region_fallback=NoRegionFallbackEnum.untransformed,
        )
        filter_expr, reason = resolve_whole_frame_filter(untransformed)

        self.assertIsNone(filter_expr)
        self.assertIn("no per frame detections", reason)

        full_frame = _settings(region_mode=RegionModeEnum.detections)
        filter_expr, reason = resolve_whole_frame_filter(full_frame)

        self.assertIsNotNone(filter_expr)
        self.assertIsNone(reason)

    def test_a_product_reports_what_it_actually_applied(self):
        camera = StubCamera()
        report_whole_frame_product(camera, "export", "clip")
        entry = get_store().entries("front")[0]

        self.assertEqual(entry["state"], "applied")
        self.assertTrue(entry["transformed"])
        self.assertEqual(entry["scope"], "full_frame")

    def test_a_product_that_cannot_be_transformed_is_never_claimed(self):
        camera = StubCamera(settings=_settings(kind="depth_map"))
        report_whole_frame_product(camera, "export", "clip")
        entry = get_store().entries("front")[0]

        self.assertEqual(entry["state"], "untransformable")
        self.assertFalse(entry["transformed"])
        self.assertEqual(self.notices[0][0], NOTICE_UNTRANSFORMABLE)

    def test_an_export_clip_serves_export_and_share(self):
        exporter = object.__new__(RecordingExporter)
        exporter.camera = "front"
        exporter.export_id = "export_1"
        exporter.config = SimpleNamespace(
            cameras={"front": StubCamera()},
            ffmpeg=SimpleNamespace(ffmpeg_path="ffmpeg"),
            networking=SimpleNamespace(listen=SimpleNamespace(internal=5000)),
        )

        self.assertEqual(exporter._clip_surfaces(), ["export", "share"])

        exporter._report_clip_result(True)
        reported = {
            (entry["surface"], entry["component"]): entry["state"]
            for entry in get_store().entries("front")
        }

        self.assertEqual(reported[("export", "clip")], "applied")
        self.assertEqual(reported[("share", "clip")], "applied")

    def test_existing_recordings_are_only_read_and_staged_raw(self):
        exporter = object.__new__(RecordingExporter)
        exporter.camera = "front"
        exporter.export_id = "export_1"
        exporter.config = SimpleNamespace(
            cameras={"front": StubCamera()},
            ffmpeg=SimpleNamespace(ffmpeg_path="ffmpeg"),
            networking=SimpleNamespace(listen=SimpleNamespace(internal=5000)),
        )

        run = StreamRun(
            stream_type="main", start_time=0.0, end_time=10.0, sample_path="segment.mp4"
        )
        staged = exporter._stage_run_command(run, "staged.mp4", None, True)

        # a staged run is a stream copy of the recording, with no transform
        self.assertIn("copy", staged)
        self.assertNotIn("-vf", staged)
        self.assertFalse(any("drawbox" in arg or "gblur" in arg for arg in staged))

        # only the product this export writes is transformed
        final = exporter._with_clip_transform(
            ["ffmpeg", "-hide_banner", "-i", "in.mp4", "-c", "copy", "out.mp4"]
        )
        self.assertTrue(any("drawbox" in arg for arg in final))

    def test_an_export_thumbnail_is_transformed_in_the_process(self):
        exporter = _exporter(StubCamera())

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "thumbnail.jpg")
            cv2.imwrite(path, _noisy_frame())
            exporter._transform_image_product(path)
            written = cv2.imread(path)

        self.assertIsNotNone(written)
        self.assertLess(int(written.max()), 4)

        reported = {
            (entry["surface"], entry["component"]): entry["state"]
            for entry in get_store().entries("front")
        }
        self.assertEqual(reported[("export", "thumbnail")], "applied")
        self.assertEqual(reported[("share", "thumbnail")], "applied")

    def test_a_thumbnail_that_cannot_be_transformed_is_left_in_place(self):
        exporter = _exporter(StubCamera(settings=_settings(kind="depth_map")))

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "thumbnail.jpg")
            cv2.imwrite(path, _noisy_frame())
            before = cv2.imread(path)
            exporter._transform_image_product(path)
            after = cv2.imread(path)

            # the file this export already wrote stays exactly as it was
            self.assertTrue(np.array_equal(after, before))
            self.assertEqual(os.listdir(directory), ["thumbnail.jpg"])

        reported = {
            (entry["surface"], entry["component"]): entry["state"]
            for entry in get_store().entries("front")
        }
        self.assertEqual(reported[("export", "thumbnail")], "degraded")
        self.assertFalse(
            next(
                entry
                for entry in get_store().entries("front")
                if entry["component"] == "thumbnail"
            )["transformed"]
        )


class TestDetectionAndRecordingDefaults(FramePrivacyAdapterTestCase):
    """Detection input and recordings keep their pixels unless selected."""

    def test_detection_input_is_untouched_by_default(self):
        camera = StubCamera()
        frame = _yuv_frame()

        self.assertIs(
            transform_yuv(
                camera,
                SurfaceRequest(DETECTION_INPUT_SURFACE, "motion_and_objects"),
                frame,
            ),
            frame,
        )

    def test_detection_input_is_transformed_only_when_the_switch_is_on(self):
        camera = StubCamera(settings=_settings(extend_to_detection=True))
        frame = _yuv_frame()
        output = transform_yuv(
            camera, SurfaceRequest(DETECTION_INPUT_SURFACE, "motion_and_objects"), frame
        )

        self.assertIsNot(output, frame)
        self.assertEqual(output.shape, frame.shape)

    def test_a_failing_preview_transform_never_touches_detection(self):
        camera = StubCamera(settings=_settings(kind="depth_map"))
        frame = _yuv_frame()

        preview = apply_transform(
            camera, SurfaceRequest("preview", "jsmpeg"), _noisy_frame()
        )

        self.assertFalse(preview.applied)
        self.assertIs(
            transform_yuv(
                camera,
                SurfaceRequest(DETECTION_INPUT_SURFACE, "motion_and_objects"),
                frame,
            ),
            frame,
        )

    def test_a_new_recording_is_only_filtered_when_the_switch_is_on(self):
        plain = StubCamera().get_frame_privacy()
        recording = StubCamera(
            settings=_settings(extend_to_recording=True)
        ).get_frame_privacy()

        self.assertFalse(plain.records_transformed())
        self.assertTrue(recording.records_transformed())
        self.assertIsNotNone(resolve_whole_frame_filter(recording)[0])

    def test_a_failing_detection_transform_hands_back_the_original_frame(self):
        camera = StubCamera(
            settings=_settings(extend_to_detection=True, kind="depth_map")
        )
        frame = _yuv_frame()

        # detection keeps running on the frame it already had, at its own rate
        output = transform_yuv(
            camera, SurfaceRequest(DETECTION_INPUT_SURFACE, "motion_and_objects"), frame
        )

        self.assertIs(output, frame)

        entry = get_store().entries("front")[0]
        self.assertEqual(entry["surface"], DETECTION_INPUT_SURFACE)
        self.assertFalse(entry["transformed"])

    def test_a_failing_recording_transform_never_produces_a_filter(self):
        settings = _settings(extend_to_recording=True, kind="depth_map")
        filter_expr, reason = resolve_whole_frame_filter(settings)

        # nothing is added to the record command, so recording keeps a copy
        self.assertIsNone(filter_expr)
        self.assertIn("depth model", reason)


class TestUntransformableSurfaces(FramePrivacyAdapterTestCase):
    """A path that never passes the stage is marked, never claimed."""

    def test_the_restream_is_marked_untransformable(self):
        camera = StubCamera(live_streams={"front": "rtsp://10.0.0.1:554/video"})
        payload = build_status_payload(StubConfig({"front": camera}))
        components = {
            entry["component"]: entry
            for entry in payload["cameras"]["front"]["surfaces"]["preview"][
                "components"
            ]
        }

        self.assertIn("go2rtc_restream", components)
        self.assertEqual(components["go2rtc_restream"]["state"], "untransformable")
        self.assertFalse(components["go2rtc_restream"]["transformed"])
        self.assertFalse(
            payload["cameras"]["front"]["surfaces"]["preview"]["transformed"]
        )

    def test_a_restream_that_is_not_configured_is_not_listed(self):
        payload = build_status_payload(StubConfig({"front": StubCamera()}))
        components = payload["cameras"]["front"]["surfaces"]["preview"]["components"]

        self.assertEqual(components, [])

    def test_a_share_link_is_marked_untransformable(self):
        payload = build_status_payload(StubConfig({"front": StubCamera()}))
        share = payload["cameras"]["front"]["surfaces"]["share"]

        self.assertEqual(share["components"][0]["component"], "shared_link")
        self.assertEqual(share["components"][0]["state"], "untransformable")
        self.assertFalse(share["transformed"])

    def test_a_surface_that_is_not_selected_is_not_claimed(self):
        surfaces = {name: True for name in FRAME_PRIVACY_SURFACES}
        surfaces["share"] = False
        camera = StubCamera(settings=_settings(surfaces=surfaces))
        payload = build_status_payload(StubConfig({"front": camera}))
        share = payload["cameras"]["front"]["surfaces"]["share"]

        self.assertFalse(share["selected"])
        self.assertFalse(share["active"])
        self.assertEqual(share["state"], "off")
        self.assertFalse(share["transformed"])
        self.assertEqual(share["components"], [])

    def test_marking_a_component_untransformable_records_the_reason(self):
        camera = StubCamera()
        mark_untransformable(camera, "preview", "go2rtc_restream", "not in process")
        entry = get_store().entries("front")[0]

        self.assertEqual(entry["state"], SurfaceState.untransformable.value)
        self.assertFalse(entry["transformed"])
        self.assertEqual(entry["reason"], "not in process")

    def test_the_paths_that_never_pass_the_stage_are_always_listed(self):
        payload = build_status_payload(StubConfig({"front": StubCamera()}))

        self.assertEqual(
            [entry["path"] for entry in payload["untransformable_paths"]],
            [
                "birdseye_latest_frame",
                "preview_recorder",
                "event_thumbnail",
                "review_thumbnail",
                "recordings_snapshot",
            ],
        )

        for entry in payload["untransformable_paths"]:
            self.assertTrue(entry["reason"])
            # a reason never names a location on the host
            self.assertNotIn("/", entry["reason"])

    def test_the_paths_are_listed_even_without_a_camera(self):
        payload = build_status_payload(StubConfig({}))

        self.assertEqual(payload["cameras"], {})
        self.assertEqual(len(payload["untransformable_paths"]), 5)

    def test_the_paths_do_not_depend_on_the_selected_surfaces(self):
        camera = StubCamera(
            settings=_settings(
                surfaces={name: False for name in FRAME_PRIVACY_SURFACES}
            )
        )
        payload = build_status_payload(StubConfig({"front": camera}))

        self.assertEqual(len(payload["untransformable_paths"]), 5)
        # a surface that is not selected still lists no component of its own
        self.assertEqual(
            payload["cameras"]["front"]["surfaces"]["preview"]["components"], []
        )


class TestStatusChannel(FramePrivacyAdapterTestCase):
    """Reports travel through the existing stats channel, as a snapshot."""

    def test_a_report_reaches_the_existing_camera_metrics(self):
        metrics = {"front": SimpleNamespace(frame_privacy={})}
        install_stats_channel(metrics)

        report_status(
            {
                "camera": "front",
                "surface": "preview",
                "component": "jsmpeg",
                "state": "applied",
                "transformed": True,
                "scope": "full_frame",
                "kind": "silhouette",
                "transformed_frames": 3,
            }
        )

        self.assertIn("preview|jsmpeg", metrics["front"].frame_privacy)
        self.assertEqual(
            metrics["front"].frame_privacy["preview|jsmpeg"]["transformed_frames"], 3
        )

    def test_a_camera_process_writes_into_its_own_metrics(self):
        metrics = SimpleNamespace(frame_privacy={})
        install_camera_channel("front", metrics)

        report_status(
            {
                "camera": "front",
                "surface": "export",
                "component": "clip",
                "state": "applied",
                "transformed": True,
            }
        )

        self.assertIn("export|clip", metrics.frame_privacy)

    def test_the_status_payload_reads_a_snapshot_of_the_channel(self):
        camera = StubCamera()
        metrics = {
            "front": SimpleNamespace(
                frame_privacy={
                    "preview|jsmpeg": {
                        "camera": "front",
                        "surface": "preview",
                        "component": "jsmpeg",
                        "state": "degraded",
                        "transformed": False,
                        "reason": "the transform failed",
                        "transformed_frames": 2,
                    }
                }
            )
        }

        payload = build_status_payload(StubConfig({"front": camera}), metrics)
        preview = payload["cameras"]["front"]["surfaces"]["preview"]

        self.assertEqual(preview["state"], "degraded")
        self.assertFalse(preview["transformed"])
        self.assertEqual(preview["components"][0]["reason"], "the transform failed")
        self.assertEqual(preview["components"][0]["transformed_frames"], 2)

    def test_no_separate_status_channel_is_added(self):
        for module in (adapters_module, stage_module, status_module):
            with self.subTest(module=module.__name__):
                with open(module.__file__, encoding="utf-8") as handle:
                    source = handle.read()

                self.assertNotIn("InterProcessRequestor", source)
                self.assertNotIn("WebSocket", source)

    def test_a_report_without_a_component_is_ignored(self):
        report_status({"camera": "front", "surface": "preview"})

        self.assertEqual(get_store().entries(), [])


class TestSensitiveData(FramePrivacyAdapterTestCase):
    """Neither the payload nor a notice carries a credential or a host path."""

    def test_a_reason_never_carries_an_absolute_path(self):
        reason = sanitize_reason("could not write /media/frigate/clips/front.jpg")

        self.assertNotIn("/media/frigate", reason)
        self.assertIn("<path>", reason)
        self.assertIsNone(sanitize_reason(None))
        self.assertIsNone(sanitize_reason("   "))

    def test_the_status_payload_holds_no_credential_and_no_absolute_path(self):
        camera = StubCamera()
        report_status(
            {
                "camera": "front",
                "surface": "preview",
                "component": "jsmpeg",
                "state": "degraded",
                "transformed": False,
                "reason": "failed to read /media/frigate/recordings/front/1.mp4",
                "kind": "silhouette",
            }
        )

        payload = build_status_payload(StubConfig({"front": camera}))
        text = json.dumps(payload)

        self.assertIn("s3cr3t", camera.ffmpeg.inputs[0].path)
        self.assertNotIn("s3cr3t", text)
        self.assertNotIn("/media/frigate", text)
        self.assertIn("<path>", text)

    def test_a_notice_reason_is_sanitized(self):
        camera = StubCamera()
        mark_untransformable(
            camera,
            "preview",
            "go2rtc_restream",
            "failed to read /media/frigate/recordings/front/1.mp4",
        )

        self.assertEqual(self.notices[0][0], NOTICE_UNTRANSFORMABLE)
        self.assertNotIn("/media/frigate", json.dumps(self.notices[0][1]))
        self.assertIn("<path>", self.notices[0][1]["params"]["reason"])

    def test_no_log_record_carries_a_credential_or_an_absolute_path(self):
        camera = StubCamera()
        messages: list[str] = []

        class Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                messages.append(record.getMessage())

        def failing_reporter(entry: dict) -> None:
            raise RuntimeError(
                "report failed for /media/frigate/recordings/front "
                "from rtsp://user:s3cr3t@10.0.0.1:554/video"
            )

        handler = Capture()
        package_logger = logging.getLogger("myVision")
        previous_level = package_logger.level
        package_logger.setLevel(logging.DEBUG)
        package_logger.addHandler(handler)

        try:
            stage = FramePrivacyStage(
                "front",
                "preview",
                "jsmpeg",
                _settings(),
                reporter=failing_reporter,
            )
            stage.apply(_frame())
            mark_untransformable(
                camera,
                "preview",
                "go2rtc_restream",
                "failed to read /media/frigate/recordings/front/1.mp4",
            )
        finally:
            package_logger.removeHandler(handler)
            package_logger.setLevel(previous_level)

        self.assertTrue(messages)

        for message in messages:
            self.assertNotIn("/media/frigate", message)
            self.assertNotIn("s3cr3t", message)


if __name__ == "__main__":
    unittest.main()
