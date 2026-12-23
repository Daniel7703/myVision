"""Tests for the camera tuning whitelist and validation."""

import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from pydantic import ValidationError

from myVision.api.chat import (
    _execute_apply_camera_trial,
    _execute_end_camera_trial,
    _execute_get_camera_config,
    _execute_get_camera_health,
    _execute_set_camera_state,
    _rollback_trials_for_run,
)
from myVision.config import FrigateConfig
from myVision.config.chat import ChatCameraTuningConfig
from myVision.genai.camera_tuning import (
    TUNABLE_SECTIONS,
    CameraTuningError,
    TrialExistsError,
    TrialRegistry,
    build_camera_config_data,
    build_camera_health,
    build_config_patch,
    get_trial_registry,
    read_camera_tunables,
    validate_camera_changes,
)
from myVision.genai.tool_registry import get_tool_definitions


def _camera_config():
    return SimpleNamespace(
        motion=SimpleNamespace(
            threshold=30,
            contour_area=10,
            improve_contrast=True,
        ),
        detect=SimpleNamespace(fps=5, width=1280, height=720),
        objects=SimpleNamespace(
            filters={
                "person": SimpleNamespace(
                    threshold=0.7,
                    min_score=0.5,
                    min_area=0,
                    max_area=24000000,
                ),
                "car": SimpleNamespace(
                    threshold=0.6,
                    min_score=0.4,
                    min_area=100,
                    max_area=2000000,
                ),
            }
        ),
        review=SimpleNamespace(
            alerts=SimpleNamespace(cutoff_time=40),
            detections=SimpleNamespace(cutoff_time=30),
        ),
    )


class TestCameraTuningWhitelist(unittest.TestCase):
    def test_every_allowed_field_is_accepted(self):
        config = _camera_config()
        changes = {
            "motion.threshold": 40,
            "motion.contour_area": 20,
            "motion.improve_contrast": False,
            "detect.fps": 4,
            "detect.width": 640,
            "detect.height": 480,
            "objects.filters.person.threshold": 0.8,
            "objects.filters.person.min_score": 0.6,
            "objects.filters.person.min_area": 10,
            "objects.filters.person.max_area": 1000,
            "review.alerts.cutoff_time": 50,
            "review.detections.cutoff_time": 20,
        }

        self.assertEqual(validate_camera_changes(config, changes), changes)

    def test_non_whitelisted_paths_are_rejected(self):
        for path in (
            "record.enabled",
            "live.stream_name",
            "ffmpeg.inputs",
            "onvif.host",
            "zones.front",
            "motion.mask",
            "objects.mask",
            "objects.filters.person.mask",
            "objects.filters.person.min_ratio",
        ):
            with self.subTest(path=path):
                with self.assertRaises(CameraTuningError):
                    validate_camera_changes(_camera_config(), {path: 1})

    def test_malformed_paths_are_rejected(self):
        for path in (
            "",
            "/motion.threshold",
            "../motion.threshold",
            "motion..threshold",
            "motion.threshold[0]",
            "motion.threshold.[0]",
            "motion threshold",
        ):
            with self.subTest(path=path):
                with self.assertRaises(CameraTuningError):
                    validate_camera_changes(_camera_config(), {path: 10})

    def test_unconfigured_object_label_is_rejected(self):
        with self.assertRaises(CameraTuningError) as error:
            validate_camera_changes(
                _camera_config(), {"objects.filters.dog.threshold": 0.5}
            )
        self.assertIn("person", str(error.exception))

    def test_integer_bounds_are_enforced(self):
        for path, values in (
            ("motion.threshold", (0, 256)),
            ("motion.contour_area", (0, 10001)),
            ("detect.fps", (0, 11)),
            ("detect.width", (63, 4097)),
            ("detect.height", (63, 4097)),
            ("review.alerts.cutoff_time", (9, 601)),
            ("review.detections.cutoff_time", (9, 601)),
        ):
            for value in values:
                with self.subTest(path=path, value=value):
                    with self.assertRaises(CameraTuningError):
                        validate_camera_changes(_camera_config(), {path: value})

    def test_float_bounds_are_enforced(self):
        for value in (-0.1, 1.1):
            with self.subTest(value=value):
                with self.assertRaises(CameraTuningError):
                    validate_camera_changes(
                        _camera_config(),
                        {"objects.filters.person.threshold": value},
                    )

    def test_area_accepts_pixels_or_fraction(self):
        config = _camera_config()
        self.assertEqual(
            validate_camera_changes(config, {"objects.filters.person.max_area": 1000}),
            {"objects.filters.person.max_area": 1000},
        )
        self.assertEqual(
            validate_camera_changes(config, {"objects.filters.person.max_area": 0.25}),
            {"objects.filters.person.max_area": 0.25},
        )

    def test_area_rejects_out_of_range_values(self):
        for value in (-1, 24000001, -0.1, 1.0, "100"):
            with self.subTest(value=value):
                with self.assertRaises(CameraTuningError):
                    validate_camera_changes(
                        _camera_config(),
                        {"objects.filters.person.max_area": value},
                    )

    def test_boolean_fields_require_booleans(self):
        for value in (0, 1, "true", None):
            with self.subTest(value=value):
                with self.assertRaises(CameraTuningError):
                    validate_camera_changes(
                        _camera_config(), {"motion.improve_contrast": value}
                    )

    def test_detect_width_and_height_must_change_together(self):
        with self.assertRaises(CameraTuningError):
            validate_camera_changes(_camera_config(), {"detect.width": 640})
        with self.assertRaises(CameraTuningError):
            validate_camera_changes(_camera_config(), {"detect.height": 480})

    def test_max_area_must_not_be_below_min_area(self):
        config = _camera_config()
        config.objects.filters["person"].max_area = 100

        with self.assertRaises(CameraTuningError):
            validate_camera_changes(
                config,
                {"objects.filters.person.min_area": 500},
            )

        with self.assertRaises(CameraTuningError):
            validate_camera_changes(
                _camera_config(),
                {
                    "objects.filters.person.min_area": 500,
                    "objects.filters.person.max_area": 100,
                },
            )


