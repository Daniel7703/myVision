"""Tests for the runtime skills of the chat agent."""

import asyncio
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from joserfc.jwk import OctKey

from myVision.api import chat_harness
from myVision.api.chat_harness import (
    HarnessSettings,
    HarnessUnavailable,
    RunRegistry,
    resolve_enabled_skills,
)
from myVision.api.defs.request.chat_body import ChatCompletionRequest
from myVision.api.defs.request.chat_body import ChatMessage as WireMessage
from myVision.config.chat import ChatConfig
from myVision.const import CONFIG_DIR
from myVision.genai.agent_skills import (
    SKILL_FILENAME,
    SKIP_DIRS,
    SkillError,
    SkillParameterError,
    SkillRoot,
    builtin_skills_dir,
    default_roots,
    discover_skills,
    load_skill,
    parse_front_matter,
    skill_dir,
    user_skills_dir,
    validate_parameter_value,
    validate_parameter_values,
)

VALID = """---
name: {name}
description: {description}
---

# Body

Steps go here.
"""

DOCS = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "docs"
    / "configuration"
    / "genai"
    / "config.md"
)


def _write(root: Path, name: str, text: str) -> Path:
    """Write a skill directory and return it."""
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / SKILL_FILENAME).write_text(text, encoding="utf-8")
    return directory


def _skill(root: Path, name: str, description: str = "What it does.") -> Path:
    """Write a valid skill directory and return it."""
    return _write(root, name, VALID.format(name=name, description=description))


def _manifest(
    root: Path, name: str, front_matter: str, body: str = "# Body\n\nSteps go here.\n"
) -> Path:
    """Write a skill directory with the given front matter and return it."""
    return _write(root, name, f"---\n{front_matter}\n---\n\n{body}")


class TestFrontMatter(unittest.TestCase):
    """The front matter of a skill file."""

    def test_a_fenced_mapping_is_parsed(self) -> None:
        front_matter = parse_front_matter(VALID.format(name="a", description="b"))

        self.assertEqual(front_matter, {"name": "a", "description": "b"})

    def test_a_file_without_front_matter_is_rejected(self) -> None:
        with self.assertRaises(SkillError):
            parse_front_matter("# Body only\n")

        with self.assertRaises(SkillError):
            parse_front_matter("")

    def test_an_unclosed_front_matter_is_rejected(self) -> None:
        with self.assertRaises(SkillError):
            parse_front_matter("---\nname: a\ndescription: b\n")

    def test_invalid_yaml_is_rejected(self) -> None:
        with self.assertRaises(SkillError):
            parse_front_matter("---\nname: [a\n---\n")

    def test_a_front_matter_that_is_not_a_mapping_is_rejected(self) -> None:
        with self.assertRaises(SkillError):
            parse_front_matter("---\n- name\n- description\n---\n")


