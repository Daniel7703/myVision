"""Tests for the single-source chat tool registry."""

import asyncio
import json
import unittest
from types import SimpleNamespace

from myVision.api.chat import _execute_tool_internal, get_tools
from myVision.genai.skill_deployment import DEPLOYMENT_TOOL_NAME
from myVision.genai.tool_registry import (
    build_tool_specs,
    get_tool_definitions,
    get_tool_implementation,
    get_tool_implementation_names,
    get_write_tool_names,
    register_tool_implementation,
)

EXPECTED_TOOL_NAMES = {
    "get_video_attachment_frames",
    "search_objects",
    "get_categorized_object_names",
    "find_similar_objects",
    "set_camera_state",
    "get_live_context",
    "start_camera_watch",
    "stop_camera_watch",
    "get_profile_status",
    "get_recap",
    "get_export_cases",
    "create_export",
    "create_report",
    "get_event_video",
    "get_event_image",
    "get_camera_config",
    "get_camera_health",
    "apply_camera_trial",
    "end_camera_trial",
    "create_config_patch",
    "create_skill",
    "update_skill",
    "delete_skill",
}

EXPECTED_WRITE_TOOLS = {
    "set_camera_state",
    "start_camera_watch",
    "stop_camera_watch",
    "create_export",
    "create_report",
    "apply_camera_trial",
    "end_camera_trial",
    "create_config_patch",
    "create_skill",
    "update_skill",
    "delete_skill",
}


def _fake_request(semantic_search_enabled: bool = False) -> SimpleNamespace:
    """Build a minimal request stub for the tool list endpoint."""
    config = SimpleNamespace(
        semantic_search=SimpleNamespace(
            enabled=semantic_search_enabled,
            model="other",
        ),
        classification=SimpleNamespace(custom={}),
    )
    return SimpleNamespace(app=SimpleNamespace(frigate_config=config))


class TestToolRegistry(unittest.TestCase):
    def test_specs_mirror_definitions(self) -> None:
        specs = build_tool_specs()
        self.assertEqual(
            [spec.definition for spec in specs],
            get_tool_definitions(),
        )

    def test_spec_names_match_definitions(self) -> None:
        for spec in build_tool_specs():
            self.assertEqual(spec.name, spec.definition["function"]["name"])
            self.assertIn(spec.access, ("read", "write"))
            self.assertEqual(spec.is_write, spec.access == "write")

    def test_every_tool_has_exactly_one_implementation(self) -> None:
        self.assertEqual(
            {spec.name for spec in build_tool_specs()},
            EXPECTED_TOOL_NAMES,
        )
        # The deployment tool is only in the registry while deployment is
        # enabled, so its implementation is registered without being part of
        # the default specs.
        implemented = EXPECTED_TOOL_NAMES | {DEPLOYMENT_TOOL_NAME}
        self.assertEqual(get_tool_implementation_names(), implemented)

        for name in implemented:
            self.assertIsNotNone(
                get_tool_implementation(name),
                f"missing implementation for {name}",
            )

    def test_deployment_tool_is_a_write_tool_only_when_enabled(self) -> None:
        self.assertNotIn(
            DEPLOYMENT_TOOL_NAME, {spec.name for spec in build_tool_specs()}
        )

        specs = build_tool_specs(skill_deployment_enabled=True)
        names = {spec.name for spec in specs}

        self.assertEqual(names, EXPECTED_TOOL_NAMES | {DEPLOYMENT_TOOL_NAME})

        spec = next(spec for spec in specs if spec.name == DEPLOYMENT_TOOL_NAME)
        self.assertTrue(spec.is_write)
        self.assertEqual(
            {spec.name for spec in specs if spec.is_write},
            EXPECTED_WRITE_TOOLS | {DEPLOYMENT_TOOL_NAME},
        )
        self.assertEqual(
            spec.definition["function"]["parameters"]["required"],
            ["name"],
        )

    def test_write_tools_come_from_specs(self) -> None:
        self.assertEqual(
            {spec.name for spec in build_tool_specs() if spec.is_write},
            EXPECTED_WRITE_TOOLS,
        )
        self.assertEqual(
            get_write_tool_names(get_tool_definitions()),
            EXPECTED_WRITE_TOOLS,
        )

    def test_semantic_search_variant_keeps_implementations(self) -> None:
        specs = build_tool_specs(semantic_search_enabled=True)
        self.assertEqual({spec.name for spec in specs}, EXPECTED_TOOL_NAMES)

        search_objects = next(spec for spec in specs if spec.name == "search_objects")
        self.assertIn(
            "semantic_query",
            search_objects.definition["function"]["parameters"]["properties"],
        )

    def test_tools_endpoint_matches_registry(self) -> None:
        response = get_tools(_fake_request())
        payload = json.loads(response.body.decode("utf-8"))

        self.assertEqual(payload["tools"], get_tool_definitions())

    def test_tools_endpoint_matches_registry_with_semantic_search(self) -> None:
        response = get_tools(_fake_request(semantic_search_enabled=True))
        payload = json.loads(response.body.decode("utf-8"))

        self.assertEqual(
            payload["tools"],
            get_tool_definitions(semantic_search_enabled=True),
        )

    def test_registering_unknown_tool_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            register_tool_implementation("not_a_tool", lambda *args: None)

    def test_unknown_tool_dispatch_returns_error(self) -> None:
        result = asyncio.run(
            _execute_tool_internal("not_a_tool", {}, _fake_request(), ["front_door"])
        )
        self.assertEqual(result, {"error": "Unknown tool: not_a_tool"})


if __name__ == "__main__":
    unittest.main()
