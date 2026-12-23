"""Tests for exposing process skills as ordinary chat tools.

Every test that starts a process writes a stub skill into a temporary
directory, keeps the runtime inside that directory and stops it in the cleanup
of the test, so no stub outlives the test.
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from myVision.api.chat_harness import resolve_enabled_skills
from myVision.chat.tooling import (
    tool_definitions_for_config,
    write_tool_names_for_config,
)
from myVision.config.chat import (
    ChatConfig,
    ChatSkillRuntimeConfig,
    ChatSkillsConfig,
)
from myVision.config.classification import SemanticSearchModelEnum
from myVision.genai.agent_skills import Skill, SkillRoot, discover_skills, load_skill
from myVision.genai.skill_parameter_store import write_parameter_values
from myVision.genai.skill_runtime import RuntimeLimits, SkillRuntime, SkillState
from myVision.genai.skill_tools import (
    NAME_REASON,
    NOT_ENABLED_REASON,
    NOT_STARTED_REASON,
    PARAMETERS_UNREADABLE_REASON,
    RUNTIME_OFF_REASON,
    ProcessSkillTools,
    enabled_process_skills,
    process_skill_tool_definitions,
    process_skill_tool_name,
    process_skill_tool_specs,
    process_skill_unavailable_reason,
    runtime_enabled,
)
from myVision.genai.tool_registry import get_tool_definitions

STUB = r"""#!/usr/bin/env python3
# A stub process skill the skill tool tests drive.

import json
import os
import sys

PROTOCOL = "1.0"


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def main():
    with open("pids.txt", "w") as handle:
        handle.write(str(os.getpid()))

    send({"protocol": PROTOCOL, "type": "ready", "capabilities": ["file_inputs"]})

    while True:
        line = sys.stdin.readline()

        if not line:
            return

        incoming = json.loads(line)

        if incoming["type"] == "shutdown":
            return

        send(
            {
                "protocol": PROTOCOL,
                "type": "result",
                "id": incoming["id"],
                "output": {
                    "echo": incoming.get("input"),
                    "capabilities": incoming.get("capabilities"),
                    "inputs": incoming.get("inputs"),
                    "parameters": incoming.get("parameters"),
                    "keys": sorted(incoming),
                    "cwd": os.getcwd(),
                },
            }
        )


main()
"""

PARAMETERS = """parameters:
  - name: threshold
    type: integer
    required: true
    default: 5
"""


def _config(
    *, runtime: bool = False, enabled: list[str] | None = None
) -> SimpleNamespace:
    """Return a config with the chat skill settings the tests change."""
    return SimpleNamespace(
        semantic_search=SimpleNamespace(
            enabled=False,
            model=SemanticSearchModelEnum.jinav2,
        ),
        classification=SimpleNamespace(custom={}),
        chat=ChatConfig(
            skills=ChatSkillsConfig(
                enabled=list(enabled or []),
                runtime=ChatSkillRuntimeConfig(enabled=runtime),
            )
        ),
    )


def write_stub_skill(
    root: Path,
    name: str,
    *,
    description: str = "Write notes for a clip.",
    capabilities: tuple[str, ...] = ("file_inputs",),
    parameters: str = "",
    script: str = STUB,
    executable: bool = True,
) -> Skill:
    """Write one skill directory with a stub entry point and load it."""
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {name}",
        f"description: {description}",
    ]

    if capabilities:
        lines.append("capabilities:")
        lines.extend(f"  - {capability}" for capability in capabilities)

    if parameters:
        lines.append(parameters.rstrip("\n"))

    lines.append("---")
    (directory / "SKILL.md").write_text(
        "\n".join(lines) + "\n\nThe body of the stub skill.\n",
        encoding="utf-8",
    )

    if script:
        entry = directory / "run"
        entry.write_text(script, encoding="utf-8")
        entry.chmod(0o755 if executable else 0o644)

    return load_skill(directory, root=root, source="user")


def _running(pid: int) -> bool:
    """Return whether a process still exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

    return True