class TestLoadSkill(unittest.TestCase):
    """One skill directory, read and validated."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def test_a_valid_skill_loads(self) -> None:
        directory = _skill(self.root, "event-review", "Review what a camera saw.")

        skill = load_skill(directory, root=self.root, source="user")

        self.assertEqual(skill.name, "event-review")
        self.assertEqual(skill.description, "Review what a camera saw.")
        self.assertEqual(skill.path, directory / SKILL_FILENAME)
        self.assertEqual(skill.root, self.root)
        self.assertEqual(skill.source, "user")

    def test_the_directory_names_the_skill(self) -> None:
        directory = _write(
            self.root,
            "night-watch",
            VALID.format(name="something-else", description="What it does."),
        )

        skill = load_skill(directory, root=self.root, source="builtin")

        self.assertEqual(skill.name, "night-watch")

    def test_a_missing_description_is_rejected(self) -> None:
        directory = _write(self.root, "broken", "---\nname: broken\n---\n\n# Body\n")

        with self.assertRaises(SkillError) as caught:
            load_skill(directory, root=self.root, source="user")

        self.assertIn("description", str(caught.exception))

    def test_a_missing_name_is_rejected(self) -> None:
        directory = _write(
            self.root, "broken", "---\ndescription: What it does.\n---\n"
        )

        with self.assertRaises(SkillError) as caught:
            load_skill(directory, root=self.root, source="user")

        self.assertIn("name", str(caught.exception))

    def test_an_empty_field_is_rejected(self) -> None:
        for text in (
            "---\nname: broken\ndescription: '   '\n---\n",
            "---\nname: broken\ndescription: 7\n---\n",
            "---\nname: broken\ndescription:\n---\n",
        ):
            with self.subTest(text=text):
                directory = _write(self.root, "broken", text)

                with self.assertRaises(SkillError):
                    load_skill(directory, root=self.root, source="user")

    def test_a_directory_without_a_skill_file_is_rejected(self) -> None:
        directory = self.root / "empty"
        directory.mkdir()

        with self.assertRaises(SkillError) as caught:
            load_skill(directory, root=self.root, source="user")

        self.assertIn(SKILL_FILENAME, str(caught.exception))


class TestShippedSkills(unittest.TestCase):
    """The skills that ship with Frigate and the roots that are scanned."""

    def test_the_repository_ships_a_valid_skill(self) -> None:
        root = SkillRoot(builtin_skills_dir(), "builtin")
        found = discover_skills((root,))

        self.assertEqual(found.problems, [])
        self.assertGreaterEqual(len(found.skills), 1)

        for skill in found.skills:
            with self.subTest(skill=skill.name):
                self.assertEqual(skill.source, "builtin")
                self.assertEqual(skill.path.parent.name, skill.name)
                self.assertEqual(skill.root, builtin_skills_dir())
                self.assertTrue(skill.description.strip())

    def test_camera_tuning_skill_is_discoverable_and_valid(self) -> None:
        root = SkillRoot(builtin_skills_dir(), "builtin")
        found = discover_skills((root,), enabled=["camera-tuning"])

        self.assertEqual(found.problems, [])
        self.assertEqual(found.names(), ["camera-tuning"])

        skill = found.skills[0]
        front_matter = parse_front_matter(skill.path.read_text(encoding="utf-8"))
        self.assertEqual(front_matter["name"], "camera-tuning")
        self.assertIn("tune", front_matter["description"].lower())
        self.assertIn("apply_camera_trial", skill.path.read_text(encoding="utf-8"))

    def test_video_analysis_skill_is_discoverable_and_valid(self) -> None:
        root = SkillRoot(builtin_skills_dir(), "builtin")
        found = discover_skills((root,), enabled=["video-analysis"])

        self.assertEqual(found.problems, [])
        self.assertEqual(found.names(), ["video-analysis"])

        skill = found.skills[0]
        front_matter = parse_front_matter(skill.path.read_text(encoding="utf-8"))
        self.assertEqual(front_matter["name"], "video-analysis")
        self.assertIn("video", front_matter["description"].lower())
        body = skill.path.read_text(encoding="utf-8")
        self.assertIn("get_video_attachment_frames", body)
        self.assertIn("8 frames per minute", body)
        self.assertIn("120", body)

    def test_the_user_root_comes_first_and_is_dedicated(self) -> None:
        roots = default_roots()

        self.assertEqual([root.source for root in roots], ["user", "builtin"])
        self.assertEqual(roots[0].path, user_skills_dir())
        self.assertEqual(roots[1].path, builtin_skills_dir())
        self.assertEqual(user_skills_dir(), Path(CONFIG_DIR) / "chat_skills")
        self.assertNotEqual(user_skills_dir(), Path(CONFIG_DIR))


class TestDiscovery(unittest.TestCase):
    """Scanning the roots for the skills a run may use."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def _roots(self, *names: str) -> tuple[SkillRoot, ...]:
        if not names:
            return (SkillRoot(self.root, "user"),)

        return tuple(SkillRoot(self.root / name, "user") for name in names)

    def test_nested_skills_are_found(self) -> None:
        _skill(self.root / "a", "one")
        _skill(self.root / "a" / "group", "two")

        found = discover_skills(self._roots("a"))

        # the scan walks directories in name order, so `group/two` comes first
        self.assertEqual(found.names(), ["two", "one"])

    def test_a_skill_owns_everything_below_it(self) -> None:
        directory = _skill(self.root, "outer")
        _skill(directory, "inner")

        found = discover_skills(self._roots())

        self.assertEqual(found.names(), ["outer"])

    def test_output_and_hidden_directories_are_skipped(self) -> None:
        _skill(self.root, "kept")

        for skipped in (*SKIP_DIRS, ".hidden"):
            _skill(self.root / skipped, "dropped")

        found = discover_skills(self._roots())

        self.assertEqual(found.names(), ["kept"])

    def test_a_broken_skill_does_not_take_the_others_down(self) -> None:
        _skill(self.root, "good")
        _write(self.root, "bad", "---\nname: bad\n---\n")

        found = discover_skills(self._roots())

        self.assertEqual(found.names(), ["good"])
        self.assertEqual(len(found.problems), 1)
        self.assertEqual(found.problems[0].path, self.root / "bad")
        self.assertIn("description", found.problems[0].reason)

    def test_a_missing_root_is_not_an_error(self) -> None:
        found = discover_skills(self._roots("nowhere"))

        self.assertEqual(found.skills, [])
        self.assertEqual(found.problems, [])

    def test_the_first_root_wins_a_name(self) -> None:
        _skill(self.root / "user", "shared", "The user version.")
        _skill(self.root / "builtin", "shared", "The built-in version.")
        _skill(self.root / "builtin", "only-builtin")

        found = discover_skills(self._roots("user", "builtin"))

        self.assertEqual(found.names(), ["shared", "only-builtin"])
        self.assertEqual(found.skills[0].description, "The user version.")
        self.assertEqual(found.skills[0].source, "user")

    def test_a_broken_skill_still_owns_its_name(self) -> None:
        _write(self.root / "user", "shared", "---\nname: shared\n---\n")
        _skill(self.root / "builtin", "shared", "The built-in version.")

        found = discover_skills(self._roots("user", "builtin"))

        self.assertEqual(found.names(), [])
        self.assertEqual(len(found.problems), 1)

    def test_only_the_enabled_skills_are_kept(self) -> None:
        _skill(self.root, "one")
        _skill(self.root, "two")
        _skill(self.root, "three")

        found = discover_skills(self._roots(), enabled=["one", "three", "unknown"])

        self.assertEqual(found.names(), ["one", "three"])

    def test_no_enabled_list_keeps_every_skill(self) -> None:
        _skill(self.root, "one")
        _skill(self.root, "two")

        self.assertEqual(discover_skills(self._roots()).names(), ["one", "two"])
        self.assertEqual(
            discover_skills(self._roots(), enabled=[]).names(), ["one", "two"]
        )

    def test_added_and_removed_skills_are_seen_by_the_next_scan(self) -> None:
        _skill(self.root, "first")
        self.assertEqual(discover_skills(self._roots()).names(), ["first"])

        _skill(self.root, "second")
        self.assertEqual(discover_skills(self._roots()).names(), ["first", "second"])

        (self.root / "first" / SKILL_FILENAME).unlink()
        self.assertEqual(discover_skills(self._roots()).names(), ["second"])

    def test_a_directory_that_escapes_its_root_is_skipped(self) -> None:
        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside = Path(outside_dir.name)
        _skill(outside, "escaped")
        _skill(self.root, "inside")
        os.symlink(outside, self.root / "link")

        found = discover_skills(self._roots())

        self.assertEqual(found.names(), ["inside"])
        self.assertEqual(len(found.problems), 1)
        self.assertIn("outside", found.problems[0].reason)


