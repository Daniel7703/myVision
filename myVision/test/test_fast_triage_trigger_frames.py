"""Tests for fast behavior triage triggers and preview frame selection."""

import os
import tempfile
import unittest

from myVision.data_processing.post.fast_triage import (
    list_recent_preview_frames,
    normalize_required_zones,
    should_start_fast_triage,
)


class TestFastTriageTrigger(unittest.TestCase):
    def test_requires_a_person(self):
        self.assertFalse(should_start_fast_triage({"person_count": 0}, []))
        self.assertFalse(should_start_fast_triage({}, []))

    def test_any_person_triggers_without_zone_limit(self):
        self.assertTrue(
            should_start_fast_triage({"person_count": 1, "person_zones": ["yard"]}, [])
        )

    def test_person_outside_limited_zones_does_not_trigger(self):
        self.assertFalse(
            should_start_fast_triage(
                {"person_count": 1, "person_zones": ["driveway"]}, ["yard"]
            )
        )

    def test_person_inside_limited_zones_triggers(self):
        self.assertTrue(
            should_start_fast_triage(
                {"person_count": 1, "person_zones": ["yard", "porch"]}, ["yard"]
            )
        )

    def test_two_people_trigger_without_a_zone_hit(self):
        self.assertTrue(
            should_start_fast_triage(
                {"person_count": 2, "person_zones": ["driveway"]}, ["yard"]
            )
        )

    def test_zone_string_is_accepted(self):
        self.assertEqual(
            normalize_required_zones("yard, driveway"), ["yard", "driveway"]
        )
        self.assertTrue(
            should_start_fast_triage(
                {"person_count": 1, "person_zones": ["driveway"]},
                "yard, driveway",
            )
        )


class TestRecentPreviewFrames(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)

    def write_frame(self, name: str) -> str:
        path = os.path.join(self.tmp_dir.name, name)
        with open(path, "w", encoding="utf-8"):
            pass

        return path

    def test_missing_directory_returns_nothing(self):
        frames = list_recent_preview_frames(
            "front",
            0,
            preview_dir=os.path.join(self.tmp_dir.name, "missing"),
        )

        self.assertEqual(frames, [])

    def test_only_new_frames_for_the_camera_are_selected(self):
        old = self.write_frame("preview_front-90.0.webp")
        first = self.write_frame("preview_front-100.0.webp")
        second = self.write_frame("preview_front-101.5.webp")
        self.write_frame("preview_back-101.0.webp")
        self.write_frame("preview_front-not-a-time.webp")

        frames = list_recent_preview_frames(
            "front", 100.0, preview_dir=self.tmp_dir.name
        )

        self.assertEqual(
            frames,
            [(first, 100.0), (second, 101.5)],
        )
        self.assertNotIn(old, [path for path, _ in frames])

    def test_newest_frames_are_returned_in_time_order(self):
        paths = [
            self.write_frame(f"preview_front-{timestamp}.webp")
            for timestamp in range(100, 110)
        ]

        frames = list_recent_preview_frames(
            "front", 100.0, max_frames=4, preview_dir=self.tmp_dir.name
        )

        self.assertEqual(
            frames,
            [
                (paths[6], 106.0),
                (paths[7], 107.0),
                (paths[8], 108.0),
                (paths[9], 109.0),
            ],
        )

    def test_camera_name_with_dash_is_supported(self):
        frame = self.write_frame("preview_front-door-100.0.webp")

        frames = list_recent_preview_frames(
            "front-door", 100.0, preview_dir=self.tmp_dir.name
        )

        self.assertEqual(frames, [(frame, 100.0)])


if __name__ == "__main__":
    unittest.main()