class _StubTools:
    """A process skill tools object that answers with one fixed state."""

    def __init__(self, state: SkillState | None) -> None:
        self._state = state

    def state(self, name: str) -> SkillState | None:
        return self._state


class SkillRootTestCase(unittest.TestCase):
    """A temporary skill root every test of this module scans."""

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="frigate-skill-tools-")
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name) / "chat_skills"
        self.root.mkdir()
        self.roots = (SkillRoot(self.root, "user"),)
        self._patch_roots("myVision.genai.skill_tools.default_roots")
        self._patch_roots("myVision.api.chat_harness.default_roots")

    def _patch_roots(self, target: str) -> None:
        patcher = patch(target, return_value=self.roots)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_skill(self, name: str, **kwargs: object) -> Skill:
        """Write one stub skill into the root of this test."""
        return write_stub_skill(self.root, name, **kwargs)


class TestProcessSkillExposure(SkillRootTestCase):
    """Task 5.2: the switch is off by default and nothing changes while off."""

    def test_the_runtime_switch_is_off_by_default(self) -> None:
        self.assertFalse(ChatConfig().skills.runtime.enabled)
        self.assertFalse(ChatSkillsConfig().runtime.enabled)

        self.write_skill("clip-notes", parameters=PARAMETERS)
        config = _config()

        self.assertFalse(runtime_enabled(config))
        self.assertEqual(enabled_process_skills(config), [])
        self.assertEqual(process_skill_tool_definitions(config), [])
        self.assertEqual(process_skill_tool_specs(config), [])

    def test_prompt_skills_are_unchanged_while_the_runtime_is_off(self) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        self.write_skill("plain", capabilities=(), script="")
        config = _config()

        found = discover_skills(self.roots)
        self.assertEqual(
            {skill.name: skill.kind for skill in found.skills},
            {"clip-notes": "process", "plain": "prompt"},
        )
        # The prompt skill still reaches a run by name, and the process skill
        # still never enters the context of a run.
        self.assertEqual(resolve_enabled_skills(config), ["plain"])
        self.assertEqual(tool_definitions_for_config(config), get_tool_definitions())
        self.assertNotIn("skill_clip-notes", write_tool_names_for_config(config))

    def test_an_enabled_runtime_exposes_one_read_tool_per_process_skill(self) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        config = _config(runtime=True)

        tools = process_skill_tool_definitions(config)
        self.assertEqual(
            [tool["function"]["name"] for tool in tools], ["skill_clip-notes"]
        )

        tool = tools[0]
        self.assertEqual(tool["type"], "function")
        self.assertEqual(tool["access"], "read")
        self.assertEqual(tool["function"]["description"], "Write notes for a clip.")

        specs = process_skill_tool_specs(config)
        self.assertEqual(
            [(spec.name, spec.access, spec.is_write) for spec in specs],
            [("skill_clip-notes", "read", False)],
        )
        self.assertEqual(specs[0].definition, tool)

    def test_the_exposed_tool_can_only_hand_over_an_input(self) -> None:
        self.write_skill("clip-notes")
        config = _config(runtime=True)

        tool = process_skill_tool_definitions(config)[0]
        parameters = tool["function"]["parameters"]
        self.assertEqual(set(parameters["properties"]), {"input"})
        self.assertEqual(parameters["properties"]["input"]["type"], "object")
        self.assertEqual(parameters["required"], [])

    def test_a_prompt_skill_is_never_exposed_as_a_tool(self) -> None:
        self.write_skill("plain", capabilities=(), script="")
        config = _config(runtime=True)

        self.assertEqual(process_skill_tool_definitions(config), [])

    def test_a_skill_name_that_cannot_be_a_tool_name_is_not_exposed(self) -> None:
        self.assertIsNone(process_skill_tool_name("bad name"))
        self.assertIsNone(process_skill_tool_name("x" * 60))

        self.write_skill("bad name")
        config = _config(runtime=True)

        self.assertEqual(process_skill_tool_definitions(config), [])
        self.assertEqual(enabled_process_skills(config), [])

    def test_a_name_that_would_shadow_a_chat_tool_is_not_exposed(self) -> None:
        self.write_skill("clip-notes")
        config = _config(runtime=True)

        with patch(
            "myVision.genai.skill_tools.CHAT_TOOL_NAMES",
            frozenset({"skill_clip-notes"}),
        ):
            self.assertIsNone(process_skill_tool_name("clip-notes"))
            self.assertEqual(process_skill_tool_definitions(config), [])
            self.assertEqual(enabled_process_skills(config), [])

    def test_only_the_enabled_set_is_exposed(self) -> None:
        self.write_skill("clip-notes")
        self.write_skill("digest")

        self.assertEqual(
            [
                tool["function"]["name"]
                for tool in process_skill_tool_definitions(
                    _config(runtime=True, enabled=["digest"])
                )
            ],
            ["skill_digest"],
        )
        self.assertEqual(
            [
                tool["function"]["name"]
                for tool in process_skill_tool_definitions(
                    _config(runtime=True, enabled=["plain"])
                )
            ],
            [],
        )

    def test_a_failed_skill_is_not_exposed(self) -> None:
        self.write_skill("clip-notes")
        broken = self.root / "broken"
        broken.mkdir()
        (broken / "SKILL.md").write_text(
            "---\nname: broken\ndescription: A broken skill.\n"
            "capabilities: file_inputs\n---\n",
            encoding="utf-8",
        )
        config = _config(runtime=True)

        self.assertEqual(
            [
                tool["function"]["name"]
                for tool in process_skill_tool_definitions(config)
            ],
            ["skill_clip-notes"],
        )


