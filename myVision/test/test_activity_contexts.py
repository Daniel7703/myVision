"""Tests for the built-in activity context templates."""

import unittest

from myVision.activity_contexts import (
    ACTIVITY_CONTEXTS,
    activity_context_catalog,
    available_activity_context_names,
    resolve_activity_context,
)
from myVision.config.camera.review import ActivityContextEnum


class TestActivityContexts(unittest.TestCase):
    def test_every_enum_member_has_a_template(self):
        for member in ActivityContextEnum:
            with self.subTest(context=member.value):
                self.assertIn(member.value, ACTIVITY_CONTEXTS)

    def test_every_template_has_a_prompt(self):
        for name, context in ACTIVITY_CONTEXTS.items():
            with self.subTest(context=name):
                self.assertTrue(context.prompt.strip())
                self.assertEqual(context.name, name)
                self.assertTrue(context.title)
                self.assertTrue(context.description)

    def test_generic_template_has_no_residential_vocabulary(self):
        prompt = ACTIVITY_CONTEXTS["generic"].prompt.lower()

        for word in ("driveway", "porch", "package", "fence"):
            with self.subTest(word=word):
                self.assertNotIn(word, prompt)

    def test_resolves_builtin_by_name(self):
        context = resolve_activity_context("indoor_office")

        self.assertIsNotNone(context)
        self.assertEqual(context.name, "indoor_office")
        self.assertEqual(context.prompt, ACTIVITY_CONTEXTS["indoor_office"].prompt)

    def test_resolves_builtin_by_enum(self):
        context = resolve_activity_context(ActivityContextEnum.indoor_home)

        self.assertIsNotNone(context)
        self.assertEqual(context.name, "indoor_home")

    def test_resolves_custom_template(self):
        context = resolve_activity_context(
            "server_room", {"server_room": "Only staff may enter the server room."}
        )

        self.assertIsNotNone(context)
        self.assertEqual(context.prompt, "Only staff may enter the server room.")

    def test_builtin_wins_over_custom_template(self):
        context = resolve_activity_context(
            "retail", {"retail": "A custom retail prompt."}
        )

        self.assertIsNotNone(context)
        self.assertEqual(context.prompt, ACTIVITY_CONTEXTS["retail"].prompt)

    def test_unknown_name_returns_none(self):
        self.assertIsNone(resolve_activity_context("indoor_offce"))

    def test_none_name_returns_none(self):
        self.assertIsNone(resolve_activity_context(None))

    def test_subway_station_template_covers_transit_hazards(self):
        context = resolve_activity_context("subway_station")

        self.assertIsNotNone(context)
        self.assertEqual(context.name, "subway_station")
        self.assertIn("platform", context.prompt.lower())
        self.assertIn("track", context.prompt.lower())

        concerns = " ".join(context.concerns).lower()
        self.assertIn("track", concerns)
        self.assertIn("closing", concerns)
        self.assertIn("unattended", concerns)

    def test_subway_station_is_resolvable_from_enum(self):
        context = resolve_activity_context(ActivityContextEnum.subway_station)

        self.assertIsNotNone(context)
        self.assertEqual(context, ACTIVITY_CONTEXTS["subway_station"])

    def test_plaza_template_covers_crowd_hazards(self):
        context = resolve_activity_context("plaza")

        self.assertIsNotNone(context)
        self.assertEqual(context.name, "plaza")
        self.assertIn("crowd", context.prompt.lower())
        self.assertIn("unattended", context.prompt.lower())

        concerns = " ".join(context.concerns).lower()
        self.assertIn("unattended", concerns)
        self.assertIn("climb", concerns)
        self.assertIn("crowd", concerns)

    def test_road_traffic_template_covers_traffic_hazards(self):
        context = resolve_activity_context("road_traffic")

        self.assertIsNotNone(context)
        self.assertEqual(context.name, "road_traffic")
        self.assertIn("lane", context.prompt.lower())
        self.assertIn("shoulder", context.prompt.lower())

        concerns = " ".join(context.concerns).lower()
        self.assertIn("shoulder", concerns)
        self.assertIn("collision", concerns)

    def test_plaza_and_road_traffic_are_resolvable_from_enum(self):
        for member in (
            ActivityContextEnum.plaza,
            ActivityContextEnum.road_traffic,
        ):
            with self.subTest(context=member.value):
                self.assertEqual(
                    resolve_activity_context(member),
                    ACTIVITY_CONTEXTS[member.value],
                )

    def test_available_names_are_sorted_and_include_custom(self):
        names = available_activity_context_names({"zebra_zone": "text"})

        self.assertEqual(names, sorted(names))
        self.assertIn("zebra_zone", names)

        for name in ACTIVITY_CONTEXTS:
            self.assertIn(name, names)

    def test_catalog_lists_every_template_in_registration_order(self):
        catalog = activity_context_catalog()

        self.assertEqual([entry["name"] for entry in catalog], list(ACTIVITY_CONTEXTS))

        for entry in catalog:
            with self.subTest(context=entry["name"]):
                self.assertEqual(
                    set(entry), {"name", "title", "description", "prompt", "concerns"}
                )
                self.assertTrue(str(entry["prompt"]).strip())
                self.assertTrue(str(entry["title"]).strip())
                self.assertTrue(str(entry["description"]).strip())
                self.assertIsInstance(entry["concerns"], list)
                self.assertTrue(
                    all(isinstance(concern, str) for concern in entry["concerns"])
                )


if __name__ == "__main__":
    unittest.main()
