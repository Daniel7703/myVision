"""Tests for the Frigate-side capability catalog."""

import unittest
from unittest.mock import patch

from myVision.genai.skill_capabilities import (
    CAPABILITY_CATALOG,
    FILE_INPUTS,
    CapabilityInfo,
    capability_hints,
)


class TestCapabilityCatalog(unittest.TestCase):
    def test_every_entry_is_keyed_by_its_own_name(self):
        self.assertTrue(CAPABILITY_CATALOG)

        for name, info in CAPABILITY_CATALOG.items():
            with self.subTest(capability=name):
                self.assertEqual(info.name, name)

    def test_a_known_capability_is_told_apart_from_an_unknown_one(self):
        self.assertIn(FILE_INPUTS, CAPABILITY_CATALOG)

        hints = capability_hints([FILE_INPUTS])

        self.assertEqual(hints.unknown, ())
        self.assertEqual(hints.platform, CAPABILITY_CATALOG[FILE_INPUTS].platform_hints)
        self.assertEqual(
            hints.dependencies, CAPABILITY_CATALOG[FILE_INPUTS].dependency_hints
        )
        self.assertEqual(hints.ui_items, CAPABILITY_CATALOG[FILE_INPUTS].ui_items)


class TestCapabilityHints(unittest.TestCase):
    def test_a_known_capability_adds_its_hints(self):
        catalog = {
            "alpha": CapabilityInfo(
                name="alpha",
                platform_hints=("linux",),
                dependency_hints=("ffmpeg",),
                ui_items=("chat.preview",),
            )
        }

        with patch.dict(CAPABILITY_CATALOG, catalog, clear=True):
            hints = capability_hints(["alpha"])

        self.assertEqual(hints.platform, ("linux",))
        self.assertEqual(hints.dependencies, ("ffmpeg",))
        self.assertEqual(hints.ui_items, ("chat.preview",))
        self.assertEqual(hints.unknown, ())

    def test_an_unknown_capability_adds_no_hint(self):
        hints = capability_hints(["gpu_inference"])

        self.assertEqual(hints.platform, ())
        self.assertEqual(hints.dependencies, ())
        self.assertEqual(hints.ui_items, ())
        self.assertEqual(hints.unknown, ("gpu_inference",))

    def test_a_skill_without_capabilities_adds_no_hint(self):
        hints = capability_hints(())

        self.assertEqual(hints.platform, ())
        self.assertEqual(hints.dependencies, ())
        self.assertEqual(hints.ui_items, ())
        self.assertEqual(hints.unknown, ())

    def test_hints_of_several_capabilities_are_merged_without_duplicates(self):
        catalog = {
            "alpha": CapabilityInfo(
                name="alpha",
                platform_hints=("linux",),
                dependency_hints=("ffmpeg",),
                ui_items=("chat.preview",),
            ),
            "beta": CapabilityInfo(
                name="beta",
                platform_hints=("linux", "x86_64"),
                ui_items=("chat.preview", "chat.timeline"),
            ),
        }

        with patch.dict(CAPABILITY_CATALOG, catalog, clear=True):
            hints = capability_hints(["beta", "gamma", "alpha"])

        self.assertEqual(hints.platform, ("linux", "x86_64"))
        self.assertEqual(hints.dependencies, ("ffmpeg",))
        self.assertEqual(hints.ui_items, ("chat.preview", "chat.timeline"))
        self.assertEqual(hints.unknown, ("gamma",))


if __name__ == "__main__":
    unittest.main()
