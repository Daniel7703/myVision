"""Tests for agent permission mode gating and the always-allow policy."""

import json
import tempfile
import unittest
from pathlib import Path

from myVision.api.agent_permissions import (
    AlwaysAllowPolicy,
    exposed_tool_definitions,
    exposed_tool_specs,
    gate_tool_call,
    is_tool_exposed,
    normalize_mode,
)
from myVision.api.agent_tokens import FULL_MODE, READONLY_MODE
from myVision.genai.tool_registry import build_tool_specs, get_tool_definitions

WRITE_TOOLS = {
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


def _spec(name: str):
    for spec in build_tool_specs():
        if spec.name == name:
            return spec

    raise AssertionError(f"missing tool spec: {name}")


class TestPermissionModeFiltering(unittest.TestCase):
    def test_readonly_mode_hides_write_tools(self):
        specs = exposed_tool_specs(build_tool_specs(), READONLY_MODE)
        names = {spec.name for spec in specs}

        self.assertNotIn("set_camera_state", names)
        self.assertNotIn("start_camera_watch", names)
        self.assertNotIn("stop_camera_watch", names)
        self.assertNotIn("create_export", names)
        self.assertEqual(len(specs), len(build_tool_specs()) - len(WRITE_TOOLS))

    def test_full_mode_exposes_every_tool(self):
        specs = exposed_tool_specs(build_tool_specs(), FULL_MODE)

        self.assertEqual(
            [spec.name for spec in specs], [spec.name for spec in build_tool_specs()]
        )
        self.assertTrue(all(is_tool_exposed(spec, FULL_MODE) for spec in specs))

    def test_readonly_definitions_drop_write_tools(self):
        definitions = get_tool_definitions()
        filtered = exposed_tool_definitions(definitions, READONLY_MODE)
        names = {tool["function"]["name"] for tool in filtered}

        self.assertEqual(names & WRITE_TOOLS, set())
        self.assertEqual(len(filtered), len(definitions) - len(WRITE_TOOLS))

    def test_full_definitions_keep_write_tools(self):
        definitions = get_tool_definitions()

        self.assertEqual(exposed_tool_definitions(definitions, FULL_MODE), definitions)

    def test_readonly_mode_denies_write_tool_calls(self):
        for name in WRITE_TOOLS:
            with self.subTest(tool=name):
                self.assertEqual(
                    gate_tool_call(_spec(name), READONLY_MODE),
                    "denied",
                )

    def test_read_tools_run_without_approval(self):
        for name in (
            "search_objects",
            "get_event_video",
            "get_event_image",
            "get_recap",
        ):
            with self.subTest(tool=name):
                self.assertEqual(gate_tool_call(_spec(name), READONLY_MODE), "approved")
                self.assertEqual(gate_tool_call(_spec(name), FULL_MODE), "approved")

    def test_full_mode_write_tools_still_need_approval(self):
        for name in WRITE_TOOLS:
            with self.subTest(tool=name):
                self.assertEqual(
                    gate_tool_call(_spec(name), FULL_MODE),
                    "needs_approval",
                )

    def test_always_allowed_write_tool_is_approved(self):
        self.assertEqual(
            gate_tool_call(_spec("create_export"), FULL_MODE, always_allowed=True),
            "approved",
        )

    def test_always_allowed_does_not_unlock_readonly_mode(self):
        self.assertEqual(
            gate_tool_call(_spec("create_export"), READONLY_MODE, always_allowed=True),
            "denied",
        )

    def test_normalize_mode_defaults_to_readonly(self):
        self.assertEqual(normalize_mode(None), READONLY_MODE)
        self.assertEqual(normalize_mode("readonly"), READONLY_MODE)
        self.assertEqual(normalize_mode("full"), FULL_MODE)

        with self.assertRaises(ValueError):
            normalize_mode("everything")


class TestAlwaysAllowPolicy(unittest.TestCase):
    def setUp(self):
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.path = Path(self._tempdir.name) / "chat_always_allow.json"
        self.policy = AlwaysAllowPolicy(self.path)

    def test_allow_then_query_and_revoke(self):
        self.assertFalse(self.policy.is_allowed("alice", "create_export"))
        self.assertEqual(self.policy.allowed_tools("alice"), [])

        self.policy.allow("alice", "create_export")
        self.assertTrue(self.policy.is_allowed("alice", "create_export"))
        self.assertEqual(self.policy.allowed_tools("alice"), ["create_export"])

        self.assertTrue(self.policy.revoke("alice", "create_export"))
        self.assertFalse(self.policy.is_allowed("alice", "create_export"))
        self.assertEqual(self.policy.allowed_tools("alice"), [])

    def test_revoked_tool_requires_approval_again(self):
        spec = _spec("create_export")
        self.policy.allow("alice", "create_export")
        self.assertEqual(
            gate_tool_call(
                spec,
                FULL_MODE,
                always_allowed=self.policy.is_allowed("alice", spec.name),
            ),
            "approved",
        )

        self.policy.revoke("alice", "create_export")
        self.assertEqual(
            gate_tool_call(
                spec,
                FULL_MODE,
                always_allowed=self.policy.is_allowed("alice", spec.name),
            ),
            "needs_approval",
        )

    def test_revoke_unknown_tool_reports_false(self):
        self.assertFalse(self.policy.revoke("alice", "create_export"))

    def test_policy_is_scoped_per_user(self):
        self.policy.allow("alice", "create_export")

        self.assertTrue(self.policy.is_allowed("alice", "create_export"))
        self.assertFalse(self.policy.is_allowed("bob", "create_export"))
        self.assertEqual(self.policy.allowed_tools("bob"), [])

    def test_policy_survives_new_instance(self):
        self.policy.allow("alice", "create_export")
        self.policy.allow("alice", "set_camera_state")

        reloaded = AlwaysAllowPolicy(self.path)

        self.assertEqual(
            reloaded.allowed_tools("alice"),
            ["create_export", "set_camera_state"],
        )

    def test_invalid_entries_are_ignored(self):
        self.path.write_text(
            json.dumps(
                {
                    "users": {
                        "alice": ["create_export", 5, ""],
                        "bob": "create_export",
                    }
                }
            ),
            encoding="utf-8",
        )

        self.assertEqual(self.policy.allowed_tools("alice"), ["create_export"])
        self.assertNotIn("bob", self.policy._load())

    def test_unreadable_or_invalid_file_is_treated_as_empty(self):
        self.assertEqual(self.policy.allowed_tools("alice"), [])

        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.policy.allowed_tools("alice"), [])
        self.assertFalse(self.policy.is_allowed("alice", "create_export"))

    def test_empty_names_are_rejected(self):
        with self.assertRaises(ValueError):
            self.policy.allow("", "create_export")

        with self.assertRaises(ValueError):
            self.policy.allow("alice", "")

        with self.assertRaises(ValueError):
            self.policy.is_allowed("alice", "")


if __name__ == "__main__":
    unittest.main()
