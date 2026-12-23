"""Tests for the admin only frame privacy status API."""

import os
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from myVision.frame_privacy import adapters as adapters_module
from myVision.frame_privacy.adapters import SurfaceRequest, apply_transform
from myVision.frame_privacy.status import clear_stats_channel, get_store
from myVision.models import Notice, NoticeStats, User
from myVision.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

# A saved configuration that turns the transform of the running one off. The
# camera input carries a credential the payload must never hold.
SAVED_CONFIG = """
cameras:
  front_door:
    ffmpeg:
      inputs:
        - path: rtsp://user:s3cr3t@10.0.0.1:554/video
          roles:
            - detect
    frame_privacy:
      enabled: false
"""


class TestHttpFramePrivacy(BaseTestHttp):
    def setUp(self):
        super().setUp([Notice, NoticeStats, User])

        self.minimal_config["frame_privacy"] = {
            "enabled": True,
            "kind": "blur",
            "params": {"strength": 6},
        }
        self.minimal_config["cameras"]["front_door"]["ffmpeg"]["inputs"][0]["path"] = (
            "rtsp://user:s3cr3t@10.0.0.1:554/video"
        )

        stats = Mock()
        stats.stats_tracking = {
            "camera_metrics": {
                "front_door": Mock(
                    frame_privacy={
                        "preview|jsmpeg": {
                            "camera": "front_door",
                            "surface": "preview",
                            "component": "jsmpeg",
                            "state": "applied",
                            "transformed": True,
                            "scope": "full_frame",
                            "kind": "blur",
                            "transformed_frames": 12,
                            "reused_frames": 3,
                            "skipped_frames": 0,
                            "transform_fps": 4.0,
                        }
                    }
                )
            }
        }
        self.app = self.create_app(stats=stats)

    def _reset_reports(self) -> None:
        """Start from a process that reported nothing of its own."""
        get_store().clear()
        clear_stats_channel()
        adapters_module._registry.clear()
        self.addCleanup(adapters_module._registry.clear)
        self.addCleanup(get_store().clear)
        self.addCleanup(clear_stats_channel)

    @staticmethod
    def _frame() -> np.ndarray:
        generator = np.random.default_rng(3)
        return generator.integers(0, 255, (48, 64, 3), dtype=np.uint8)

    def test_a_transform_of_the_request_process_reaches_the_shared_metrics(self):
        camera_metrics = {"front_door": SimpleNamespace(frame_privacy={})}
        stats = Mock()
        stats.stats_tracking = {"camera_metrics": camera_metrics}

        self._reset_reports()
        app = self.create_app(stats=stats)

        result = apply_transform(
            app.frigate_config.cameras["front_door"],
            SurfaceRequest("preview", "latest_frame", on_demand=True),
            self._frame(),
        )
        self.assertTrue(result.applied)

        # only the shared camera metrics hold the report now
        get_store().clear()

        with AuthTestClient(app) as client:
            response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        preview = response.json()["cameras"]["front_door"]["surfaces"]["preview"]
        components = {entry["component"]: entry for entry in preview["components"]}

        self.assertIn(
            "preview|latest_frame", camera_metrics["front_door"].frame_privacy
        )
        self.assertEqual(components["latest_frame"]["state"], "applied")
        self.assertTrue(components["latest_frame"]["transformed"])

    def test_the_payload_is_unchanged_without_a_shared_mapping(self):
        self._reset_reports()
        app = self.create_app(stats=None)

        result = apply_transform(
            app.frigate_config.cameras["front_door"],
            SurfaceRequest("export", "thumbnail", on_demand=True),
            self._frame(),
        )
        self.assertTrue(result.applied)

        with AuthTestClient(app) as client:
            response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        export = response.json()["cameras"]["front_door"]["surfaces"]["export"]
        components = {entry["component"]: entry for entry in export["components"]}

        self.assertEqual(components["thumbnail"]["state"], "applied")
        self.assertTrue(components["thumbnail"]["transformed"])

    def test_an_admin_reads_the_actual_state_of_every_surface(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        body = response.json()

        self.assertIn("front_door", body["cameras"])
        camera = body["cameras"]["front_door"]

        self.assertTrue(camera["settings"]["enabled"])
        self.assertEqual(camera["settings"]["kind"], "blur")
        self.assertEqual(camera["settings"]["params"], {"strength": 6.0})
        self.assertEqual(camera["settings"]["sources"]["kind"], "global")

        preview = camera["surfaces"]["preview"]
        self.assertTrue(preview["active"])
        # the jsmpeg component is transformed, and the restream of the same
        # surface cannot be, so the surface is never claimed as transformed
        self.assertEqual(preview["state"], "untransformable")
        self.assertFalse(preview["transformed"])

        components = {entry["component"]: entry for entry in preview["components"]}
        self.assertEqual(components["jsmpeg"]["state"], "applied")
        self.assertTrue(components["jsmpeg"]["transformed"])
        self.assertEqual(components["jsmpeg"]["transformed_frames"], 12)
        self.assertEqual(components["go2rtc_restream"]["state"], "untransformable")
        self.assertFalse(components["go2rtc_restream"]["transformed"])

        # the two extension paths stay off unless they are selected
        self.assertFalse(camera["extensions"]["recording"]["active"])
        self.assertFalse(camera["extensions"]["detection_input"]["active"])

        # a share link never passes the transform stage
        self.assertEqual(
            camera["surfaces"]["share"]["components"][0]["state"], "untransformable"
        )
        self.assertFalse(camera["surfaces"]["share"]["transformed"])

        self.assertIn("depth_map", [kind["name"] for kind in body["kinds"]])

    def test_the_paths_that_cannot_be_transformed_are_always_listed(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        body = response.json()

        self.assertIn("untransformable_paths", body)
        paths = {
            entry["path"]: entry["reason"] for entry in body["untransformable_paths"]
        }

        self.assertEqual(
            list(paths),
            [
                "birdseye_latest_frame",
                "preview_recorder",
                "event_thumbnail",
                "review_thumbnail",
                "recordings_snapshot",
            ],
        )

        for reason in paths.values():
            self.assertTrue(reason)
            # a reason never names a location on the host
            self.assertNotIn("/", reason)

        # the components of every surface are unchanged
        camera = body["cameras"]["front_door"]
        preview = {
            entry["component"] for entry in camera["surfaces"]["preview"]["components"]
        }

        self.assertEqual(preview, {"jsmpeg", "go2rtc_restream"})
        self.assertEqual(camera["surfaces"]["preview"]["state"], "untransformable")

    def test_settings_that_are_saved_but_not_applied_yet_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            config_file = os.path.join(directory, "config.yml")

            with open(config_file, "w") as f:
                f.write(SAVED_CONFIG)

            with patch(
                "myVision.api.frame_privacy.find_config_file",
                return_value=config_file,
            ):
                with AuthTestClient(self.app) as client:
                    response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        camera = response.json()["cameras"]["front_door"]

        # the running settings stay what the transform applies right now
        self.assertTrue(camera["settings"]["enabled"])
        self.assertFalse(camera["saved"]["enabled"])
        self.assertEqual(camera["saved"]["sources"]["enabled"], "camera")
        self.assertTrue(camera["restart_required"])

        # the saved file is never echoed
        self.assertNotIn("s3cr3t", response.text)
        self.assertNotIn("rtsp://", response.text)

    def test_an_unreadable_saved_configuration_changes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = os.path.join(directory, "missing.yml")

            with patch(
                "myVision.api.frame_privacy.find_config_file",
                return_value=missing,
            ):
                with AuthTestClient(self.app) as client:
                    response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        camera = response.json()["cameras"]["front_door"]

        self.assertTrue(camera["settings"]["enabled"])
        self.assertIsNone(camera["saved"])
        self.assertFalse(camera["restart_required"])

    def test_a_non_admin_is_rejected_without_leaking_the_configuration(self):
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/frame_privacy",
                headers={"remote-user": "viewer", "remote-role": "viewer"},
            )

        self.assertEqual(response.status_code, 403)
        self.assertNotIn("blur", response.text)
        self.assertNotIn("front_door", response.text)
        self.assertNotIn("s3cr3t", response.text)

    def test_the_response_holds_no_credential_and_no_absolute_path(self):
        with AuthTestClient(self.app) as client:
            response = client.get("/frame_privacy")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("s3cr3t", response.text)
        self.assertNotIn("rtsp://", response.text)
        self.assertNotIn("/media/frigate", response.text)