class TestCameraTuningRead(unittest.TestCase):
    def test_reads_only_whitelisted_leaves(self):
        data = read_camera_tunables("front", _camera_config())

        self.assertEqual(data["camera"], "front")
        self.assertEqual(
            set(data["sections"]),
            {"motion", "detect", "objects", "review"},
        )
        self.assertEqual(data["sections"]["motion"]["threshold"]["value"], 30)
        self.assertEqual(data["sections"]["motion"]["threshold"]["min"], 1)
        self.assertEqual(data["sections"]["motion"]["threshold"]["max"], 255)
        self.assertEqual(
            data["sections"]["objects"]["person"]["threshold"]["value"], 0.7
        )
        flattened = repr(data)
        for forbidden in ("mask", "ffmpeg", "onvif", "record", "live", "zones"):
            self.assertNotIn(forbidden, flattened)

    def test_reads_one_section(self):
        data = read_camera_tunables("front", _camera_config(), section="detect")

        self.assertEqual(set(data["sections"]), {"detect"})
        self.assertEqual(data["sections"]["detect"]["fps"]["value"], 5)

    def test_rejects_unknown_section(self):
        with self.assertRaises(CameraTuningError) as error:
            read_camera_tunables("front", _camera_config(), section="ffmpeg")
        self.assertIn("motion", str(error.exception))
        self.assertEqual(TUNABLE_SECTIONS, ("motion", "detect", "objects", "review"))

    def test_builds_nested_config_data(self):
        changes = validate_camera_changes(
            _camera_config(),
            {
                "motion.threshold": 40,
                "detect.width": 640,
                "detect.height": 480,
                "objects.filters.person.threshold": 0.8,
                "review.alerts.cutoff_time": 50,
            },
        )

        self.assertEqual(
            build_camera_config_data("front", changes),
            {
                "cameras": {
                    "front": {
                        "motion": {"threshold": 40},
                        "detect": {"width": 640, "height": 480},
                        "objects": {"filters": {"person": {"threshold": 0.8}}},
                        "review": {"alerts": {"cutoff_time": 50}},
                    }
                }
            },
        )


def _tool_request():
    return SimpleNamespace(
        app=SimpleNamespace(
            frigate_config=SimpleNamespace(cameras={"front": _camera_config()})
        )
    )