class TestSkillDir(unittest.TestCase):
    """Resolving a skill name inside a root."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def test_a_plain_name_resolves_inside_the_root(self) -> None:
        self.assertEqual(skill_dir(self.root, "one"), self.root / "one")

    def test_a_name_that_is_not_a_directory_name_is_rejected(self) -> None:
        for name in ("", ".", "..", "a/b", "a\\b", "/etc", ".hidden", "../outside"):
            with self.subTest(name=name):
                with self.assertRaises(SkillError):
                    skill_dir(self.root, name)

    def test_a_name_that_escapes_the_root_is_rejected(self) -> None:
        outside_dir = tempfile.TemporaryDirectory()
        self.addCleanup(outside_dir.cleanup)
        outside = Path(outside_dir.name)
        (outside / "skill").mkdir()
        os.symlink(outside / "skill", self.root / "linked")

        with self.assertRaises(SkillError):
            skill_dir(self.root, "linked")


class TestSkillsOfARun(unittest.TestCase):
    """The skills a run is given, as Frigate resolves them."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)
        self.roots = (SkillRoot(self.root, "user"),)
        _skill(self.root, "one")
        _skill(self.root, "two")

    def _config(self, enabled: list[str] | None = None) -> SimpleNamespace:
        skills = (
            ChatConfig() if enabled is None else ChatConfig(skills={"enabled": enabled})
        )
        return SimpleNamespace(chat=skills)

    def _names(self, config: object | None = None) -> list[str]:
        with patch.object(chat_harness, "default_roots", lambda: self.roots):
            return resolve_enabled_skills(config)

    def test_every_installed_skill_is_offered_by_default(self) -> None:
        self.assertEqual(self._names(self._config()), ["one", "two"])

    def test_without_a_config_every_installed_skill_is_offered(self) -> None:
        self.assertEqual(self._names(None), ["one", "two"])

    def test_an_empty_allow_list_offers_every_installed_skill(self) -> None:
        self.assertEqual(self._names(self._config([])), ["one", "two"])

    def test_the_allow_list_narrows_the_run(self) -> None:
        self.assertEqual(self._names(self._config(["two"])), ["two"])

    def test_an_unknown_name_offers_nothing(self) -> None:
        self.assertEqual(self._names(self._config(["missing"])), [])

    def test_a_skill_added_or_removed_is_seen_by_the_next_run(self) -> None:
        self.assertEqual(self._names(self._config()), ["one", "two"])

        _skill(self.root, "three")
        self.assertEqual(self._names(self._config()), ["one", "three", "two"])

        shutil.rmtree(self.root / "one")
        self.assertEqual(self._names(self._config()), ["three", "two"])

    def test_a_broken_skill_does_not_break_the_run(self) -> None:
        _write(self.root, "broken", "---\nname: broken\n---\n")

        self.assertEqual(self._names(self._config()), ["one", "two"])

    def test_a_process_skill_is_not_offered_to_the_harness(self) -> None:
        _manifest(
            self.root,
            "executable",
            "name: executable\ndescription: What it does.\ncapabilities:\n  - frames\n",
        )

        self.assertEqual(self._names(self._config()), ["one", "two"])

    def test_a_prompt_skill_with_parameters_is_still_offered(self) -> None:
        _manifest(
            self.root,
            "typed",
            "name: typed\n"
            "description: What it does.\n"
            "parameters:\n"
            "  - name: threshold\n"
            "    type: number\n"
            "    required: false\n",
        )

        self.assertEqual(self._names(self._config()), ["one", "two", "typed"])

    def test_the_run_request_carries_the_names(self) -> None:
        payload = chat_harness._run_payload(
            run_id="run-1",
            conversation_id="conversation-1",
            settings=HarnessSettings(url="http://harness"),
            run_token="token",
            conversation=[{"role": "user", "content": "hello"}],
            username="alice",
            enabled_skills=["one"],
        )

        self.assertEqual(payload["enabled_skills"], ["one"])

    def _create(self, config: object | None) -> dict:
        """Start a run that stops at the harness and return its request."""
        payloads: list[dict] = []

        async def create_run(payload: dict) -> None:
            payloads.append(payload)
            raise HarnessUnavailable("the harness is not there")

        request = SimpleNamespace(
            app=SimpleNamespace(
                jwt_token=OctKey.import_key(b"a" * 64),
                frigate_config=config,
            )
        )

        with patch.object(chat_harness, "default_roots", lambda: self.roots):
            with self.assertRaises(HarnessUnavailable):
                asyncio.run(
                    chat_harness._start(
                        SimpleNamespace(create_run=create_run),
                        RunRegistry(),
                        request=request,
                        body=ChatCompletionRequest(
                            message=WireMessage(role="user", content="hello")
                        ),
                        settings=HarnessSettings(url="http://harness"),
                        conversation_id="conversation-1",
                        username="alice",
                        role="admin",
                        cameras=["front_door"],
                        conversation=[{"role": "user", "content": "hello"}],
                        new_message=None,
                    )
                )

        self.assertEqual(len(payloads), 1)

        return payloads[0]

    def test_a_run_is_created_with_the_skills_of_its_config(self) -> None:
        payload = self._create(self._config(["two"]))

        self.assertEqual(payload["enabled_skills"], ["two"])

    def test_the_next_run_sees_the_skills_on_disk(self) -> None:
        self.assertEqual(self._create(self._config())["enabled_skills"], ["one", "two"])

        _skill(self.root, "three")
        shutil.rmtree(self.root / "one")

        self.assertEqual(
            self._create(self._config())["enabled_skills"], ["three", "two"]
        )