class TestProcessSkillStatus(SkillRootTestCase):
    """The readable reason a process skill cannot serve a call."""

    def test_the_reason_while_the_runtime_is_off(self) -> None:
        skill = self.write_skill("clip-notes")

        self.assertEqual(
            process_skill_unavailable_reason(_config(), skill, None),
            RUNTIME_OFF_REASON,
        )

    def test_the_reason_for_a_name_that_cannot_be_a_tool_name(self) -> None:
        skill = self.write_skill("bad name")

        self.assertEqual(
            process_skill_unavailable_reason(_config(runtime=True), skill, None),
            NAME_REASON,
        )

    def test_the_reason_for_a_skill_outside_the_enabled_set(self) -> None:
        skill = self.write_skill("clip-notes")
        config = _config(runtime=True, enabled=["digest"])

        self.assertEqual(
            process_skill_unavailable_reason(config, skill, None),
            NOT_ENABLED_REASON,
        )

    def test_the_reason_before_the_skill_was_started(self) -> None:
        skill = self.write_skill("clip-notes")

        self.assertEqual(
            process_skill_unavailable_reason(_config(runtime=True), skill, None),
            NOT_STARTED_REASON,
        )

    def test_no_reason_once_the_skill_can_serve(self) -> None:
        skill = self.write_skill("clip-notes")
        state = SkillState(
            name=skill.name,
            available=True,
            reason=None,
            protocol="1.0",
            declared_capabilities=skill.capabilities,
            ready_capabilities=skill.capabilities,
            capabilities=skill.capabilities,
            busy=False,
        )

        self.assertIsNone(
            process_skill_unavailable_reason(
                _config(runtime=True), skill, _StubTools(state)
            )
        )

    def test_the_reason_of_a_failed_skill_comes_from_the_runtime(self) -> None:
        skill = self.write_skill("clip-notes")
        state = SkillState(
            name=skill.name,
            available=False,
            reason="the skill did not become ready within 10 seconds",
            protocol=None,
            declared_capabilities=skill.capabilities,
            ready_capabilities=(),
            capabilities=(),
            busy=False,
        )

        self.assertEqual(
            process_skill_unavailable_reason(
                _config(runtime=True), skill, _StubTools(state)
            ),
            "the skill did not become ready within 10 seconds",
        )


