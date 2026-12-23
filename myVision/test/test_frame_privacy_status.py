"""Tests for the frame privacy status channel that crosses processes."""

import unittest
from types import SimpleNamespace

from myVision.config.frame_privacy import (
    FRAME_PRIVACY_SURFACES,
    FramePrivacySettings,
    RegionModeEnum,
    resolve_frame_privacy,
)
from myVision.frame_privacy.status import (
    build_status_payload,
    clear_stats_channel,
    get_store,
    install_stats_channel,
    install_stats_channel_from_tracking,
    report_status,
    resolve_saved_settings,
)


class StubCamera:
    """The camera surface the status payload reads."""

    def __init__(self, name="front", settings=None, live_streams=None, track=None):
        self.name = name
        self._settings = settings if settings is not None else _settings()
        self.live = SimpleNamespace(streams=live_streams or {})
        self.objects = SimpleNamespace(
            track=list(track) if track is not None else ["person"]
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


def _metrics(camera="front") -> dict[str, SimpleNamespace]:
    """Return the shared camera metrics mapping of one camera."""
    return {camera: SimpleNamespace(frame_privacy={})}


def _report(**overrides) -> dict:
    update = {
        "camera": "front",
        "surface": "export",
        "component": "thumbnail",
        "state": "applied",
        "transformed": True,
        "scope": "full_frame",
        "kind": "silhouette",
    }
    update.update(overrides)
    return update


def _components(payload: dict, surface: str) -> dict[str, dict]:
    return {
        entry["component"]: entry
        for entry in payload["cameras"]["front"]["surfaces"][surface]["components"]
    }


class FramePrivacyStatusTestCase(unittest.TestCase):
    def setUp(self):
        get_store().clear()
        clear_stats_channel()
        self.addCleanup(clear_stats_channel)
        self.addCleanup(get_store().clear)


class TestSharedStatsChannel(FramePrivacyStatusTestCase):
    """A report of any process reaches the payload through the camera metrics."""

    def test_a_channel_installed_with_a_shared_mapping_shows_up_in_the_payload(self):
        metrics = _metrics()
        install_stats_channel(metrics)
        report_status(_report())

        # only the shared mapping holds the report now, as it would for a
        # process that produced the frame and did not serve the request
        get_store().clear()
        payload = build_status_payload(StubConfig({"front": StubCamera()}), metrics)
        export = payload["cameras"]["front"]["surfaces"]["export"]
        components = _components(payload, "export")

        self.assertEqual(components["thumbnail"]["state"], "applied")
        self.assertTrue(components["thumbnail"]["transformed"])
        self.assertEqual(components["thumbnail"]["scope"], "full_frame")
        self.assertEqual(export["state"], "applied")
        self.assertTrue(export["transformed"])

    def test_a_degraded_report_of_another_process_is_never_claimed(self):
        metrics = _metrics()
        install_stats_channel(metrics)
        report_status(
            _report(
                state="degraded",
                transformed=False,
                scope="none",
                reason="the transform failed",
            )
        )

        get_store().clear()
        payload = build_status_payload(StubConfig({"front": StubCamera()}), metrics)
        export = payload["cameras"]["front"]["surfaces"]["export"]

        self.assertEqual(export["state"], "degraded")
        self.assertFalse(export["transformed"])
        self.assertEqual(export["components"][0]["reason"], "the transform failed")

    def test_the_api_process_installs_the_channel_from_its_stats_tracking(self):
        metrics = _metrics()

        self.assertTrue(
            install_stats_channel_from_tracking({"camera_metrics": metrics})
        )

        report_status(_report(surface="preview", component="latest_frame"))

        self.assertIn("preview|latest_frame", metrics["front"].frame_privacy)

    def test_a_process_without_a_shared_mapping_keeps_its_own_store(self):
        self.assertFalse(install_stats_channel_from_tracking(None))
        self.assertFalse(install_stats_channel_from_tracking({}))
        self.assertFalse(install_stats_channel_from_tracking({"camera_metrics": None}))

        report_status(_report())

        self.assertEqual(len(get_store().entries("front")), 1)

        payload = build_status_payload(StubConfig({"front": StubCamera()}), None)
        components = _components(payload, "export")

        self.assertEqual(components["thumbnail"]["state"], "applied")
        self.assertTrue(components["thumbnail"]["transformed"])

    def test_a_shared_mapping_without_a_report_changes_nothing(self):
        payload = build_status_payload(StubConfig({"front": StubCamera()}), _metrics())
        export = payload["cameras"]["front"]["surfaces"]["export"]

        self.assertEqual(export["components"], [])
        self.assertEqual(export["state"], "pending")
        self.assertFalse(export["transformed"])

    def test_a_report_of_an_unknown_camera_never_reaches_the_payload(self):
        metrics = _metrics()
        install_stats_channel(metrics)
        report_status(_report(camera="back"))

        get_store().clear()
        payload = build_status_payload(StubConfig({"front": StubCamera()}), metrics)

        self.assertEqual(
            payload["cameras"]["front"]["surfaces"]["export"]["components"], []
        )
        self.assertEqual(metrics["front"].frame_privacy, {})


class TestSavedSettings(FramePrivacyStatusTestCase):
    """A setting that is saved but not applied yet is reported as such."""

    @staticmethod
    def _camera(settings: FramePrivacySettings) -> StubConfig:
        return StubConfig({"front": StubCamera(settings=settings)})

    def test_saved_settings_that_differ_from_the_running_ones_need_a_restart(self):
        saved = resolve_saved_settings(
            {"cameras": {"front": {"frame_privacy": {"enabled": True, "kind": "blur"}}}}
        )
        running = resolve_frame_privacy("front", None, None)
        payload = build_status_payload(self._camera(running), None, saved)
        camera = payload["cameras"]["front"]

        # the running settings stay what the transform applies right now
        self.assertFalse(camera["settings"]["enabled"])
        self.assertTrue(camera["saved"]["enabled"])
        self.assertEqual(camera["saved"]["sources"]["enabled"], "camera")
        self.assertTrue(camera["restart_required"])

    def test_saved_settings_that_match_the_running_ones_need_no_restart(self):
        section = {"enabled": True, "kind": "blur", "params": {"strength": 6}}
        saved = resolve_saved_settings(
            {"cameras": {"front": {"frame_privacy": section}}}
        )
        running = resolve_frame_privacy("front", section, None)
        payload = build_status_payload(self._camera(running), None, saved)
        camera = payload["cameras"]["front"]

        self.assertEqual(camera["saved"], camera["settings"])
        self.assertFalse(camera["restart_required"])

    def test_a_camera_missing_from_the_saved_config_reports_no_saved_settings(self):
        saved = resolve_saved_settings({"cameras": {}})
        payload = build_status_payload(self._camera(_settings()), None, saved)
        camera = payload["cameras"]["front"]

        self.assertIsNone(camera["saved"])
        self.assertFalse(camera["restart_required"])

    def test_a_payload_without_saved_settings_reports_none(self):
        payload = build_status_payload(self._camera(_settings()), None)
        camera = payload["cameras"]["front"]

        self.assertIsNone(camera["saved"])
        self.assertFalse(camera["restart_required"])

    def test_a_saved_section_that_cannot_be_resolved_is_dropped(self):
        self.assertIsNone(
            resolve_saved_settings(
                {"cameras": {"front": {"frame_privacy": {"kind": "unknown"}}}}
            )
        )
        self.assertIsNone(
            resolve_saved_settings({"cameras": {"front": {"frame_privacy": 7}}})
        )
        self.assertIsNone(resolve_saved_settings("not a configuration"))


class TestRegionCategories(FramePrivacyStatusTestCase):
    """Only a label a camera tracks can ever become a region."""

    @staticmethod
    def _camera(categories: tuple[str, ...], track: list[str]) -> StubConfig:
        settings = _settings(
            region_mode=RegionModeEnum.detections, region_categories=categories
        )
        return StubConfig({"front": StubCamera(settings=settings, track=track)})

    def test_the_tracked_labels_are_the_only_ones_that_can_become_regions(self):
        payload = build_status_payload(
            self._camera(("person", "face"), ["car", "person"]), None
        )
        camera = payload["cameras"]["front"]

        self.assertEqual(camera["available_categories"], ["car", "person"])
        self.assertEqual(camera["unavailable_categories"], ["face"])

    def test_a_camera_that_tracks_nothing_reports_every_category_as_unavailable(self):
        payload = build_status_payload(self._camera(("face",), []), None)
        camera = payload["cameras"]["front"]

        self.assertEqual(camera["available_categories"], [])
        self.assertEqual(camera["unavailable_categories"], ["face"])

    def test_a_category_the_camera_tracks_is_never_reported_as_unavailable(self):
        payload = build_status_payload(self._camera(("person",), ["person"]), None)
        camera = payload["cameras"]["front"]

        self.assertEqual(camera["available_categories"], ["person"])
        self.assertEqual(camera["unavailable_categories"], [])


if __name__ == "__main__":
    unittest.main()