class TestDocumentedExample(unittest.TestCase):
    """The skill the documentation shows is a skill the validator accepts."""

    EXAMPLE = re.compile(
        r'```md title="chat_skills/(?P<name>[^/"]+)/SKILL\.md"\n'
        r"(?P<body>.*?)```",
        re.DOTALL,
    )

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def _examples(self) -> list[tuple[str, str]]:
        text = DOCS.read_text(encoding="utf-8")
        return [(match["name"], match["body"]) for match in self.EXAMPLE.finditer(text)]

    def test_the_documentation_shows_an_example_skill(self) -> None:
        examples = self._examples()

        self.assertGreaterEqual(len(examples), 1)

        for name, body in examples:
            with self.subTest(name=name):
                self.assertIn("description:", body)
                self.assertIn("name:", body)

    def test_the_documented_example_is_a_valid_skill(self) -> None:
        for name, body in self._examples():
            with self.subTest(name=name):
                directory = _write(self.root, name, body)
                skill = load_skill(directory, root=self.root, source="user")

                self.assertEqual(skill.name, name)
                self.assertTrue(skill.description)

    def test_the_documented_example_is_discovered(self) -> None:
        for name, body in self._examples():
            _write(self.root, name, body)

        found = discover_skills((SkillRoot(self.root, "user"),))

        self.assertEqual(found.problems, [])
        self.assertEqual(
            sorted(found.names()), sorted(name for name, _ in self._examples())
        )