class TestSetCameraState(unittest.TestCase):
    def setUp(self):
        self.calls = []
        dispatcher = SimpleNamespace(
            _camera_settings_handlers={
                "detect": object(),
                "recordings": object(),
                "motion_mask": object(),
            },
            _receive=lambda topic, value: self.calls.append((topic, value)),
        )
        config = SimpleNamespace(
            proxy=SimpleNamespace(separator=","),
            cameras={"front": object(), "garage": object()},
        )
        self.request = SimpleNamespace(
            app=SimpleNamespace(dispatcher=dispatcher, frigate_config=config),
            headers={"remote-role": "admin"},
        )

    def _run(self, feature: str, value: str = "OFF", camera: str = "front"):
        return asyncio.run(
            _execute_set_camera_state(
                self.request,
                {"camera": camera, "feature": feature, "value": value},
            )
        )

    def test_recordings_toggle_uses_dispatcher_key(self):
        result = self._run("recordings")

        self.assertTrue(result["success"])
        self.assertEqual(self.calls, [("front/recordings/set", "OFF")])

    def test_tool_schema_uses_recordings_not_record(self):
        tools = get_tool_definitions()
        tool = next(
            item for item in tools if item["function"]["name"] == "set_camera_state"
        )
        features = tool["function"]["parameters"]["properties"]["feature"]["enum"]

        self.assertIn("recordings", features)
        self.assertNotIn("record", features)
        self.assertNotIn("motion_mask", features)
        self.assertNotIn("zone", features)

    def test_structural_features_are_rejected(self):
        result = self._run("motion_mask", value="{}")

        self.assertIn("does not support", result["error"])
        self.assertIn("Zones and masks", result["error"])
        self.assertEqual(self.calls, [])


class TestConfigPatch(unittest.TestCase):
    def test_builds_yaml_and_preview(self):
        patch = build_config_patch(
            "front",
            _camera_config(),
            {"motion.threshold": 40},
            rationale="Reduce missed motion",
            observations={"skipped_pct": 12.5},
        )

        self.assertEqual(patch["preview"]["category"], "config_patch")
        self.assertEqual(patch["preview"]["camera"], "front")
        self.assertEqual(patch["preview"]["status"], "pending")
        self.assertEqual(
            patch["preview"]["changes"],
            [
                {
                    "path": "motion.threshold",
                    "before": 30,
                    "after": 40,
                    "reason": "Reduce missed motion",
                }
            ],
        )
        self.assertEqual(patch["preview"]["baseline"], {"motion.threshold": 30})
        self.assertFalse(patch["preview"]["requires_restart"])
        self.assertEqual(patch["preview"]["restart_fields"], [])
        self.assertIn(b"motion.threshold", patch["data"])
        self.assertTrue(patch["name"].startswith("camera-tuning-front-"))
        self.assertTrue(patch["name"].endswith(".yaml"))

    def test_detect_dimensions_mark_restart(self):
        patch = build_config_patch(
            "front",
            _camera_config(),
            {"detect.width": 640, "detect.height": 480},
            rationale="Use the model input size",
        )

        self.assertTrue(patch["preview"]["requires_restart"])
        self.assertEqual(
            patch["preview"]["restart_fields"],
            ["detect.width", "detect.height"],
        )

    def test_detect_fps_marks_restart(self):
        patch = build_config_patch(
            "front",
            _camera_config(),
            {"detect.fps": 3},
            rationale="Sample less often",
        )

        self.assertTrue(patch["preview"]["requires_restart"])
        self.assertEqual(patch["preview"]["restart_fields"], ["detect.fps"])

    def test_objects_and_review_are_hot_applied(self):
        patch = build_config_patch(
            "front",
            _camera_config(),
            {
                "objects.filters.person.threshold": 0.8,
                "review.alerts.cutoff_time": 50,
            },
        )

        self.assertFalse(patch["preview"]["requires_restart"])
        self.assertEqual(patch["preview"]["restart_fields"], [])


class TestGetCameraConfigTool(unittest.TestCase):
    def test_returns_tunables_for_allowed_camera(self):
        result = asyncio.run(
            _execute_get_camera_config(_tool_request(), {"camera": "front"}, ["front"])
        )

        self.assertEqual(result["camera"], "front")
        self.assertEqual(
            set(result["sections"]), {"motion", "detect", "objects", "review"}
        )
        self.assertEqual(result["sections"]["motion"]["threshold"]["value"], 30)

    def test_rejects_camera_outside_allowed_set(self):
        result = asyncio.run(
            _execute_get_camera_config(_tool_request(), {"camera": "garage"}, ["front"])
        )

        self.assertIn("not available", result["error"])
        self.assertNotIn("sections", result)

    def test_rejects_unknown_camera(self):
        result = asyncio.run(
            _execute_get_camera_config(
                _tool_request(), {"camera": "missing"}, ["missing"]
            )
        )

        self.assertIn("not found", result["error"])

    def test_rejects_unknown_section(self):
        result = asyncio.run(
            _execute_get_camera_config(
                _tool_request(),
                {"camera": "front", "section": "ffmpeg"},
                ["front"],
            )
        )

        self.assertIn("motion", result["error"])


