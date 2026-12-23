"""Tests for the parameter store of chat agent skills.

Every test writes into a temporary skills root, so nothing outside the test
touches the store of a real instance.
"""

import json
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from myVision.genai.agent_skills import (
    Skill,
    SkillParameterError,
    SkillRoot,
    load_skill,
)
from myVision.genai.skill_parameter_store import (
    PARAMS_DIRNAME,
    SkillParameterStoreError,
    params_path,
    read_parameter_values,
    store_root,
    validate_skill_name,
    write_parameter_values,
)
from myVision.test.test_skill_tools import write_stub_skill

ALL_TYPES = """parameters:
  - name: text
    type: string
    required: false
  - name: count
    type: integer
    required: false
  - name: ratio
    type: number
    required: false
  - name: flag
    type: boolean
    required: false
  - name: entries
    type: array
    required: false
  - name: mapping
    type: object
    required: false
"""

REQUIRED = """parameters:
  - name: threshold
    type: integer
    required: true
    minimum: 1
    maximum: 60
  - name: label
    type: string
    required: false
    choices:
      - front
      - back
"""

# Every value a declaration of these six types accepts, including the shapes
# that a careless reader or writer would lose: an empty object, a key that
# looks like a number, an empty string and a null member.
LEGAL_VALUES = {
    "text": "",
    "count": 0,
    "ratio": 1.5,
    "flag": False,
    "entries": [None, "", 0, {"1": None}],
    "mapping": {"1": "one", "007": "", "nested": {"a": None}, "empty": {}},
}


