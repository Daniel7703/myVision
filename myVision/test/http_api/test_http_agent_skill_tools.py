"""Tests for the chat agent skill authoring tools."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml
from fastapi import Request
from fastapi.responses import JSONResponse

from myVision.api.chat import (
    _execute_create_skill,
    _execute_delete_skill,
    _execute_update_skill,
)
from myVision.genai.agent_skill_store import SkillStoreError
from myVision.genai.agent_skills import SKILL_FILENAME
from myVision.test.http_api.base_http_test import BaseTestHttp


class TestAgentSkillTools(BaseTestHttp):
    def setUp(self):
        super().setUp(models=[])
        self.app = super().create_app()

        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.skills_root = Path(self.temp_dir.name) / "chat_skills"
        self.config_path = Path(self.temp_dir.name) / "config.yml"
        self.config_path.write_text(yaml.safe_dump(self.minimal_config))

        patches = [
            patch(
                "myVision.api.app.find_config_file",
                return_value=str(self.config_path),
            ),
            patch(
                "myVision.genai.agent_skills.CONFIG_DIR",
                self.temp_dir.name,
            ),
        ]
        for active in patches:
            active.start()
            self.addCleanup(active.stop)

    def _request(self, role: str = "admin", user: str = "alice") -> Request:
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/chat",
                "headers": [
                    (b"remote-user", user.encode()),
                    (b"remote-role", role.encode()),
                ],
                "query_string": b"",
                "app": self.app,
            }
        )

    def _create(self, role: str = "admin", name: str = "alpha"):
        return asyncio.run(
            _execute_create_skill(
                self._request(role=role),
                {
                    "name": name,
                    "description": "Use for driveway checks.",
                    "body": "Look at the latest event image.",
                },
                [],
            )
        )

    def _skill_file(self, name: str = "alpha") -> Path:
        return self.skills_root / name / SKILL_FILENAME

    def _set_enabled(self, values: list[str]) -> None:
        self.app.frigate_config.chat.skills.enabled = list(values)
        config = dict(self.minimal_config)
        config["chat"] = {"skills": {"enabled": list(values)}}
        self.config_path.write_text(yaml.safe_dump(config))

    def test_create_update_delete_round_trip(self):
        created = self._create()

        self.assertTrue(created["success"])
        self.assertEqual(created["action"], "create")
        self.assertEqual(created["name"], "alpha")
        self.assertTrue(created["enabled"])
        self.assertIn("Use for driveway checks.", self._skill_file().read_text())

        updated = asyncio.run(
            _execute_update_skill(
                self._request(),
                {"name": "alpha", "body": "Use the snapshot instead."},
                [],
            )
        )
        self.assertTrue(updated["success"])
        self.assertEqual(updated["action"], "update")
        self.assertTrue(
            self._skill_file().read_text().endswith("Use the snapshot instead.\n")
        )

        deleted = asyncio.run(
            _execute_delete_skill(self._request(), {"name": "alpha"}, [])
        )
        self.assertTrue(deleted["success"])
        self.assertEqual(deleted["action"], "delete")
        self.assertFalse(self._skill_file().exists())

    def test_create_rejects_duplicate_and_invalid_names(self):
        self._create()

        duplicate = self._create()
        self.assertFalse(duplicate["success"])
        self.assertEqual(duplicate["code"], "conflict")

        invalid = self._create(name="../escape")
        self.assertFalse(invalid["success"])
        self.assertEqual(invalid["field"], "name")
        self.assertFalse((self.skills_root / ".." / "escape").exists())

    def test_a_process_skill_cannot_be_created_through_the_tools(self):
        for arguments, code in (
            (
                {
                    "name": "alpha",
                    "description": "Use for driveway checks.",
                    "body": "Look at the latest event image.",
                    "capabilities": ["frames"],
                },
                "unsupported_argument",
            ),
            (
                {
                    "name": "alpha",
                    "description": "Use for driveway checks.",
                    "body": "Steps.\n\ncapabilities:\n  - frames\n",
                },
                "capability_declaration",
            ),
            (
                {
                    "name": "alpha",
                    "description": "Use for driveway checks.",
                    "body": "#!/usr/bin/env python3\nprint('hello')\n",
                },
                "executable_content",
            ),
        ):
            with self.subTest(code=code):
                result = asyncio.run(
                    _execute_create_skill(self._request(), arguments, [])
                )

                self.assertFalse(result["success"])
                self.assertEqual(result["code"], code)
                self.assertFalse(self._skill_file().exists())

        updated = asyncio.run(
            _execute_update_skill(
                self._request(),
                {"name": "alpha", "body": "Body.", "capabilities": ["frames"]},
                [],
            )
        )
        self.assertFalse(updated["success"])
        self.assertEqual(updated["code"], "unsupported_argument")
        self.assertFalse(self._skill_file().exists())

        deleted = asyncio.run(
            _execute_delete_skill(
                self._request(), {"name": "alpha", "capabilities": ["frames"]}, []
            )
        )
        self.assertFalse(deleted["success"])
        self.assertEqual(deleted["code"], "unsupported_argument")

    def test_update_and_delete_missing_skills_are_structured_errors(self):
        updated = asyncio.run(
            _execute_update_skill(
                self._request(),
                {"name": "missing", "body": "Body."},
                [],
            )
        )
        self.assertFalse(updated["success"])
        self.assertEqual(updated["code"], "not_found")
        self.assertEqual(updated["field"], "name")

        deleted = asyncio.run(
            _execute_delete_skill(self._request(), {"name": "missing"}, [])
        )
        self.assertTrue(deleted["success"])

    def test_non_admin_is_rejected_for_every_action(self):
        for handler, arguments in (
            (
                _execute_create_skill,
                {
                    "name": "alpha",
                    "description": "Description.",
                    "body": "Body.",
                },
            ),
            (_execute_update_skill, {"name": "alpha", "body": "Body."}),
            (_execute_delete_skill, {"name": "alpha"}),
        ):
            with self.subTest(handler=handler.__name__):
                result = asyncio.run(
                    handler(self._request(role="viewer"), arguments, [])
                )
                self.assertIn("Admin", result["error"])

        self.assertFalse(self._skill_file().exists())

    def test_create_with_default_enabled_list_does_not_write_config(self):
        with patch("myVision.api.chat.apply_config_set") as apply:
            result = self._create()

        self.assertTrue(result["success"])
        apply.assert_not_called()
        self.assertTrue(self._skill_file().exists())

    def test_create_appends_to_a_non_empty_enabled_list(self):
        self._set_enabled(["existing"])

        result = self._create()

        self.assertTrue(result["success"])
        self.assertTrue(result["enabled"])
        written = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(
            written["chat"]["skills"]["enabled"],
            ["existing", "alpha"],
        )
        self.assertEqual(
            self.app.frigate_config.chat.skills.enabled,
            ["existing", "alpha"],
        )

    def test_delete_removes_the_name_from_the_enabled_list(self):
        self._set_enabled(["existing", "alpha"])
        self.skills_root.mkdir(parents=True)
        (self.skills_root / "alpha").mkdir()
        self._skill_file().write_text(
            "---\nname: alpha\ndescription: Description.\n---\n\nBody.\n"
        )

        result = asyncio.run(
            _execute_delete_skill(self._request(), {"name": "alpha"}, [])
        )

        self.assertTrue(result["success"])
        written = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(written["chat"]["skills"]["enabled"], ["existing"])
        self.assertFalse(self._skill_file().exists())

    def test_config_failure_rolls_back_a_created_skill(self):
        self._set_enabled(["existing"])

        with patch(
            "myVision.api.chat.apply_config_set",
            return_value=JSONResponse(
                status_code=500,
                content={"success": False, "message": "Config is read-only."},
            ),
        ):
            result = self._create()

        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "config_write_failed")
        self.assertEqual(result["error"], "Config is read-only.")
        self.assertFalse(self._skill_file().exists())

    def test_delete_file_failure_restores_the_enabled_list(self):
        self._set_enabled(["existing", "alpha"])
        self.skills_root.mkdir(parents=True)
        (self.skills_root / "alpha").mkdir()
        self._skill_file().write_text(
            "---\nname: alpha\ndescription: Description.\n---\n\nBody.\n"
        )

        with patch(
            "myVision.api.chat.delete_skill",
            side_effect=SkillStoreError("Could not delete", code="delete_failed"),
        ):
            result = asyncio.run(
                _execute_delete_skill(self._request(), {"name": "alpha"}, [])
            )

        self.assertFalse(result["success"])
        self.assertEqual(result["code"], "delete_failed")
        written = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(
            written["chat"]["skills"]["enabled"],
            ["existing", "alpha"],
        )
        self.assertTrue(self._skill_file().exists())

    def test_hint_is_added_only_when_the_sidecar_root_differs(self):
        with patch.dict(
            "os.environ",
            {"FRIGATE_HARNESS_SKILLS_DIRS": "/srv/other-skills"},
        ):
            result = self._create(name="alpha")

        self.assertIn("hint", result)
        self.assertIn("Mount", result["hint"])

        with patch.dict(
            "os.environ",
            {"FRIGATE_HARNESS_SKILLS_DIRS": str(self.skills_root)},
        ):
            same = self._create(name="beta")

        self.assertNotIn("hint", same)


if __name__ == "__main__":
    unittest.main()
