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

from frigate.api import chat_harness
from frigate.api.chat_harness import (
    HarnessSettings,
    HarnessUnavailable,
    RunRegistry,
    resolve_enabled_skills,
)
from frigate.api.defs.request.chat_body import ChatCompletionRequest
from frigate.api.defs.request.chat_body import ChatMessage as WireMessage
from frigate.config.chat import ChatConfig
from frigate.const import CONFIG_DIR
from frigate.genai.agent_skills import (
    SKILL_FILENAME,
    SKIP_DIRS,
    SkillError,
    SkillRoot,
    builtin_skills_dir,
    default_roots,
    discover_skills,
    load_skill,
    parse_front_matter,
    skill_dir,
    user_skills_dir,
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


if __name__ == "__main__":
    unittest.main()