class ParameterStoreTestCase(unittest.TestCase):
    """A temporary user skills root every test of this module writes to."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="frigate-skill-params-")
        self.addCleanup(self._temporary.cleanup)
        self.base = Path(self._temporary.name)
        self.root = self.base / "chat_skills"
        self.root.mkdir()
        self.roots = (SkillRoot(self.root, "user"),)

    def write_skill(self, name: str, **kwargs: object) -> Skill:
        """Write one skill into the root of this test and load it."""
        kwargs.setdefault("capabilities", ())
        kwargs.setdefault("script", "")
        return write_stub_skill(self.root, name, **kwargs)

    def store(self) -> Path:
        """Return the directory of the store."""
        return self.root / PARAMS_DIRNAME

    def saved_file(self, name: str) -> Path:
        """Return the file that holds the values of one skill."""
        return self.store() / f"{name}.json"


class TestParameterStoreRoundTrip(ParameterStoreTestCase):
    """Task 3.4: a legal value is stored and read back exactly."""

    def test_nothing_saved_reads_as_no_values(self) -> None:
        self.write_skill("clip-notes", parameters=ALL_TYPES)

        self.assertEqual(read_parameter_values("clip-notes", root=self.root), {})
        self.assertFalse(self.store().exists())

    def test_every_declared_value_round_trips_exactly(self) -> None:
        skill = self.write_skill("clip-notes", parameters=ALL_TYPES)

        saved = write_parameter_values(skill, LEGAL_VALUES, root=self.root)

        self.assertEqual(saved.names, tuple(sorted(LEGAL_VALUES)))
        self.assertEqual(saved.path, self.saved_file("clip-notes"))
        self.assertGreater(saved.size, 0)

        read = read_parameter_values("clip-notes", root=self.root)
        self.assertEqual(read, LEGAL_VALUES)
        self.assertEqual(json.loads(json.dumps(read)), LEGAL_VALUES)

        # The shapes that a lossy reader or writer would change.
        self.assertIs(type(read["count"]), int)
        self.assertIs(read["flag"], False)
        self.assertIs(type(read["ratio"]), float)
        self.assertEqual(read["text"], "")
        self.assertEqual(read["entries"], [None, "", 0, {"1": None}])
        self.assertEqual(read["mapping"]["1"], "one")
        self.assertEqual(read["mapping"]["007"], "")
        self.assertIsNone(read["mapping"]["nested"]["a"])
        self.assertEqual(read["mapping"]["empty"], {})
        self.assertEqual(sorted(read["mapping"]), ["007", "1", "empty", "nested"])

    def test_the_store_file_is_private_to_the_user(self) -> None:
        skill = self.write_skill("clip-notes", parameters=ALL_TYPES)
        write_parameter_values(skill, LEGAL_VALUES, root=self.root)

        mode = self.saved_file("clip-notes").stat().st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)

    def test_a_declared_default_applies_while_nothing_is_saved(self) -> None:
        skill = self.write_skill(
            "clip-notes",
            parameters=(
                "parameters:\n"
                "  - name: threshold\n"
                "    type: integer\n"
                "    required: true\n"
                "    default: 5\n"
            ),
        )

        write_parameter_values(skill, {}, root=self.root)

        self.assertEqual(read_parameter_values("clip-notes", root=self.root), {})


class TestParameterStoreValidation(ParameterStoreTestCase):
    """Task 3.4: an illegal value is refused before anything is written."""

    def test_a_value_that_does_not_match_its_declaration_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)

        with self.assertRaises(SkillParameterError) as caught:
            write_parameter_values(skill, {"threshold": "twelve"}, root=self.root)

        self.assertEqual(caught.exception.parameter, "threshold")
        self.assertIn("threshold", str(caught.exception))
        self.assertNotIn("twelve", str(caught.exception))
        self.assertFalse(self.store().exists())

    def test_a_value_outside_the_declared_range_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)

        with self.assertRaises(SkillParameterError) as caught:
            write_parameter_values(skill, {"threshold": 500}, root=self.root)

        self.assertIn("at most", str(caught.exception))
        self.assertNotIn("500", str(caught.exception))

    def test_a_value_outside_the_declared_choices_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)

        with self.assertRaises(SkillParameterError) as caught:
            write_parameter_values(skill, {"label": "secret-value"}, root=self.root)

        self.assertEqual(caught.exception.parameter, "label")
        self.assertNotIn("secret-value", str(caught.exception))
        # The refused write left the saved values exactly as they were.
        self.assertEqual(
            read_parameter_values("clip-notes", root=self.root), {"threshold": 5}
        )

    def test_an_undeclared_name_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)

        with self.assertRaises(SkillParameterError) as caught:
            write_parameter_values(skill, {"unknown": 1}, root=self.root)

        self.assertEqual(caught.exception.parameter, "unknown")
        self.assertFalse(self.store().exists())

    def test_a_required_parameter_without_a_value_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)

        with self.assertRaises(SkillParameterError) as caught:
            write_parameter_values(skill, {}, root=self.root)

        self.assertEqual(caught.exception.parameter, "threshold")
        self.assertIn("required", str(caught.exception))
        self.assertFalse(self.store().exists())

    def test_a_non_finite_number_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=ALL_TYPES)

        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(SkillParameterError):
                    write_parameter_values(skill, {"ratio": value}, root=self.root)

        self.assertFalse(self.store().exists())

    def test_a_document_that_is_too_large_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=ALL_TYPES)

        with self.assertRaises(SkillParameterStoreError) as caught:
            write_parameter_values(skill, {"text": "x" * 100_000}, root=self.root)

        self.assertEqual(caught.exception.code, "too_large")
        self.assertFalse(self.store().exists())


class TestParameterStoreMerge(ParameterStoreTestCase):
    """Task 3.4: a write merges over the values that are already saved."""

    def test_a_submitted_value_is_merged_over_the_saved_values(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(
            skill, {"threshold": 5, "label": "front"}, root=self.root
        )

        write_parameter_values(skill, {"threshold": 9}, root=self.root)

        self.assertEqual(
            read_parameter_values("clip-notes", root=self.root),
            {"threshold": 9, "label": "front"},
        )

    def test_a_null_removes_a_saved_value(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(
            skill, {"threshold": 5, "label": "front"}, root=self.root
        )

        saved = write_parameter_values(skill, {"label": None}, root=self.root)

        self.assertEqual(saved.names, ("threshold",))
        self.assertEqual(
            read_parameter_values("clip-notes", root=self.root), {"threshold": 5}
        )

    def test_a_saved_value_for_a_parameter_the_skill_no_longer_declares_is_dropped(
        self,
    ) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(
            skill, {"threshold": 5, "label": "front"}, root=self.root
        )

        renamed = self.write_skill(
            "clip-notes",
            parameters=(
                "parameters:\n"
                "  - name: threshold\n"
                "    type: integer\n"
                "    required: true\n"
            ),
        )
        write_parameter_values(renamed, {"threshold": 7}, root=self.root)

        self.assertEqual(
            read_parameter_values("clip-notes", root=self.root), {"threshold": 7}
        )


class TestParameterStoreContainment(ParameterStoreTestCase):
    """Task 3.4: the store stays inside the user skills root."""

    def test_a_name_that_walks_out_of_the_root_is_refused(self) -> None:
        for name in (
            "",
            ".",
            "..",
            "../evil",
            "nested/name",
            "nested\\name",
            "/absolute",
            ".hidden",
            "with space",
            "x" * 65,
        ):
            with self.subTest(name=name):
                with self.assertRaises(SkillParameterStoreError) as caught:
                    validate_skill_name(name)

                self.assertEqual(caught.exception.code, "invalid_name")

        self.assertEqual(list(self.root.iterdir()), [])

    def test_a_store_directory_that_resolves_outside_the_root_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        outside = self.base / "outside"
        outside.mkdir()
        self.store().symlink_to(outside, target_is_directory=True)

        with self.assertRaises(SkillParameterStoreError) as caught:
            params_path(self.root, "clip-notes")

        self.assertEqual(caught.exception.code, "outside_root")

        with self.assertRaises(SkillParameterStoreError):
            write_parameter_values(skill, {"threshold": 5}, root=self.root)

        self.assertEqual(list(outside.iterdir()), [])

    def test_the_builtin_root_is_never_written(self) -> None:
        builtin = self.base / "builtin"
        directory = builtin / "clip-notes"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            "---\nname: clip-notes\ndescription: A builtin skill.\n"
            f"{REQUIRED}---\n\nThe body.\n",
            encoding="utf-8",
        )
        skill = load_skill(directory, root=builtin, source="builtin")
        user = self.base / "user"

        with patch(
            "myVision.genai.skill_parameter_store.user_skills_dir", return_value=user
        ):
            self.assertEqual(store_root(skill), user)
            write_parameter_values(skill, {"threshold": 5})

        self.assertEqual([entry.name for entry in builtin.iterdir()], ["clip-notes"])
        self.assertFalse((builtin / PARAMS_DIRNAME).exists())
        self.assertEqual(
            read_parameter_values("clip-notes", root=user), {"threshold": 5}
        )


class TestParameterStoreFailures(ParameterStoreTestCase):
    """Task 3.4: a failed write rolls back and leaves nothing behind."""

    def test_a_failed_replace_keeps_the_previous_values(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)
        before = self.saved_file("clip-notes").read_bytes()

        with patch(
            "myVision.genai.skill_parameter_store.os.replace",
            side_effect=OSError("the disk is full"),
        ):
            with self.assertRaises(SkillParameterStoreError) as caught:
                write_parameter_values(skill, {"threshold": 9}, root=self.root)

        self.assertEqual(caught.exception.code, "write_failed")
        self.assertEqual(self.saved_file("clip-notes").read_bytes(), before)
        self.assertEqual(
            read_parameter_values("clip-notes", root=self.root), {"threshold": 5}
        )
        self.assertEqual(
            sorted(entry.name for entry in self.store().iterdir()),
            ["clip-notes.json"],
        )

    def test_a_failed_first_write_leaves_no_file_and_no_directory(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)

        with patch(
            "myVision.genai.skill_parameter_store.os.replace",
            side_effect=OSError("the disk is full"),
        ):
            with self.assertRaises(SkillParameterStoreError):
                write_parameter_values(skill, {"threshold": 5}, root=self.root)

        self.assertFalse(self.store().exists())

    def test_a_corrupt_document_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)
        self.saved_file("clip-notes").write_text("{not json", encoding="utf-8")

        with self.assertRaises(SkillParameterStoreError) as caught:
            read_parameter_values("clip-notes", root=self.root)

        self.assertEqual(caught.exception.code, "invalid")
        # A write over a corrupt store is refused too, and changes nothing.
        with self.assertRaises(SkillParameterStoreError):
            write_parameter_values(skill, {"threshold": 9}, root=self.root)

        self.assertEqual(
            self.saved_file("clip-notes").read_text(encoding="utf-8"), "{not json"
        )

    def test_an_unsupported_document_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)

        for document in (
            {"version": 2, "values": {"threshold": 5}},
            {"version": True, "values": {"threshold": 5}},
            {"version": 1, "values": []},
            {"version": 1},
            [],
        ):
            with self.subTest(document=document):
                self.saved_file("clip-notes").write_text(
                    json.dumps(document), encoding="utf-8"
                )

                with self.assertRaises(SkillParameterStoreError) as caught:
                    read_parameter_values("clip-notes", root=self.root)

                self.assertEqual(caught.exception.code, "invalid")

    def test_a_document_with_a_non_finite_number_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=ALL_TYPES)
        write_parameter_values(skill, LEGAL_VALUES, root=self.root)
        self.saved_file("clip-notes").write_text(
            '{"version": 1, "values": {"ratio": NaN}}', encoding="utf-8"
        )

        with self.assertRaises(SkillParameterStoreError) as caught:
            read_parameter_values("clip-notes", root=self.root)

        self.assertEqual(caught.exception.code, "invalid")

    def test_a_document_that_is_too_large_is_not_read(self) -> None:
        skill = self.write_skill("clip-notes", parameters=ALL_TYPES)
        write_parameter_values(skill, LEGAL_VALUES, root=self.root)
        self.saved_file("clip-notes").write_text("x" * 100_000, encoding="utf-8")

        with self.assertRaises(SkillParameterStoreError) as caught:
            read_parameter_values("clip-notes", root=self.root)

        self.assertEqual(caught.exception.code, "too_large")

    def test_a_document_that_is_not_utf8_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)
        self.saved_file("clip-notes").write_bytes(b"\xff\xfe\x00")

        with self.assertRaises(SkillParameterStoreError) as caught:
            read_parameter_values("clip-notes", root=self.root)

        self.assertEqual(caught.exception.code, "invalid")

    def test_a_document_that_nests_too_deep_is_refused(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)
        self.saved_file("clip-notes").write_text(
            "[" * 30_000 + "]" * 30_000, encoding="utf-8"
        )

        with self.assertRaises(SkillParameterStoreError) as caught:
            read_parameter_values("clip-notes", root=self.root)

        self.assertEqual(caught.exception.code, "invalid")

    def test_a_failed_first_write_leaves_no_directory_behind(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        missing_root = self.base / "not-created-yet"

        with patch(
            "myVision.genai.skill_parameter_store.os.replace",
            side_effect=OSError("the disk is full"),
        ):
            with self.assertRaises(SkillParameterStoreError):
                write_parameter_values(skill, {"threshold": 5}, root=missing_root)

        self.assertFalse(missing_root.exists())

    def test_a_temporary_file_is_never_left_behind(self) -> None:
        skill = self.write_skill("clip-notes", parameters=REQUIRED)
        write_parameter_values(skill, {"threshold": 5}, root=self.root)
        write_parameter_values(skill, {"threshold": 9}, root=self.root)

        self.assertEqual(
            [
                entry.name
                for entry in self.store().iterdir()
                if entry.name != "clip-notes.json"
            ],
            [],
        )


if __name__ == "__main__":
    unittest.main()