class TestOptionalManifestFields(unittest.TestCase):
    """The optional `version`, `parameters` and `capabilities` fields."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def test_a_skill_with_only_name_and_description_stays_valid(self) -> None:
        directory = _skill(self.root, "plain")

        skill = load_skill(directory, root=self.root, source="user")

        self.assertIsNone(skill.version)
        self.assertEqual(skill.parameters, ())
        self.assertEqual(skill.capabilities, ())
        self.assertEqual(skill.kind, "prompt")

    def test_unknown_fields_do_not_fail_a_skill(self) -> None:
        directory = _manifest(
            self.root,
            "extra",
            "name: extra\n"
            "description: What it does.\n"
            "author: someone\n"
            "type: process\n"
            "tags: [one, two]\n",
        )

        skill = load_skill(directory, root=self.root, source="user")

        self.assertEqual(skill.name, "extra")
        self.assertEqual(skill.kind, "prompt")
        self.assertEqual(skill.capabilities, ())

    def test_the_declared_fields_are_parsed(self) -> None:
        directory = _manifest(
            self.root,
            "typed",
            "name: typed\n"
            "description: What it does.\n"
            'version: "1.2.0"\n'
            "capabilities:\n"
            "  - frames\n"
            "  - annotation\n",
        )

        skill = load_skill(directory, root=self.root, source="user")

        self.assertEqual(skill.version, "1.2.0")
        self.assertEqual(skill.capabilities, ("frames", "annotation"))
        self.assertEqual(skill.kind, "process")

    def test_a_skill_without_capabilities_stays_a_prompt_skill(self) -> None:
        directory = _manifest(
            self.root,
            "typed",
            "name: typed\n"
            "description: What it does.\n"
            'version: "2"\n'
            "parameters:\n"
            "  - name: threshold\n"
            "    type: number\n"
            "    required: false\n",
        )

        skill = load_skill(directory, root=self.root, source="user")

        self.assertEqual(skill.kind, "prompt")
        self.assertEqual(skill.version, "2")
        self.assertEqual(
            [parameter.name for parameter in skill.parameters], ["threshold"]
        )

    def test_a_declaration_of_every_field_is_kept(self) -> None:
        directory = _manifest(
            self.root,
            "typed",
            "name: typed\n"
            "description: What it does.\n"
            "parameters:\n"
            "  - name: threshold\n"
            "    type: number\n"
            "    required: true\n"
            "    description: How sensitive it is.\n"
            "    minimum: 0.1\n"
            "    maximum: 0.9\n"
            "  - name: mode\n"
            "    type: string\n"
            "    required: false\n"
            "    default: fast\n"
            "    choices: [fast, slow]\n"
            "  - name: labels\n"
            "    type: array\n"
            "    required: false\n"
            "    items: string\n"
            "    max_length: 5\n"
            "    unknown_key: ignored\n",
        )

        skill = load_skill(directory, root=self.root, source="user")
        threshold, mode, labels = skill.parameters

        self.assertEqual(threshold.type, "number")
        self.assertTrue(threshold.required)
        self.assertEqual(threshold.description, "How sensitive it is.")
        self.assertEqual(threshold.minimum, 0.1)
        self.assertEqual(threshold.maximum, 0.9)
        self.assertFalse(mode.required)
        self.assertEqual(mode.default, "fast")
        self.assertEqual(mode.choices, ("fast", "slow"))
        self.assertEqual(labels.items, "string")
        self.assertEqual(labels.max_length, 5)
        self.assertEqual(
            labels.as_dict(),
            {
                "name": "labels",
                "type": "array",
                "required": False,
                "description": "",
                "default": None,
                "choices": None,
                "minimum": None,
                "maximum": None,
                "min_length": None,
                "max_length": 5,
                "items": "string",
            },
        )


class TestParameterDeclarations(unittest.TestCase):
    """The declarations of the `parameters` field."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def _load(self, parameters: str) -> None:
        directory = _manifest(
            self.root,
            "typed",
            f"name: typed\ndescription: What it does.\nparameters:\n{parameters}",
        )
        load_skill(directory, root=self.root, source="user")

    def _assert_rejected(self, parameters: str, expected: str) -> None:
        with self.assertRaises(SkillError) as caught:
            self._load(parameters)

        self.assertIn(expected, str(caught.exception))

    def test_a_declaration_without_a_name_is_rejected(self) -> None:
        for declaration in (
            "  - type: string\n    required: true\n",
            '  - name: "   "\n    type: string\n    required: true\n',
            "  - name: 7\n    type: string\n    required: true\n",
            "  - name: two words\n    type: string\n    required: true\n",
            "  - name: 1st\n    type: string\n    required: true\n",
            f"  - name: {'a' * 65}\n    type: string\n    required: true\n",
        ):
            with self.subTest(declaration=declaration):
                self._assert_rejected(declaration, "name")

    def test_a_declaration_without_a_type_is_rejected(self) -> None:
        self._assert_rejected("  - name: mode\n    required: true\n", "type")

    def test_an_unknown_type_is_rejected(self) -> None:
        for declared in ("datetime", "text", "String", "7"):
            with self.subTest(declared=declared):
                self._assert_rejected(
                    f"  - name: mode\n    type: {declared}\n    required: true\n",
                    "type",
                )

    def test_a_declaration_without_a_required_flag_is_rejected(self) -> None:
        for declaration in (
            "  - name: mode\n    type: string\n",
            "  - name: mode\n    type: string\n    required: 1\n",
            '  - name: mode\n    type: string\n    required: "yes"\n',
        ):
            with self.subTest(declaration=declaration):
                self._assert_rejected(declaration, "required")

    def test_a_duplicate_name_is_rejected(self) -> None:
        self._assert_rejected(
            "  - name: mode\n    type: string\n    required: true\n"
            "  - name: mode\n    type: integer\n    required: false\n",
            "declared more than once",
        )

    def test_a_field_that_is_not_a_list_of_declarations_is_rejected(self) -> None:
        for parameters in ("  threshold: 1\n", "  - threshold\n", "  - 7\n"):
            with self.subTest(parameters=parameters):
                self._assert_rejected(parameters, "parameters")

    def test_a_default_that_breaks_the_declaration_is_rejected(self) -> None:
        for declaration in (
            "  - name: mode\n    type: string\n    required: false\n    default: 7\n",
            "  - name: mode\n    type: string\n    required: false\n"
            "    choices: [fast, slow]\n    default: medium\n",
            "  - name: count\n    type: integer\n    required: false\n"
            "    minimum: 1\n    default: 0\n",
            "  - name: count\n    type: integer\n    required: false\n    default: true\n",
            "  - name: labels\n    type: array\n    required: false\n"
            "    items: string\n    default: [1]\n",
        ):
            with self.subTest(declaration=declaration):
                self._assert_rejected(declaration, "default")

    def test_a_constraint_the_type_does_not_support_is_rejected(self) -> None:
        for declaration in (
            "  - name: mode\n    type: string\n    required: false\n    minimum: 1\n",
            "  - name: mode\n    type: string\n    required: false\n    items: string\n",
            "  - name: count\n    type: integer\n    required: false\n    max_length: 3\n",
            "  - name: labels\n    type: array\n    required: false\n    items: datetime\n",
            "  - name: mode\n    type: string\n    required: false\n    min_length: -1\n",
            "  - name: count\n    type: integer\n    required: false\n"
            "    minimum: 5\n    maximum: 1\n",
            "  - name: mode\n    type: string\n    required: false\n    choices: []\n",
            "  - name: mode\n    type: string\n    required: false\n    choices: fast\n",
            "  - name: mode\n    type: string\n    required: false\n    choices: [1]\n",
            "  - name: mode\n    type: string\n    required: false\n    description: 7\n",
        ):
            with self.subTest(declaration=declaration):
                with self.assertRaises(SkillError):
                    self._load(declaration)