class TestCameraHealth(unittest.TestCase):
    def test_summarizes_current_samples_and_reviews(self):
        now = 1_000_000.0
        latest = {
            "cameras": {
                "front": {
                    "camera_fps": 5.0,
                    "process_fps": 4.8,
                    "skipped_pct": 0.0,
                    "dropped_pct": 0.5,
                    "detection_fps": 1.2,
                    "connection_quality": "excellent",
                    "reconnects_last_hour": 0,
                    "stalls_last_hour": 1,
                }
            },
            "detectors": {"cpu": {"inference_speed": 8.0}},
        }
        history = [
            {
                "service": {"last_updated": int(now - 890)},
                "cameras": {"front": {"camera_fps": 4.0, "detection_fps": 0.8}},
            },
            {
                "service": {"last_updated": int(now - 300)},
                "cameras": {"front": {"camera_fps": 5.0, "detection_fps": 1.2}},
            },
        ]

        health = build_camera_health(
            "front",
            latest,
            history,
            {"total": 4, "alerts": 3, "detections": 1},
            15,
            now=now,
        )

        self.assertEqual(health["camera"], "front")
        self.assertEqual(health["window_minutes"], 15)
        self.assertEqual(health["current"]["camera_fps"], 5.0)
        self.assertEqual(health["current"]["detector_inference_ms"], 8.0)
        self.assertEqual(len(health["samples"]), 2)
        self.assertEqual(health["reviews"]["alerts"], 3)
        self.assertTrue(health["history_complete"])

    def test_marks_short_history_incomplete_but_keeps_current(self):
        now = 1_000_000.0
        health = build_camera_health(
            "front",
            {"cameras": {"front": {"camera_fps": 5.0}}, "detectors": {}},
            [{"service": {"last_updated": int(now - 60)}, "cameras": {"front": {}}}],
            {},
            15,
            now=now,
        )

        self.assertFalse(health["history_complete"])
        self.assertEqual(health["current"]["camera_fps"], 5.0)
        self.assertEqual(health["reviews"], {"total": 0, "alerts": 0, "detections": 0})

    def test_rejects_invalid_window_before_reading_stats(self):
        result = asyncio.run(
            _execute_get_camera_health(
                _tool_request(),
                {"camera": "front", "window_minutes": 0},
                ["front"],
            )
        )

        self.assertIn("between 1 and 1440", result["error"])
        self.assertNotIn("current", result)

    def test_rejects_camera_outside_allowed_set(self):
        result = asyncio.run(
            _execute_get_camera_health(
                _tool_request(),
                {"camera": "garage"},
                ["front"],
            )
        )

        self.assertIn("not available", result["error"])
        self.assertNotIn("current", result)


class TestTrialRegistry(unittest.TestCase):
    def setUp(self):
        self.registry = TrialRegistry()

    def _create(self, registry=None, **overrides):
        values = {
            "run_id": "run-1",
            "conversation_id": "conv-1",
            "camera": "front",
            "baseline": {"motion.threshold": 30},
            "applied": {"motion.threshold": 40},
            "timeout_minutes": 30,
        }
        values.update(overrides)
        return (registry or self.registry).create(**values)

    def test_creates_trial_with_expiry(self):
        trial = self._create(now=1000.0)

        self.assertEqual(trial.run_id, "run-1")
        self.assertEqual(trial.created_at, 1000.0)
        self.assertEqual(trial.expires_at, 2800.0)
        self.assertIs(self.registry.get(trial.trial_id), trial)
        self.assertEqual(self.registry.for_run("run-1"), [trial])

    def test_rejects_second_trial_for_same_camera_and_run(self):
        first = self._create()

        with self.assertRaises(TrialExistsError) as error:
            self._create()

        self.assertEqual(error.exception.trial_id, first.trial_id)

    def test_allows_another_camera_in_the_same_run(self):
        self._create()
        second = self._create(camera="garage")

        self.assertEqual(len(self.registry.for_run("run-1")), 2)
        self.assertEqual(self.registry.get(second.trial_id).camera, "garage")

    def test_expires_only_due_trials(self):
        due = self._create(camera="front", now=1000.0)
        future = self._create(camera="garage", now=2000.0)

        expired = self.registry.expire(now=3000.0)

        self.assertEqual([trial.trial_id for trial in expired], [due.trial_id])
        self.assertIsNone(self.registry.get(due.trial_id))
        self.assertIs(self.registry.get(future.trial_id), future)

    def test_concurrent_creates_leave_one_trial(self):
        def create(_index):
            try:
                return self._create().trial_id
            except TrialExistsError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(create, range(8)))

        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(len(self.registry.for_run("run-1")), 1)


