"""Tests for creating, updating and deleting chat agent skills."""

import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from myVision.genai.agent_skill_store import (
    SKILL_BODY_MAX_BYTES,
    SKILL_DELETE_ARGUMENTS,
    SKILL_WRITE_ARGUMENTS,
    SkillStoreError,
    build_skill_document,
    create_skill,
    delete_skill,
    log_skill_action,
    reject_unsupported_arguments,
    update_skill,
)
from myVision.genai.agent_skills import SKILL_FILENAME, load_skill, parse_front_matter


class TestSkillValidation(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.user_root = Path(self.temp_dir.name) / "chat_skills"
        self.builtin_root = Path(self.temp_dir.name) / "skills"
        self.builtin_root.mkdir()

    def test_create_writes_generated_front_matter(self):
        mutation = create_skill(
            "driveway-watch",
            " Watch the driveway: cars and people. ",
            " Look at the image.\nThen answer. ",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )

        self.assertEqual(mutation.name, "driveway-watch")
        skill_file = self.user_root / "driveway-watch" / SKILL_FILENAME
        text = skill_file.read_text()
        self.assertTrue(text.startswith("---\n"))
        self.assertTrue(text.endswith("Look at the image.\nThen answer.\n"))
        self.assertIn("description:", text)
        self.assertIn("Watch the driveway: cars and people.", text)
        self.assertEqual(
            parse_front_matter(text)["name"],
            "driveway-watch",
        )
        self.assertEqual(
            stat.S_IMODE(skill_file.stat().st_mode),
            0o644,
        )

    def test_invalid_names_are_rejected(self):
        for name in (
            "",
            ".hidden",
            "../escape",
            "two words",
            "slash/name",
            "back\\slash",
            "a" * 65,
        ):
            with self.subTest(name=name):
                with self.assertRaisesRegex(Exception, "name"):
                    create_skill(
                        name,
                        "description",
                        "body",
                        user_root=self.user_root,
                        builtin_root=self.builtin_root,
                    )

        self.assertFalse(self.user_root.exists())

    def test_description_is_required_and_bounded(self):
        for description in ("", "   ", "x" * 501):
            with self.subTest(description=description[:10]):
                with self.assertRaisesRegex(Exception, "description"):
                    create_skill(
                        "valid",
                        description,
                        "body",
                        user_root=self.user_root,
                        builtin_root=self.builtin_root,
                    )

    def test_body_is_required_bounded_and_rejects_nul(self):
        for body in ("", "   ", "x" * (SKILL_BODY_MAX_BYTES + 1), "a\x00b"):
            with self.subTest(body=body[:10]):
                with self.assertRaisesRegex(Exception, "body"):
                    create_skill(
                        "valid",
                        "description",
                        body,
                        user_root=self.user_root,
                        builtin_root=self.builtin_root,
                    )

    def test_document_size_limit_is_enforced(self):
        with self.assertRaisesRegex(Exception, "at most 131072 bytes"):
            build_skill_document("valid", "description", "x" * 140000)


class TestSkillFiles(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        self.user_root = root / "chat_skills"
        self.builtin_root = root / "skills"
        self.builtin_root.mkdir()

    def _create(self, name="alpha", body="Original body."):
        return create_skill(
            name,
            "Original description.",
            body,
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )

    def test_replace_failure_keeps_the_original(self):
        self._create()
        skill_file = self.user_root / "alpha" / SKILL_FILENAME
        original = skill_file.read_text()

        with patch(
            "myVision.genai.agent_skill_store.os.replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaisesRegex(Exception, "Could not write"):
                update_skill(
                    "alpha",
                    body="Replacement body.",
                    user_root=self.user_root,
                    builtin_root=self.builtin_root,
                )

        self.assertEqual(skill_file.read_text(), original)
        self.assertEqual(
            [entry.name for entry in skill_file.parent.iterdir()],
            [SKILL_FILENAME],
        )

    def test_create_failure_leaves_no_directory_or_temp_file(self):
        with patch(
            "myVision.genai.agent_skill_store.os.replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaisesRegex(Exception, "Could not write"):
                self._create()

        self.assertFalse((self.user_root / "alpha").exists())
        self.assertFalse(
            list(self.user_root.glob("alpha/.SKILL.md.tmp-*"))
            if self.user_root.exists()
            else []
        )

    def test_create_conflicts_with_both_roots(self):
        self._create("user-skill")
        builtin_skill = self.builtin_root / "builtin-skill"
        builtin_skill.mkdir()
        (builtin_skill / SKILL_FILENAME).write_text(
            "---\nname: builtin-skill\ndescription: Ships with Frigate\n---\n\nBody\n"
        )

        for name in ("user-skill", "builtin-skill"):
            with self.subTest(name=name):
                with self.assertRaisesRegex(Exception, "already exists"):
                    self._create(name)

    def test_update_preserves_unprovided_fields(self):
        self._create()

        update_skill(
            "alpha",
            description="New description.",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )

        text = (self.user_root / "alpha" / SKILL_FILENAME).read_text()
        self.assertIn("description: New description.", text)
        self.assertIn("Original body.", text)

        update_skill(
            "alpha",
            body="New body.",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )
        text = (self.user_root / "alpha" / SKILL_FILENAME).read_text()
        self.assertIn("description: New description.", text)
        self.assertTrue(text.endswith("New body.\n"))

    def test_update_requires_a_field(self):
        self._create()

        with self.assertRaisesRegex(Exception, "description or body"):
            update_skill(
                "alpha",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

    def test_update_rejects_missing_and_builtin_only_skills(self):
        with self.assertRaisesRegex(Exception, "No user skill"):
            update_skill(
                "missing",
                body="Body.",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        builtin_skill = self.builtin_root / "builtin"
        builtin_skill.mkdir()
        (builtin_skill / SKILL_FILENAME).write_text(
            "---\nname: builtin\ndescription: Builtin\n---\n\nBody\n"
        )

        with self.assertRaisesRegex(Exception, "ships with the application"):
            update_skill(
                "builtin",
                body="Body.",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertTrue((builtin_skill / SKILL_FILENAME).is_file())

    def test_delete_removes_the_skill_and_is_idempotent(self):
        self._create()
        mutation = delete_skill(
            "alpha",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )

        self.assertEqual(mutation.action, "delete")
        self.assertFalse((self.user_root / "alpha").exists())

        delete_skill(
            "alpha",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
        )
        self.assertFalse((self.user_root / "alpha").exists())

    def test_delete_rejects_builtin_only(self):
        builtin_skill = self.builtin_root / "builtin"
        builtin_skill.mkdir()
        (builtin_skill / SKILL_FILENAME).write_text(
            "---\nname: builtin\ndescription: Builtin\n---\n\nBody\n"
        )

        with self.assertRaisesRegex(Exception, "ships with the application"):
            delete_skill(
                "builtin",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertTrue((builtin_skill / SKILL_FILENAME).is_file())

    def test_delete_rejects_extra_files(self):
        self._create()
        extra = self.user_root / "alpha" / "notes.txt"
        extra.write_text("keep me")

        with self.assertRaisesRegex(Exception, "notes.txt"):
            delete_skill(
                "alpha",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertTrue((self.user_root / "alpha" / SKILL_FILENAME).is_file())
        self.assertTrue(extra.is_file())

    def test_delete_failure_keeps_the_directory(self):
        self._create()
        skill_file = self.user_root / "alpha" / SKILL_FILENAME

        with patch.object(Path, "unlink", side_effect=OSError("busy")):
            with self.assertRaisesRegex(Exception, "Could not delete"):
                delete_skill(
                    "alpha",
                    user_root=self.user_root,
                    builtin_root=self.builtin_root,
                )

        self.assertTrue(skill_file.is_file())
        self.assertEqual(os.path.basename(skill_file.parent), "alpha")


class TestSkillAudit(unittest.TestCase):
    def test_success_log_has_fields_and_no_content(self):
        with self.assertLogs(
            "myVision.genai.agent_skill_store", level="INFO"
        ) as captured:
            log_skill_action(
                "create",
                operator="alice",
                name="alpha",
                success=True,
                body_bytes=123,
            )

        output = "\n".join(captured.output)
        self.assertIn("operator=alice", output)
        self.assertIn("action=create", output)
        self.assertIn("name=alpha", output)
        self.assertIn("result=success", output)
        self.assertIn("body_bytes=123", output)

    def test_failure_log_has_reason_and_no_content(self):
        with self.assertLogs(
            "myVision.genai.agent_skill_store", level="WARNING"
        ) as captured:
            log_skill_action(
                "delete",
                operator="alice",
                name="alpha",
                success=False,
                reason="extra files",
            )

        output = "\n".join(captured.output)
        self.assertIn("operator=alice", output)
        self.assertIn("action=delete", output)
        self.assertIn("name=alpha", output)
        self.assertIn("result=failure", output)
        self.assertIn("reason=extra files", output)


class TestPromptOnlyWrites(unittest.TestCase):
    """The write tools only ever produce a prompt skill."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        self.user_root = root / "chat_skills"
        self.builtin_root = root / "skills"
        self.builtin_root.mkdir()

    def _create(self, **unsupported):
        return create_skill(
            "alpha",
            "Original description.",
            "Original body.",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
            **unsupported,
        )

    def _update(self, **changes):
        return update_skill(
            "alpha",
            user_root=self.user_root,
            builtin_root=self.builtin_root,
            **changes,
        )

    def _write_existing(self, front_matter: str) -> None:
        directory = self.user_root / "alpha"
        directory.mkdir(parents=True)
        (directory / SKILL_FILENAME).write_text(
            f"---\n{front_matter}\n---\n\nOriginal body.\n", encoding="utf-8"
        )

    def _snapshot(self) -> dict[str, bytes | None]:
        """Return every path below the user root, with the content of a file."""
        if not self.user_root.exists():
            return {}

        return {
            str(path.relative_to(self.user_root)): (
                path.read_bytes() if path.is_file() else None
            )
            for path in sorted(self.user_root.rglob("*"))
        }

    def test_a_created_skill_loads_as_a_prompt_skill(self):
        self._create()
        directory = self.user_root / "alpha"

        skill = load_skill(directory, root=self.user_root, source="user")

        self.assertEqual(skill.kind, "prompt")
        self.assertEqual(skill.capabilities, ())
        self.assertEqual(skill.parameters, ())
        self.assertIsNone(skill.version)
        self.assertEqual(
            [entry.name for entry in directory.iterdir()], [SKILL_FILENAME]
        )
        self.assertNotIn("capabilities", parse_front_matter(skill.path.read_text()))

    def test_a_capability_declaration_in_the_body_is_rejected(self):
        for body in (
            "Steps.\n\ncapabilities:\n  - frames\n",
            "---\ncapabilities: [frames]\n---\n\nSteps.\n",
            "  capabilities: [frames]\n",
            "- capabilities: frames\n",
        ):
            with self.subTest(body=body):
                with self.assertRaises(SkillStoreError) as caught:
                    create_skill(
                        "alpha",
                        "Original description.",
                        body,
                        user_root=self.user_root,
                        builtin_root=self.builtin_root,
                    )

                self.assertEqual(caught.exception.field, "body")
                self.assertEqual(caught.exception.code, "capability_declaration")
                self.assertEqual(self._snapshot(), {})

    def test_a_capability_declaration_in_the_description_is_rejected(self):
        with self.assertRaises(SkillStoreError) as caught:
            create_skill(
                "alpha",
                "Does things.\ncapabilities: [frames]",
                "Original body.",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertEqual(caught.exception.field, "description")
        self.assertEqual(self._snapshot(), {})

    def test_an_executable_body_is_rejected(self):
        with self.assertRaises(SkillStoreError) as caught:
            create_skill(
                "alpha",
                "Original description.",
                "#!/usr/bin/env python3\nprint('hello')\n",
                user_root=self.user_root,
                builtin_root=self.builtin_root,
            )

        self.assertEqual(caught.exception.code, "executable_content")
        self.assertEqual(self._snapshot(), {})

    def test_an_unsupported_argument_is_rejected(self):
        for argument in (
            "capabilities",
            "parameters",
            "version",
            "entrypoint",
            "executable",
            "files",
            "type",
        ):
            with self.subTest(argument=argument):
                with self.assertRaises(SkillStoreError) as caught:
                    self._create(**{argument: ["frames"]})

                self.assertEqual(caught.exception.code, "unsupported_argument")
                self.assertEqual(caught.exception.field, argument)
                self.assertEqual(self._snapshot(), {})

    def test_an_update_with_an_unsupported_argument_changes_nothing(self):
        self._create()
        before = self._snapshot()

        with self.assertRaises(SkillStoreError) as caught:
            self._update(body="New body.", capabilities=["frames"])

        self.assertEqual(caught.exception.code, "unsupported_argument")
        self.assertEqual(self._snapshot(), before)

    def test_an_update_of_a_skill_that_declares_an_extension_field_is_rejected(self):
        for front_matter in (
            "name: alpha\ndescription: Original description.\ncapabilities:\n  - frames",
            'name: alpha\ndescription: Original description.\nversion: "1.2.0"',
            "name: alpha\n"
            "description: Original description.\n"
            "parameters:\n"
            "  - name: threshold\n"
            "    type: number\n"
            "    required: false",
        ):
            with self.subTest(front_matter=front_matter):
                shutil.rmtree(self.user_root, ignore_errors=True)
                self._write_existing(front_matter)
                before = self._snapshot()

                for changes in ({"body": "New body."}, {"description": "New one."}):
                    with self.subTest(changes=changes):
                        with self.assertRaises(SkillStoreError) as caught:
                            self._update(**changes)

                        self.assertEqual(caught.exception.code, "extended_manifest")
                        self.assertEqual(self._snapshot(), before)

    def test_the_argument_guard_only_accepts_the_documented_arguments(self):
        reject_unsupported_arguments(
            {"name": "alpha", "description": "d", "body": "b"}, SKILL_WRITE_ARGUMENTS
        )
        reject_unsupported_arguments({"name": "alpha"}, SKILL_DELETE_ARGUMENTS)

        for arguments, allowed in (
            ({"name": "alpha", "capabilities": []}, SKILL_WRITE_ARGUMENTS),
            ({"name": "alpha", "body": "b"}, SKILL_DELETE_ARGUMENTS),
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(SkillStoreError) as caught:
                    reject_unsupported_arguments(arguments, allowed)

                self.assertEqual(caught.exception.code, "unsupported_argument")


if __name__ == "__main__":
    unittest.main()