class TestProcessSkillTools(unittest.IsolatedAsyncioTestCase):
    """A manager that drives stub process skills inside the test."""

    async def asyncSetUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory(prefix="frigate-skill-tools-")
        self.addCleanup(self._temporary.cleanup)
        base = Path(self._temporary.name)
        self.root = base / "chat_skills"
        self.root.mkdir()
        self.staging = base / "staging"
        self.staging.mkdir()
        self.roots = (SkillRoot(self.root, "user"),)
        patcher = patch(
            "myVision.genai.skill_tools.default_roots", return_value=self.roots
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        self.tools = ProcessSkillTools(
            runtime=SkillRuntime(
                denied_roots=(self.root,),
                staging_root=self.staging,
                limits=RuntimeLimits(
                    startup_timeout=5.0,
                    request_timeout=5.0,
                    shutdown_grace=1.0,
                    max_message_bytes=64 * 1024,
                ),
            )
        )
        self.addAsyncCleanup(self.tools.stop)

    def write_skill(self, name: str, **kwargs: object) -> Skill:
        """Write one stub skill into the root of this test."""
        return write_stub_skill(self.root, name, **kwargs)

    async def wait_gone(self, pids: list[int], timeout: float = 5.0) -> bool:
        """Return whether every process has ended before the timeout."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        while loop.time() < deadline:
            if not any(_running(pid) for pid in pids):
                return True

            await asyncio.sleep(0.05)

        return not any(_running(pid) for pid in pids)

    def pid_of(self, name: str) -> int:
        """Return the process id the stub of one skill wrote."""
        return int((self.root / name / "pids.txt").read_text(encoding="utf-8"))

    async def test_a_call_answers_with_the_output_of_the_skill(self) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {"text": "hi"}}, ["front"], config
        )

        assert result is not None
        self.assertEqual(result["output"]["echo"], {"text": "hi"})
        state = self.tools.state("clip-notes")
        assert state is not None
        self.assertTrue(state.available)
        self.assertEqual(state.capabilities, ("file_inputs",))

    async def test_a_call_grants_no_file_and_asks_for_no_capability(self) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )

        assert result is not None
        output = result["output"]
        self.assertEqual(output["capabilities"], [])
        self.assertEqual(output["inputs"], [])
        self.assertEqual(output["parameters"], {"threshold": 5})
        self.assertEqual(
            output["keys"],
            ["capabilities", "id", "input", "inputs", "parameters", "protocol", "type"],
        )

    async def test_a_failed_skill_is_started_only_once(self) -> None:
        self.write_skill("broken", executable=False)
        config = _config(runtime=True)
        started: list[str] = []
        original = self.tools.runtime.start_skill

        async def counting(skill: Skill) -> None:
            started.append(skill.name)
            await original(skill)

        self.tools.runtime.start_skill = counting  # type: ignore[method-assign]

        first = await self.tools.call("skill_broken", {"input": {}}, ["front"], config)
        second = await self.tools.call("skill_broken", {"input": {}}, ["front"], config)

        assert first is not None and second is not None
        self.assertEqual(started, ["broken"])
        self.assertIn("not executable", first["error"])
        self.assertIn("not executable", second["error"])

    async def test_a_call_naming_a_camera_outside_the_scope_is_refused(self) -> None:
        self.write_skill("clip-notes")
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes",
            {"input": {}, "camera": "back"},
            ["front"],
            config,
        )

        self.assertEqual(result, {"error": "Access denied to camera(s): back."})
        self.assertEqual(self.tools.states(), {})

    async def test_a_call_for_another_tool_is_not_a_process_skill_call(self) -> None:
        self.write_skill("clip-notes")
        config = _config(runtime=True)

        self.assertIsNone(
            await self.tools.call("search_objects", {}, ["front"], config)
        )
        self.assertIsNone(await self.tools.call("skill_unknown", {}, ["front"], config))
        self.assertIsNone(
            await self.tools.call("skill_clip-notes", {}, ["front"], _config())
        )
        self.assertEqual(self.tools.states(), {})

    async def test_reconcile_stops_a_skill_that_is_no_longer_enabled(self) -> None:
        first = self.write_skill("clip-notes")
        second = self.write_skill("digest")

        await self.tools.reconcile([first, second])
        self.assertEqual(
            sorted(
                name for name, state in self.tools.states().items() if state.available
            ),
            ["clip-notes", "digest"],
        )

        await self.tools.reconcile([first])
        states = self.tools.states()
        self.assertTrue(states["clip-notes"].available)
        self.assertFalse(states["digest"].available)
        self.assertTrue(await self.wait_gone([self.pid_of("digest")]))

    async def test_stop_ends_every_process(self) -> None:
        self.write_skill("clip-notes")
        config = _config(runtime=True)
        await self.tools.call("skill_clip-notes", {"input": {}}, ["front"], config)
        pid = self.pid_of("clip-notes")

        await self.tools.stop()

        self.assertTrue(await self.wait_gone([pid]))
        self.assertFalse(self.tools.states()["clip-notes"].available)

    async def test_the_tool_result_is_json_serializable(self) -> None:
        self.write_skill("clip-notes")
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {"n": 1}}, ["front"], config
        )

        assert result is not None
        self.assertEqual(json.loads(json.dumps(result)), result)

    def write_store(self, name: str, document: str) -> None:
        """Write a raw document into the parameter store of the test root."""
        store = self.root / ".params"
        store.mkdir(exist_ok=True)
        (store / f"{name}.json").write_text(document, encoding="utf-8")

    async def test_a_call_carries_the_saved_parameter_values(self) -> None:
        skill = self.write_skill("clip-notes", parameters=PARAMETERS)
        write_parameter_values(skill, {"threshold": 12}, root=self.root)
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )

        assert result is not None
        self.assertEqual(result["output"]["parameters"], {"threshold": 12})

    async def test_a_saved_value_reaches_the_skill_with_the_next_request(self) -> None:
        skill = self.write_skill("clip-notes", parameters=PARAMETERS)
        config = _config(runtime=True)

        first = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )
        assert first is not None
        # Nothing was saved, so the declared default is sent.
        self.assertEqual(first["output"]["parameters"], {"threshold": 5})

        write_parameter_values(skill, {"threshold": 12}, root=self.root)

        second = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )
        assert second is not None
        self.assertEqual(second["output"]["parameters"], {"threshold": 12})

    async def test_a_saved_value_that_no_longer_matches_is_refused(self) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        self.write_store(
            "clip-notes", '{"version": 1, "values": {"threshold": "twelve"}}'
        )
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )

        assert result is not None
        self.assertIn("threshold", result["error"])
        self.assertNotIn("twelve", result["error"])

    async def test_a_saved_value_the_skill_no_longer_declares_is_left_out(self) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        self.write_store(
            "clip-notes", '{"version": 1, "values": {"gone": 1, "threshold": 9}}'
        )
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )

        assert result is not None
        self.assertEqual(result["output"]["parameters"], {"threshold": 9})

    async def test_an_unreadable_store_fails_the_call_with_a_readable_reason(
        self,
    ) -> None:
        self.write_skill("clip-notes", parameters=PARAMETERS)
        self.write_store("clip-notes", "{not json")
        config = _config(runtime=True)

        result = await self.tools.call(
            "skill_clip-notes", {"input": {}}, ["front"], config
        )

        self.assertEqual(result, {"error": PARAMETERS_UNREADABLE_REASON})


if __name__ == "__main__":
    unittest.main()