class TestVersionAndCapabilityDeclarations(unittest.TestCase):
    """The `version` and `capabilities` fields."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)

    def _load(self, front_matter: str) -> None:
        directory = _manifest(self.root, "typed", front_matter)
        load_skill(directory, root=self.root, source="user")

    def test_a_version_identifier_is_accepted(self) -> None:
        for version in ("1", "1.2", "2.0.0", "1.0.0-rc.1", "1.0.0+build.5"):
            with self.subTest(version=version):
                directory = _manifest(
                    self.root,
                    "typed",
                    f'name: typed\ndescription: What it does.\nversion: "{version}"\n',
                )

                skill = load_skill(directory, root=self.root, source="user")

                self.assertEqual(skill.version, version)

    def test_an_invalid_version_is_rejected(self) -> None:
        for declaration in (
            "version: 1.2\n",
            "version: 1\n",
            "version: true\n",
            'version: "v1"\n',
            'version: "1.2.3.4.5"\n',
            'version: "1..2"\n',
            'version: ""\n',
            "version:\n",
        ):
            with self.subTest(declaration=declaration):
                with self.assertRaises(SkillError) as caught:
                    self._load(
                        f"name: typed\ndescription: What it does.\n{declaration}"
                    )

                self.assertIn("version", str(caught.exception))

    def test_a_capability_list_is_accepted(self) -> None:
        directory = _manifest(
            self.root,
            "typed",
            "name: typed\n"
            "description: What it does.\n"
            "capabilities: [frames, annotation]\n",
        )

        skill = load_skill(directory, root=self.root, source="user")

        self.assertEqual(skill.capabilities, ("frames", "annotation"))

    def test_an_invalid_capability_list_is_rejected(self) -> None:
        for declaration in (
            "capabilities: []\n",
            "capabilities: frames\n",
            "capabilities: [1]\n",
            'capabilities: ["  "]\n',
            "capabilities: [frames, frames]\n",
            "capabilities:\n",
            "capabilities: {frames: true}\n",
        ):
            with self.subTest(declaration=declaration):
                with self.assertRaises(SkillError) as caught:
                    self._load(
                        f"name: typed\ndescription: What it does.\n{declaration}"
                    )

                self.assertIn("capabilities", str(caught.exception))


class TestInvalidMetadataIsAFailedSkill(unittest.TestCase):
    """An invalid optional field fails one skill and nothing else."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)
        self.roots = (SkillRoot(self.root, "user"),)

    def _assert_one_problem(self, front_matter: str, expected: str) -> None:
        _skill(self.root, "good")
        _manifest(
            self.root,
            "bad",
            front_matter,
            body="# Body\n\nA sentence that must not leak.\n",
        )

        found = discover_skills(self.roots)

        self.assertEqual(found.names(), ["good"])
        self.assertEqual(len(found.problems), 1)
        self.assertEqual(found.problems[0].path, self.root / "bad")
        self.assertIn(expected, found.problems[0].reason)
        self.assertNotIn("must not leak", found.problems[0].reason)
        self.assertNotIn(str(self.root), found.problems[0].reason)

    def test_an_invalid_version_fails_only_that_skill(self) -> None:
        self._assert_one_problem(
            "name: bad\ndescription: What it does.\nversion: 1.2\n", "version"
        )

    def test_an_invalid_capability_list_fails_only_that_skill(self) -> None:
        self._assert_one_problem(
            "name: bad\ndescription: What it does.\ncapabilities: []\n",
            "capabilities",
        )

    def test_an_invalid_parameter_declaration_fails_only_that_skill(self) -> None:
        self._assert_one_problem(
            "name: bad\n"
            "description: What it does.\n"
            "parameters:\n"
            "  - name: mode\n"
            "    required: true\n",
            "type",
        )

    def test_a_failed_skill_is_not_enablable(self) -> None:
        _skill(self.root, "good")
        _manifest(
            self.root,
            "bad",
            "name: bad\ndescription: What it does.\ncapabilities: frames\n",
        )

        found = discover_skills(self.roots, enabled=["bad", "good"])

        self.assertEqual(found.names(), ["good"])
        self.assertEqual(len(found.problems), 1)