class TestCameraTuningConfig(unittest.TestCase):
    def test_defaults_and_bounds(self):
        self.assertEqual(ChatCameraTuningConfig().trial_timeout_minutes, 30)
        self.assertEqual(
            ChatCameraTuningConfig(trial_timeout_minutes=1).trial_timeout_minutes, 1
        )
        self.assertEqual(
            ChatCameraTuningConfig(trial_timeout_minutes=240).trial_timeout_minutes,
            240,
        )

        for value in (0, 241):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    ChatCameraTuningConfig(trial_timeout_minutes=value)


class TestCameraTrialTools(unittest.TestCase):
    def setUp(self):
        get_trial_registry().clear()
        self.config = FrigateConfig(
            **{
                "mqtt": {"host": "mqtt"},
                "models": [{"devices": ["cpu"], "labelmap_path": "labelmap.txt"}],
                "cameras": {
                    "back": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect"],
                                }
                            ]
                        },
                        "detect": {"height": 720, "width": 1280, "fps": 5},
                    }
                },
            }
        )

    def tearDown(self):
        get_trial_registry().clear()

    def _request(
        self,
        *,
        role="admin",
        run_id="run-1",
        conversation_id="conv-1",
        config=None,
    ):
        return SimpleNamespace(
            app=SimpleNamespace(
                frigate_config=config or self.config,
                config_publisher=None,
            ),
            state=SimpleNamespace(run_id=run_id, conversation_id=conversation_id),
            headers={"remote-role": role},
        )

    def _apply(self, request, changes=None):
        return asyncio.run(
            _execute_apply_camera_trial(
                request,
                {"camera": "back", "changes": changes or {"motion.threshold": 40}},
                ["back"],
            )
        )

    def test_applies_trial_in_memory(self):
        result = self._apply(self._request())

        self.assertIn("trial_id", result)
        self.assertEqual(result["baseline"]["motion.threshold"], 30)
        self.assertEqual(self.config.cameras["back"].motion.threshold, 40)
        self.assertEqual(get_trial_registry().get(result["trial_id"]).camera, "back")

    def test_rejects_non_admin_and_missing_run(self):
        result = self._apply(self._request(role="viewer"))
        self.assertIn("Admin", result["error"])

        result = self._apply(self._request(run_id=None))
        self.assertIn("active chat run", result["error"])
        self.assertEqual(self.config.cameras["back"].motion.threshold, 30)

    def test_second_trial_returns_existing_id(self):
        first = self._apply(self._request())
        second = self._apply(self._request(), changes={"motion.contour_area": 20})

        self.assertEqual(second["trial_id"], first["trial_id"])
        self.assertIn("already active", second["error"])
        self.assertEqual(self.config.cameras["back"].motion.contour_area, 10)

    def test_discard_restores_baseline(self):
        applied = self._apply(self._request())

        result = asyncio.run(
            _execute_end_camera_trial(
                self._request(),
                {"trial_id": applied["trial_id"], "decision": "discard"},
                ["back"],
            )
        )

        self.assertTrue(result["success"])
        self.assertEqual(self.config.cameras["back"].motion.threshold, 30)
        self.assertIsNone(get_trial_registry().get(applied["trial_id"]))

    def test_keep_leaves_value_and_ends_trial(self):
        applied = self._apply(self._request())

        result = asyncio.run(
            _execute_end_camera_trial(
                self._request(),
                {"trial_id": applied["trial_id"], "decision": "keep"},
                ["back"],
            )
        )

        self.assertTrue(result["success"])
        self.assertEqual(self.config.cameras["back"].motion.threshold, 40)
        self.assertIsNone(get_trial_registry().get(applied["trial_id"]))

    def test_unknown_trial_is_rejected(self):
        result = asyncio.run(
            _execute_end_camera_trial(
                self._request(),
                {"trial_id": "missing", "decision": "discard"},
                ["back"],
            )
        )

        self.assertIn("not active", result["error"])

    def test_rollback_for_run_restores_and_removes(self):
        applied = self._apply(self._request())

        _rollback_trials_for_run(self._request(), "run-1")

        self.assertEqual(self.config.cameras["back"].motion.threshold, 30)
        self.assertIsNone(get_trial_registry().get(applied["trial_id"]))


if __name__ == "__main__":
    unittest.main()
