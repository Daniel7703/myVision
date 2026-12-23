"""Tests for the frame privacy transform configuration, scope and validation."""

import unittest
from unittest.mock import patch

from myVision.config import FrigateConfig
from myVision.config.frame_privacy import (
    DETECTION_INPUT_SURFACE,
    FRAME_PRIVACY_SURFACES,
    RECORDING_SURFACE,
    NoRegionFallbackEnum,
    RegionModeEnum,
    region_category_availability,
    resolve_frame_privacy,
)
from myVision.frame_privacy.kinds import TransformKindSpec, TransformParamSpec


def _camera(**extra):
    camera = {
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        "detect": {"height": 720, "width": 1280, "fps": 5},
    }
    camera.update(extra)
    return camera


def _build(frame_privacy=None, cameras=None):
    raw = {"mqtt": {"host": "mqtt"}, "cameras": cameras or {"front": _camera()}}

    if frame_privacy is not None:
        raw["frame_privacy"] = frame_privacy

    return FrigateConfig(**raw)


class TestFramePrivacyResolution(unittest.TestCase):
    """A camera section wins over the global default, field by field."""

    def test_camera_overrides_global(self):
        config = _build(
            frame_privacy={"enabled": True, "kind": "blur", "max_fps": 20},
            cameras={"front": _camera(frame_privacy={"kind": "pixelize"})},
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertTrue(settings.enabled)
        self.assertEqual(settings.kind, "pixelize")
        self.assertEqual(settings.max_fps, 20)
        self.assertEqual(settings.sources["kind"], "camera")
        self.assertEqual(settings.sources["enabled"], "global")
        self.assertEqual(settings.sources["max_fps"], "global")

    def test_explicit_disable_overrides_global_enable(self):
        config = _build(
            frame_privacy={"enabled": True},
            cameras={"front": _camera(frame_privacy={"enabled": False})},
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertFalse(settings.enabled)
        self.assertEqual(settings.sources["enabled"], "camera")

        for surface in FRAME_PRIVACY_SURFACES:
            self.assertFalse(settings.applies_to(surface))

        self.assertFalse(settings.records_transformed())
        self.assertFalse(settings.detection_transformed())

    def test_camera_inherits_global(self):
        config = _build(
            frame_privacy={"enabled": True, "kind": "silhouette"},
            cameras={"front": _camera(), "back": _camera()},
        )

        for name in ("front", "back"):
            settings = config.cameras[name].get_frame_privacy()

            self.assertTrue(settings.enabled)
            self.assertEqual(settings.kind, "silhouette")
            self.assertEqual(settings.sources["kind"], "global")

    def test_unconfigured_keeps_current_behavior(self):
        config = _build()
        settings = config.cameras["front"].get_frame_privacy()

        self.assertFalse(settings.enabled)

        for surface in FRAME_PRIVACY_SURFACES:
            self.assertFalse(settings.applies_to(surface))

        self.assertFalse(settings.records_transformed())
        self.assertFalse(settings.detection_transformed())
        self.assertIsNone(config.cameras["front"].record_transform()[0])

    def test_camera_params_replace_global_params_as_a_whole(self):
        spec = TransformKindSpec(
            name="two_params",
            description="test kind",
            params=(
                TransformParamSpec(
                    name="strength",
                    minimum=1,
                    maximum=100,
                    default=15,
                    integer=False,
                    description="strength",
                ),
                TransformParamSpec(
                    name="radius",
                    minimum=1,
                    maximum=10,
                    default=3,
                    integer=True,
                    description="radius",
                ),
            ),
        )

        with patch("myVision.config.frame_privacy.get_kind", return_value=spec):
            settings = resolve_frame_privacy(
                "front",
                {"params": {"strength": 5}},
                {
                    "enabled": True,
                    "kind": "two_params",
                    "params": {"strength": 30, "radius": 4},
                },
            )

        # the camera section replaces the global section, so the parameter only
        # the global section declares falls back to the default of the kind
        self.assertEqual(settings.params, {"strength": 5.0, "radius": 3.0})
        self.assertEqual(settings.sources["params.strength"], "camera")
        self.assertEqual(settings.sources["params.radius"], "default")


class TestFramePrivacyValidation(unittest.TestCase):
    """A rejected section is rejected as a whole, with a readable message."""

    def _assert_rejected(self, section, camera="front"):
        with self.assertRaises(ValueError) as raised:
            _build(cameras={camera: _camera(frame_privacy=section)})

        return str(raised.exception)

    def test_out_of_range_value_is_rejected(self):
        message = self._assert_rejected({"enabled": True, "params": {"strength": 1000}})

        self.assertIn("front", message)
        self.assertIn("params.strength", message)
        self.assertIn("1 and 100", message)

    def test_unsupported_parameter_combination_is_rejected(self):
        message = self._assert_rejected(
            {"enabled": True, "kind": "blur", "params": {"block_size": 8}}
        )

        self.assertIn("front", message)
        self.assertIn("block_size", message)
        self.assertIn("strength", message)

    def test_unknown_field_is_rejected(self):
        message = self._assert_rejected({"enabled": True, "strenght": 5})

        self.assertIn("front", message)
        self.assertIn("strenght", message)
        self.assertIn("valid fields", message)

    def test_unknown_kind_is_rejected(self):
        message = self._assert_rejected({"enabled": True, "kind": "invisible"})

        self.assertIn("front", message)
        self.assertIn("invisible", message)
        self.assertIn("blur", message)

    def test_partly_valid_section_is_rejected_as_a_whole(self):
        with self.assertRaises(ValueError) as raised:
            _build(
                frame_privacy={"enabled": True},
                cameras={
                    "front": _camera(
                        frame_privacy={
                            "kind": "pixelize",
                            "params": {"block_size": 500},
                        }
                    )
                },
            )

        message = str(raised.exception)
        self.assertIn("front", message)
        self.assertIn("params.block_size", message)
        self.assertIn("2 and 64", message)

    def test_unknown_surface_and_region_field_are_rejected(self):
        message = self._assert_rejected({"surfaces": {"telegram": True}})

        self.assertIn("telegram", message)
        self.assertIn("valid surfaces", message)

        region_message = self._assert_rejected({"regions": {"modes": "full_frame"}})

        self.assertIn("regions field 'modes'", region_message)

    def test_wrong_type_is_rejected(self):
        message = self._assert_rejected({"enabled": "yes"})

        self.assertIn("front", message)
        self.assertIn("enabled", message)

    def test_global_section_is_validated_on_its_own(self):
        with self.assertRaises(ValueError) as raised:
            _build(frame_privacy={"kind": "invisible"})

        self.assertIn("global", str(raised.exception))

    def test_resolve_rejects_a_section_that_is_not_a_mapping(self):
        with self.assertRaises(ValueError):
            resolve_frame_privacy("front", "nope", None)


class TestFramePrivacyScope(unittest.TestCase):
    """Only the selected output surfaces are transformed by default."""

    def test_default_is_output_only(self):
        config = _build(frame_privacy={"enabled": True})
        settings = config.cameras["front"].get_frame_privacy()

        for surface in FRAME_PRIVACY_SURFACES:
            self.assertTrue(settings.applies_to(surface))

        self.assertFalse(settings.records_transformed())
        self.assertFalse(settings.detection_transformed())
        self.assertFalse(settings.applies_to(RECORDING_SURFACE))
        self.assertFalse(settings.applies_to(DETECTION_INPUT_SURFACE))

    def test_selecting_an_output_never_implies_detection_input(self):
        config = _build(
            frame_privacy={"enabled": True, "surfaces": {"preview": True}},
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertTrue(settings.applies_to("preview"))
        self.assertFalse(settings.applies_to("export"))
        self.assertFalse(settings.detection_transformed())
        self.assertFalse(settings.records_transformed())

    def test_an_explicit_selection_holds_only_the_surfaces_it_lists(self):
        config = _build(
            frame_privacy={
                "enabled": True,
                "surfaces": {"preview": True, "export": True},
            }
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertTrue(settings.applies_to("preview"))
        self.assertTrue(settings.applies_to("export"))
        self.assertFalse(settings.applies_to("share"))
        self.assertFalse(settings.applies_to("vision_model_input"))
        self.assertEqual(settings.sources["surfaces.preview"], "global")

    def test_a_camera_selection_replaces_the_global_selection(self):
        config = _build(
            frame_privacy={"enabled": True, "surfaces": {"preview": True}},
            cameras={
                "front": _camera(frame_privacy={"surfaces": {"share": True}}),
            },
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertFalse(settings.applies_to("preview"))
        self.assertTrue(settings.applies_to("share"))
        self.assertEqual(settings.sources["surfaces.share"], "camera")

    def test_extensions_are_off_unless_they_are_selected(self):
        config = _build(
            frame_privacy={
                "enabled": True,
                "extend_to_recording": True,
                "extend_to_detection": True,
            }
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertTrue(settings.records_transformed())
        self.assertTrue(settings.detection_transformed())
        self.assertEqual(settings.sources["extend_to_recording"], "global")

    def test_a_disabled_transform_never_reaches_an_extension(self):
        config = _build(
            frame_privacy={
                "enabled": False,
                "extend_to_recording": True,
                "extend_to_detection": True,
            }
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertFalse(settings.records_transformed())
        self.assertFalse(settings.detection_transformed())
        self.assertIsNone(config.cameras["front"].record_transform()[0])

    def test_recording_extension_only_reshapes_newly_recorded_media(self):
        cameras = {
            "front": _camera(
                ffmpeg={
                    "inputs": [
                        {
                            "path": "rtsp://10.0.0.1:554/video",
                            "roles": ["detect", "record"],
                        }
                    ]
                },
                record={"enabled": True},
            )
        }

        plain = _build(cameras=cameras)
        plain.cameras["front"].create_ffmpeg_cmds()
        plain_record = next(
            cmd["cmd"]
            for cmd in plain.cameras["front"].ffmpeg_cmds
            if "record" in cmd["roles"]
        )

        transformed = _build(
            frame_privacy={
                "enabled": True,
                "kind": "blur",
                "params": {"strength": 8},
                "extend_to_recording": True,
            },
            cameras=cameras,
        )
        transformed.cameras["front"].create_ffmpeg_cmds()
        transformed_record = next(
            cmd["cmd"]
            for cmd in transformed.cameras["front"].ffmpeg_cmds
            if "record" in cmd["roles"]
        )

        # the record command that produces new media carries the filter
        self.assertTrue(
            any("gblur=sigma=8" in arg for arg in transformed_record),
            transformed_record,
        )
        self.assertFalse(any("gblur" in arg for arg in plain_record), plain_record)

        # and the camera that records unchanged keeps a stream copy
        self.assertIn("copy", plain_record)

    def test_a_recording_transform_that_cannot_be_applied_leaves_recording_alone(self):
        cameras = {
            "front": _camera(
                ffmpeg={
                    "inputs": [
                        {
                            "path": "rtsp://10.0.0.1:554/video",
                            "roles": ["detect", "record"],
                        }
                    ]
                },
                record={"enabled": True},
            )
        }
        config = _build(
            frame_privacy={
                "enabled": True,
                "kind": "depth_map",
                "extend_to_recording": True,
            },
            cameras=cameras,
        )
        camera = config.cameras["front"]
        filter_expr, reason = camera.record_transform()

        # the switch is on, but this kind has no filter for a whole product
        self.assertIsNone(filter_expr)
        self.assertIn("depth model", reason)

        # recording keeps working exactly as it does today
        camera.create_ffmpeg_cmds()
        record_cmd = next(
            cmd["cmd"] for cmd in camera.ffmpeg_cmds if "record" in cmd["roles"]
        )

        self.assertIn("copy", record_cmd)
        self.assertFalse(
            any("gblur" in arg or "drawbox" in arg for arg in record_cmd), record_cmd
        )


class TestFramePrivacyRegions(unittest.TestCase):
    """Region source and the no region fallback."""

    def test_full_frame_is_the_default(self):
        config = _build(frame_privacy={"enabled": True})
        settings = config.cameras["front"].get_frame_privacy()

        self.assertEqual(settings.region_mode, RegionModeEnum.full_frame)
        self.assertEqual(settings.no_region_fallback, NoRegionFallbackEnum.full_frame)
        self.assertEqual(settings.region_padding, 0)
        self.assertEqual(settings.sources["regions.mode"], "default")

    def test_region_mode_resolves_categories_and_padding(self):
        config = _build(
            frame_privacy={
                "enabled": True,
                "regions": {
                    "mode": "detections",
                    "categories": ["person"],
                    "padding": 12,
                },
            }
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertEqual(settings.region_mode, RegionModeEnum.detections)
        self.assertEqual(settings.region_categories, ("person",))
        self.assertEqual(settings.region_padding, 12)

    def test_explicit_no_region_fallback_resolves(self):
        config = _build(
            frame_privacy={
                "enabled": True,
                "regions": {
                    "mode": "detections",
                    "no_region_fallback": "untransformed",
                },
            }
        )
        settings = config.cameras["front"].get_frame_privacy()

        self.assertEqual(
            settings.no_region_fallback, NoRegionFallbackEnum.untransformed
        )

    def test_invalid_region_settings_are_rejected(self):
        for regions in (
            {"mode": "everything"},
            {"no_region_fallback": "blur"},
            {"padding": -4},
            {"padding": 1.5},
            {"categories": "person"},
        ):
            with self.subTest(regions=regions):
                with self.assertRaises(ValueError) as raised:
                    _build(
                        cameras={"front": _camera(frame_privacy={"regions": regions})}
                    )

                self.assertIn("front", str(raised.exception))


class TestRegionCategoryAvailability(unittest.TestCase):
    """Only a label a camera tracks can ever become a region."""

    def test_only_tracked_labels_are_available(self):
        tracked, unavailable = region_category_availability(
            ("person", "face"), ["person", "car"]
        )

        self.assertEqual(tracked, ["car", "person"])
        self.assertEqual(unavailable, ["face"])

    def test_a_category_is_reported_once(self):
        _, unavailable = region_category_availability(
            ("face", "face", "person"), ["person"]
        )

        self.assertEqual(unavailable, ["face"])


class TestFramePrivacyRegionWarning(unittest.TestCase):
    """A region mode that can never produce a region is reported."""

    @staticmethod
    def _warnings(categories: list[str], track: list[str]) -> list[str]:
        with patch("myVision.config.config.logger.warning") as warning:
            _build(
                cameras={
                    "front": _camera(
                        objects={"track": track},
                        frame_privacy={
                            "enabled": True,
                            "regions": {
                                "mode": "detections",
                                "categories": categories,
                            },
                        },
                    )
                }
            )

        return [
            " ".join(str(part) for part in call.args) for call in warning.call_args_list
        ]

    def test_a_category_the_camera_does_not_track_is_reported(self):
        warnings = self._warnings(["face"], ["person"])

        self.assertTrue(
            any("none of its region labels" in message for message in warnings),
            warnings,
        )

    def test_a_tracked_category_is_not_reported(self):
        warnings = self._warnings(["person", "face"], ["person"])

        self.assertFalse(
            any("none of its region labels" in message for message in warnings),
            warnings,
        )

    def test_the_whole_frame_mode_is_never_reported(self):
        with patch("myVision.config.config.logger.warning") as warning:
            _build(
                cameras={
                    "front": _camera(
                        objects={"track": ["person"]},
                        frame_privacy={
                            "enabled": True,
                            "regions": {"mode": "full_frame"},
                        },
                    )
                }
            )

        messages = [
            " ".join(str(part) for part in call.args) for call in warning.call_args_list
        ]
        self.assertFalse(
            any("none of its region labels" in message for message in messages),
            messages,
        )


class TestFramePrivacyStatusDict(unittest.TestCase):
    """The status payload carries every resolved value and its source."""

    def test_status_dict_holds_settings_and_sources(self):
        config = _build(
            frame_privacy={"enabled": True, "kind": "blur", "params": {"strength": 3}}
        )
        payload = config.cameras["front"].get_frame_privacy().to_status_dict()

        self.assertTrue(payload["enabled"])
        self.assertEqual(payload["kind"], "blur")
        self.assertEqual(payload["params"], {"strength": 3.0})
        self.assertEqual(set(payload["surfaces"]), set(FRAME_PRIVACY_SURFACES))
        self.assertEqual(payload["regions"]["mode"], "full_frame")
        self.assertEqual(payload["sources"]["kind"], "global")
        self.assertNotIn("ffmpeg", payload)