class TestParameterValues(unittest.TestCase):
    """The values a request carries for the declared parameters."""

    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tempdir.cleanup)
        self.root = Path(self._tempdir.name)
        directory = _manifest(
            self.root,
            "typed",
            "name: typed\n"
            "description: What it does.\n"
            "parameters:\n"
            "  - name: threshold\n"
            "    type: number\n"
            "    required: true\n"
            "    minimum: 0.1\n"
            "    maximum: 0.9\n"
            "  - name: mode\n"
            "    type: string\n"
            "    required: false\n"
            "    default: fast\n"
            "    choices: [fast, slow]\n"
            "  - name: count\n"
            "    type: integer\n"
            "    required: false\n"
            "  - name: labels\n"
            "    type: array\n"
            "    required: false\n"
            "    items: string\n"
            "    max_length: 2\n"
            "  - name: enabled\n"
            "    type: boolean\n"
            "    required: false\n"
            "  - name: options\n"
            "    type: object\n"
            "    required: false\n",
        )
        self.skill = load_skill(directory, root=self.root, source="user")
        self.by_name = {
            parameter.name: parameter for parameter in self.skill.parameters
        }

    def test_a_value_that_matches_the_declaration_is_kept(self) -> None:
        for name, value in (
            ("threshold", 0.5),
            ("threshold", 0.9),
            ("mode", "slow"),
            ("count", 0),
            ("labels", ["one", "two"]),
            ("labels", []),
            ("enabled", False),
            ("options", {"depth": 1}),
        ):
            with self.subTest(name=name, value=value):
                self.assertEqual(
                    validate_parameter_value(self.by_name[name], value), value
                )

    def test_a_value_of_the_wrong_type_is_rejected(self) -> None:
        for name, value in (
            ("threshold", "0.5"),
            ("threshold", True),
            ("threshold", float("nan")),
            ("threshold", float("inf")),
            ("mode", 7),
            ("count", 1.5),
            ("count", True),
            ("labels", "one"),
            ("labels", [1]),
            ("enabled", 1),
            ("options", []),
        ):
            with self.subTest(name=name, value=value):
                with self.assertRaises(SkillParameterError) as caught:
                    validate_parameter_value(self.by_name[name], value)

                self.assertEqual(caught.exception.parameter, name)

    def test_a_value_outside_a_constraint_is_rejected(self) -> None:
        for name, value in (
            ("threshold", 0.05),
            ("threshold", 0.95),
            ("mode", "medium"),
            ("labels", ["one", "two", "three"]),
        ):
            with self.subTest(name=name, value=value):
                with self.assertRaises(SkillParameterError):
                    validate_parameter_value(self.by_name[name], value)

    def test_a_rejection_never_repeats_the_value(self) -> None:
        with self.assertRaises(SkillParameterError) as caught:
            validate_parameter_value(self.by_name["mode"], "a-secret-looking-value")

        self.assertNotIn("a-secret-looking-value", str(caught.exception))

    def test_the_saved_values_are_resolved(self) -> None:
        self.assertEqual(
            validate_parameter_values(
                self.skill, {"threshold": 0.4, "mode": "slow", "count": 3}
            ),
            {"threshold": 0.4, "mode": "slow", "count": 3},
        )

    def test_a_declared_default_is_used_when_nothing_was_saved(self) -> None:
        self.assertEqual(
            validate_parameter_values(self.skill, {"threshold": 0.4}),
            {"threshold": 0.4, "mode": "fast"},
        )

    def test_an_optional_parameter_without_a_default_is_left_out(self) -> None:
        self.assertEqual(
            validate_parameter_values(self.skill, {"threshold": 0.4, "count": None}),
            {"threshold": 0.4, "mode": "fast"},
        )

    def test_a_missing_required_value_is_rejected(self) -> None:
        for values in ({}, {"threshold": None}):
            with self.subTest(values=values):
                with self.assertRaises(SkillParameterError) as caught:
                    validate_parameter_values(self.skill, values)

                self.assertEqual(caught.exception.parameter, "threshold")

    def test_a_value_that_is_not_declared_is_rejected(self) -> None:
        with self.assertRaises(SkillParameterError) as caught:
            validate_parameter_values(
                self.skill, {"threshold": 0.4, "unknown": "value"}
            )

        self.assertEqual(caught.exception.parameter, "unknown")

    def test_an_invalid_saved_value_is_rejected(self) -> None:
        with self.assertRaises(SkillParameterError):
            validate_parameter_values(self.skill, {"threshold": 5})


if __name__ == "__main__":
    unittest.main()
